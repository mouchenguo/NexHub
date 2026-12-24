#!/usr/bin/env bash
set -euo pipefail

APP_DIR="${APP_DIR:-/opt/nexhub/server}"
BUNDLE="${BUNDLE:-/tmp/nexhub-server-bundle.zip}"

if [ ! -f "$BUNDLE" ]; then
  echo "Server bundle not found: $BUNDLE" >&2
  exit 1
fi

if ! command -v unzip >/dev/null 2>&1; then
  apt-get update -y
  apt-get install -y unzip
fi

if ! command -v nginx >/dev/null 2>&1; then
  DEBIAN_FRONTEND=noninteractive apt-get update -y
  DEBIAN_FRONTEND=noninteractive apt-get install -y nginx
fi
systemctl stop nginx >/dev/null 2>&1 || true
systemctl stop nexhub >/dev/null 2>&1 || true

# NPS 默认会占用 HTTP/HTTPS 反向代理端口；移到内部端口，保留 Bridge/隧道。
if [ -f /etc/nps/conf/nps.conf ]; then
  cp -a /etc/nps/conf/nps.conf "/etc/nps/conf/nps.conf.bak-$(date +%Y%m%d%H%M%S)"
  sed -i 's/^http_proxy_port=.*/http_proxy_port=8090/' /etc/nps/conf/nps.conf
  sed -i 's/^https_proxy_port=.*/https_proxy_port=8443/' /etc/nps/conf/nps.conf
  systemctl restart Nps.service
fi

port_is_listening() {
  ss -H -ltn | awk '{print $4}' | grep -Eq "(:$1)$"
}

wait_port_free() {
  local port="$1"
  for _ in $(seq 1 60); do
    if ! port_is_listening "$port"; then
      return 0
    fi
    sleep 1
  done
  return 1
}

# NPS 重启后可能延迟数十秒才释放 80/443；必须等待，避免 Nginx 绑定失败。
if ! wait_port_free 80 || ! wait_port_free 443; then
  echo "Port 80/443 is still occupied after NPS restart." >&2
  exit 1
fi

if ! id nexhub >/dev/null 2>&1; then
  useradd --system --home /opt/nexhub --shell /usr/sbin/nologin nexhub
fi

mkdir -p "$APP_DIR"
if [ -d "$APP_DIR/app" ]; then
  BACKUP="$APP_DIR/app.bak-$(date +%Y%m%d%H%M%S)"
  cp -a "$APP_DIR/app" "$BACKUP"
  echo "Previous app backed up to $BACKUP"
fi

unzip -oq "$BUNDLE" -d "$APP_DIR"
if [ ! -f "$APP_DIR/.env" ]; then
  umask 077
  DB_SECRET="$(openssl rand -hex 32)"
  ADMIN_PASSWORD="$(openssl rand -base64 32 | tr -dc 'A-Za-z0-9' | head -c 24)"
  cat > "$APP_DIR/.env" <<EOF
  NEXHUB_HOST=127.0.0.1
  NEXHUB_PORT=18000
NEXHUB_ADMIN_USERNAME=admin
NEXHUB_ADMIN_PASSWORD=$ADMIN_PASSWORD
NEXHUB_SECRET_KEY=$DB_SECRET
NEXHUB_TOKEN_TTL_HOURS=168
NEXHUB_REGISTRATION_AUTO_APPROVE=0
NEXHUB_TRUSTED_PROXY_IPS=127.0.0.1,::1
EOF
  printf '%s\n' "$ADMIN_PASSWORD" > "$APP_DIR/initial_admin_password.txt"
  chmod 600 "$APP_DIR/.env" "$APP_DIR/initial_admin_password.txt"
  echo "Created a secure $APP_DIR/.env. Initial admin password: $APP_DIR/initial_admin_password.txt"
fi

if [ ! -x "$APP_DIR/.venv/bin/python" ]; then
  python3 -m venv "$APP_DIR/.venv"
fi
"$APP_DIR/.venv/bin/pip" install -q -r "$APP_DIR/requirements.txt"

if [ ! -f /etc/systemd/system/nexhub.service ]; then
  cat > /etc/systemd/system/nexhub.service <<'EOF'
[Unit]
Description=NexHub FastAPI Server
After=network-online.target
Wants=network-online.target

[Service]
Type=simple
User=nexhub
Group=nexhub
WorkingDirectory=/opt/nexhub/server
Environment=PYTHONUNBUFFERED=1
Environment=PYTHONDONTWRITEBYTECODE=1
ExecStart=/opt/nexhub/server/.venv/bin/python /opt/nexhub/server/run.py --host 127.0.0.1 --port 18000
Restart=always
RestartSec=3
TimeoutStopSec=20

[Install]
WantedBy=multi-user.target
EOF
fi

# 不覆盖现有 unit/环境自定义，仅用 drop-in 固定路由到内部端口。
install -d -m 755 /etc/systemd/system/nexhub.service.d
rm -f /etc/systemd/system/nexhub.service.d/10-nexhub-port.conf
if [ -f /etc/systemd/system/nexhub.service.d/port80.conf ]; then
  mv /etc/systemd/system/nexhub.service.d/port80.conf \
    "/etc/systemd/system/nexhub.service.d/port80.conf.bak-$(date +%Y%m%d%H%M%S)"
fi
cat > /etc/systemd/system/nexhub.service.d/99-nexhub-port.conf <<'EOF'
[Service]
ExecStart=
ExecStart=/opt/nexhub/server/.venv/bin/python /opt/nexhub/server/run.py --host 127.0.0.1 --port 18000
EOF

if [ -L /etc/nginx/sites-enabled/default ]; then
  mv /etc/nginx/sites-enabled/default "/etc/nginx/default.nexhub-disabled-$(date +%Y%m%d%H%M%S)"
fi
for disabled in /etc/nginx/sites-enabled/default.nexhub-disabled-*; do
  if [ -L "$disabled" ]; then
    mv "$disabled" "/etc/nginx/$(basename "$disabled")"
  fi
done
cat > /etc/nginx/conf.d/nexhub.conf <<'EOF'
map $http_upgrade $connection_upgrade {
    default upgrade;
    '' close;
}

# 位于外层 HTTPS 代理之后时保留其传入的协议；直连 80/8000 则回退到 $scheme。
map $http_x_forwarded_proto $nexhub_forwarded_proto {
    default $http_x_forwarded_proto;
    "" $scheme;
}

server {
    listen 80 default_server;
    listen 8000;
    server_name _;
    client_max_body_size 0;
    proxy_request_buffering off;
    proxy_buffering off;
    proxy_read_timeout 3600s;
    proxy_send_timeout 3600s;

    location / {
        proxy_pass http://127.0.0.1:18000;
        proxy_http_version 1.1;
        proxy_set_header Host $http_host;
        proxy_set_header X-Real-IP $remote_addr;
        proxy_set_header X-Forwarded-For $remote_addr;
        proxy_set_header X-Forwarded-Proto $nexhub_forwarded_proto;
        proxy_set_header Upgrade $http_upgrade;
        proxy_set_header Connection $connection_upgrade;
    }
}
EOF

chown -R nexhub:nexhub "$APP_DIR"
systemctl daemon-reload
systemctl enable nexhub >/dev/null 2>&1 || true
systemctl restart nexhub
for _ in $(seq 1 30); do
  if curl -fs http://127.0.0.1:18000/api/health >/dev/null; then
    break
  fi
  sleep 1
done

if curl -fsS http://127.0.0.1:18000/api/health >/dev/null; then
  nginx -t
  systemctl enable nginx >/dev/null 2>&1 || true
  systemctl restart nginx
  for _ in $(seq 1 15); do
    if curl -fsS http://127.0.0.1/api/health >/dev/null; then
      break
    fi
    sleep 1
  done
fi

if curl -fsS http://127.0.0.1:18000/api/health >/dev/null \
  && curl -fsS http://127.0.0.1/api/health >/dev/null; then
  echo "NexHub server deployed successfully."
  echo "Internal API: http://127.0.0.1:18000"
  echo "Public proxy entries: http://127.0.0.1:8000 and http://127.0.0.1"
  curl -sS http://127.0.0.1/api/health
else
  echo "Server health check failed. Check: journalctl -u nexhub -n 80 --no-pager" >&2
  exit 1
fi
