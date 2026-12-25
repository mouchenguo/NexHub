"""SQLite 数据访问层（stdlib sqlite3，无需 ORM）。"""
from __future__ import annotations

import sqlite3
import unicodedata
import secrets
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable

from .config import settings
from .security import hash_password

SCHEMA = """
CREATE TABLE IF NOT EXISTS users (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    username TEXT UNIQUE NOT NULL,
    display_name TEXT NOT NULL DEFAULT '',
    password_hash TEXT NOT NULL,
    password_salt TEXT NOT NULL,
    role TEXT NOT NULL DEFAULT 'user',
    enabled INTEGER NOT NULL DEFAULT 1,
    status TEXT NOT NULL DEFAULT 'approved',
    created_at TEXT NOT NULL,
    last_login TEXT,
    avatar_ext TEXT NOT NULL DEFAULT '',
    session_version INTEGER NOT NULL DEFAULT 1,
    oss_quota_bytes INTEGER
);

CREATE TABLE IF NOT EXISTS shares (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    token TEXT UNIQUE NOT NULL,
    owner_id INTEGER NOT NULL,
    name TEXT NOT NULL,
    description TEXT NOT NULL DEFAULT '',
    storage_type TEXT NOT NULL CHECK(storage_type IN ('oss', 'temp')),
    total_size INTEGER NOT NULL DEFAULT 0,
    file_count INTEGER NOT NULL DEFAULT 0,
    status TEXT NOT NULL DEFAULT 'active',
    local_url TEXT NOT NULL DEFAULT '',
    nps_task_id INTEGER,
    public_port INTEGER,
    manifest_json TEXT NOT NULL DEFAULT '[]',
    downloads INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL,
    expires_at TEXT,
    FOREIGN KEY(owner_id) REFERENCES users(id) ON DELETE CASCADE
);
CREATE INDEX IF NOT EXISTS idx_shares_owner ON shares(owner_id);
CREATE INDEX IF NOT EXISTS idx_shares_status ON shares(status);

CREATE TABLE IF NOT EXISTS devices (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    owner_id INTEGER NOT NULL,
    device_id TEXT NOT NULL,
    name TEXT NOT NULL,
    tunnel_address TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'online',
    last_seen TEXT NOT NULL,
    created_at TEXT NOT NULL,
    UNIQUE(owner_id, device_id),
    FOREIGN KEY(owner_id) REFERENCES users(id) ON DELETE CASCADE
);
CREATE INDEX IF NOT EXISTS idx_devices_owner_seen ON devices(owner_id, last_seen);

CREATE TABLE IF NOT EXISTS oss_objects (
    share_id INTEGER NOT NULL,
    object_key TEXT NOT NULL,
    relative_path TEXT NOT NULL,
    size INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL,
    PRIMARY KEY(share_id, relative_path),
    FOREIGN KEY(share_id) REFERENCES shares(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS download_logs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    share_id INTEGER,
    user_id INTEGER,
    file_path TEXT NOT NULL,
    file_size INTEGER NOT NULL DEFAULT 0,
    ip TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'success',
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_download_share ON download_logs(share_id);
CREATE INDEX IF NOT EXISTS idx_download_user ON download_logs(user_id);

CREATE TABLE IF NOT EXISTS system_logs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    level TEXT NOT NULL DEFAULT 'info',
    category TEXT NOT NULL DEFAULT 'system',
    message TEXT NOT NULL,
    user_id INTEGER,
    ip TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_logs_category ON system_logs(category);
CREATE INDEX IF NOT EXISTS idx_logs_created ON system_logs(created_at);

CREATE TABLE IF NOT EXISTS settings (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS nps_tunnels (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    owner_id INTEGER NOT NULL,
    name TEXT NOT NULL,
    local_host TEXT NOT NULL,
    local_port INTEGER NOT NULL,
    nps_client_id INTEGER,
    vkey TEXT NOT NULL,
    server_addr TEXT NOT NULL DEFAULT '',
    server_port INTEGER NOT NULL DEFAULT 8024,
    enabled INTEGER NOT NULL DEFAULT 1,
    nps_task_id INTEGER,
    public_port INTEGER,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    FOREIGN KEY(owner_id) REFERENCES users(id) ON DELETE CASCADE
);
CREATE INDEX IF NOT EXISTS idx_nps_tunnels_owner ON nps_tunnels(owner_id);

CREATE TABLE IF NOT EXISTS nps_hosts (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    owner_id INTEGER NOT NULL,
    name TEXT NOT NULL,
    nps_client_id INTEGER,
    vkey TEXT NOT NULL,
    server_addr TEXT NOT NULL DEFAULT '',
    server_port INTEGER NOT NULL DEFAULT 8024,
    enabled INTEGER NOT NULL DEFAULT 1,
    machine_id TEXT,
    hostname TEXT NOT NULL DEFAULT '',
    last_user_id INTEGER,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    FOREIGN KEY(owner_id) REFERENCES users(id) ON DELETE CASCADE
);
CREATE INDEX IF NOT EXISTS idx_nps_hosts_owner ON nps_hosts(owner_id);

CREATE TABLE IF NOT EXISTS drive_files (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    owner_id INTEGER NOT NULL,
    name TEXT NOT NULL,
    rel_path TEXT NOT NULL,
    object_key TEXT NOT NULL,
    size INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL,
    UNIQUE(owner_id, rel_path),
    FOREIGN KEY(owner_id) REFERENCES users(id) ON DELETE CASCADE
);
CREATE INDEX IF NOT EXISTS idx_drive_owner ON drive_files(owner_id);

CREATE TABLE IF NOT EXISTS mesh_networks (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    owner_id INTEGER NOT NULL,
    name TEXT NOT NULL,
    network_name TEXT UNIQUE NOT NULL,
    secret_enc TEXT NOT NULL,
    secret_version INTEGER NOT NULL DEFAULT 1,
    cidr TEXT NOT NULL,
    subnet_index INTEGER UNIQUE NOT NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    FOREIGN KEY(owner_id) REFERENCES users(id) ON DELETE CASCADE
);
CREATE INDEX IF NOT EXISTS idx_mesh_networks_owner ON mesh_networks(owner_id);

CREATE TABLE IF NOT EXISTS mesh_members (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    network_id INTEGER NOT NULL,
    user_id INTEGER NOT NULL,
    device_id TEXT NOT NULL,
    device_name TEXT NOT NULL,
    virtual_ip TEXT NOT NULL,
    role TEXT NOT NULL DEFAULT 'member',
    enabled INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL,
    last_seen_at TEXT,
    UNIQUE(network_id, device_id),
    UNIQUE(network_id, virtual_ip),
    FOREIGN KEY(network_id) REFERENCES mesh_networks(id) ON DELETE CASCADE,
    FOREIGN KEY(user_id) REFERENCES users(id) ON DELETE CASCADE
);
CREATE INDEX IF NOT EXISTS idx_mesh_members_user ON mesh_members(user_id);

CREATE TABLE IF NOT EXISTS mesh_invites (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    network_id INTEGER NOT NULL,
    code_hash TEXT UNIQUE NOT NULL,
    created_by INTEGER NOT NULL,
    expires_at TEXT NOT NULL,
    max_uses INTEGER NOT NULL DEFAULT 1,
    used_count INTEGER NOT NULL DEFAULT 0,
    revoked INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL,
    FOREIGN KEY(network_id) REFERENCES mesh_networks(id) ON DELETE CASCADE,
    FOREIGN KEY(created_by) REFERENCES users(id) ON DELETE CASCADE
);
CREATE INDEX IF NOT EXISTS idx_mesh_invites_network ON mesh_invites(network_id);
"""


def utcnow() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def get_connection() -> sqlite3.Connection:
    Path(settings.db_path).parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(settings.db_path), timeout=30)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA journal_mode = WAL")
    return conn


@contextmanager
def connection():
    conn = get_connection()
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def query_all(sql: str, params: Iterable[Any] = ()) -> list[dict]:
    with connection() as conn:
        rows = conn.execute(sql, tuple(params)).fetchall()
    return [dict(row) for row in rows]


def query_one(sql: str, params: Iterable[Any] = ()) -> dict | None:
    with connection() as conn:
        row = conn.execute(sql, tuple(params)).fetchone()
    return dict(row) if row else None


def execute(sql: str, params: Iterable[Any] = ()) -> int:
    with connection() as conn:
        cursor = conn.execute(sql, tuple(params))
        return int(cursor.lastrowid or 0)


def execute_many(sql: str, rows: Iterable[Iterable[Any]]) -> None:
    with connection() as conn:
        conn.executemany(sql, rows)


def get_setting(key: str, default: str = "") -> str:
    row = query_one("SELECT value FROM settings WHERE key = ?", (key,))
    return row["value"] if row else default


def set_setting(key: str, value: str) -> None:
    execute(
        "INSERT INTO settings(key, value) VALUES(?, ?) "
        "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
        (key, value),
    )


def log_event(
    level: str,
    category: str,
    message: str,
    *,
    user_id: int | None = None,
    ip: str = "",
) -> None:
    execute(
        "INSERT INTO system_logs(level, category, message, user_id, ip, created_at) "
        "VALUES(?, ?, ?, ?, ?, ?)",
        (level, category, message[:2000], user_id, ip, utcnow()),
    )


def init_db() -> None:
    settings.data_dir.mkdir(parents=True, exist_ok=True)
    with connection() as conn:
        conn.executescript(SCHEMA)
        columns = {
            row["name"] for row in conn.execute("PRAGMA table_info(users)").fetchall()
        }
        if "avatar_ext" not in columns:
            conn.execute(
                "ALTER TABLE users ADD COLUMN avatar_ext TEXT NOT NULL DEFAULT ''"
            )
        if "status" not in columns:
            conn.execute(
                "ALTER TABLE users ADD COLUMN status TEXT NOT NULL DEFAULT 'approved'"
            )
        if "session_version" not in columns:
            conn.execute(
                "ALTER TABLE users ADD COLUMN session_version INTEGER NOT NULL DEFAULT 1"
            )
        if "oss_quota_bytes" not in columns:
            conn.execute(
                "ALTER TABLE users ADD COLUMN oss_quota_bytes INTEGER"
            )
        for user_row in conn.execute(
            "SELECT id, display_name FROM users WHERE display_name <> ''"
        ).fetchall():
            normalized = unicodedata.normalize(
                "NFC", user_row["display_name"].strip()
            )
            if normalized != user_row["display_name"]:
                conn.execute(
                    "UPDATE users SET display_name = ? WHERE id = ?",
                    (normalized, user_row["id"]),
                )
        share_columns = {
            row["name"] for row in conn.execute("PRAGMA table_info(shares)").fetchall()
        }
        if "nps_task_id" not in share_columns:
            conn.execute("ALTER TABLE shares ADD COLUMN nps_task_id INTEGER")
        if "public_port" not in share_columns:
            conn.execute("ALTER TABLE shares ADD COLUMN public_port INTEGER")
        if "mirror_to_drive" not in share_columns:
            conn.execute(
                "ALTER TABLE shares ADD COLUMN mirror_to_drive INTEGER NOT NULL DEFAULT 0"
            )
        tunnel_columns = {
            row["name"] for row in conn.execute("PRAGMA table_info(nps_tunnels)").fetchall()
        }
        if "nps_task_id" not in tunnel_columns:
            conn.execute("ALTER TABLE nps_tunnels ADD COLUMN nps_task_id INTEGER")
        if "public_port" not in tunnel_columns:
            conn.execute("ALTER TABLE nps_tunnels ADD COLUMN public_port INTEGER")
        if "host_id" not in tunnel_columns:
            conn.execute("ALTER TABLE nps_tunnels ADD COLUMN host_id INTEGER")
        host_columns = {
            row["name"] for row in conn.execute("PRAGMA table_info(nps_hosts)").fetchall()
        }
        if "machine_id" not in host_columns:
            conn.execute("ALTER TABLE nps_hosts ADD COLUMN machine_id TEXT")
        if "hostname" not in host_columns:
            conn.execute("ALTER TABLE nps_hosts ADD COLUMN hostname TEXT NOT NULL DEFAULT ''")
        if "last_user_id" not in host_columns:
            conn.execute("ALTER TABLE nps_hosts ADD COLUMN last_user_id INTEGER")
        conn.execute(
            "CREATE UNIQUE INDEX IF NOT EXISTS idx_nps_hosts_machine "
            "ON nps_hosts(machine_id) WHERE machine_id IS NOT NULL AND machine_id <> ''"
        )
        # 旧版本把每个隧道都建成独立 NPS 客户端。迁移成 host 记录，
        # 保留已经存在的客户端，后续创建隧道只复用对应主机。
        legacy_rows = conn.execute(
            "SELECT * FROM nps_tunnels WHERE nps_client_id IS NOT NULL "
            "AND vkey <> '' AND (host_id IS NULL OR host_id = 0)"
        ).fetchall()
        for row in legacy_rows:
            host = conn.execute(
                "SELECT id FROM nps_hosts WHERE owner_id = ? AND nps_client_id = ? LIMIT 1",
                (row["owner_id"], row["nps_client_id"]),
            ).fetchone()
            if host:
                host_id = int(host["id"])
            else:
                cursor = conn.execute(
                    "INSERT INTO nps_hosts(owner_id, name, nps_client_id, vkey, "
                    "server_addr, server_port, enabled, created_at, updated_at) "
                    "VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (
                        row["owner_id"],
                        str(row["name"] or "NPS 主机")[:80],
                        row["nps_client_id"],
                        row["vkey"],
                        row["server_addr"],
                        row["server_port"],
                        int(row["enabled"] or 1),
                        row["created_at"],
                        row["updated_at"],
                    ),
                )
                host_id = int(cursor.lastrowid or 0)
            conn.execute(
                "UPDATE nps_tunnels SET host_id = ? "
                "WHERE owner_id = ? AND nps_client_id = ?",
                (host_id, row["owner_id"], row["nps_client_id"]),
            )
    stored_secret = get_setting("jwt_secret", "")
    if not stored_secret or stored_secret in {
        "nexhub-dev-secret-change-me",
        "please-change-this-to-a-long-random-secret",
    }:
        set_setting("jwt_secret", secrets.token_urlsafe(48))
    _seed()


def _seed() -> None:
    if query_one("SELECT id FROM users LIMIT 1"):
        return
    now = utcnow()
    account_specs = [
        (settings.admin_username, settings.admin_password, "系统管理员", "admin"),
        ("demo", settings.demo_password, "演示用户", "user"),
    ]
    for username, password, display, role in account_specs:
        generated_admin_password = ""
        if not password and role == "admin":
            password = secrets.token_urlsafe(24)
            generated_admin_password = password
        if not password:
            continue
        password_hash, salt = hash_password(password)
        execute(
            "INSERT INTO users(username, display_name, password_hash, password_salt, role, enabled, created_at) "
            "VALUES(?, ?, ?, ?, ?, 1, ?)",
            (username, display, password_hash, salt, role, now),
        )
        if generated_admin_password:
            password_file = settings.data_dir / "initial_admin_password.txt"
            password_file.write_text(generated_admin_password + "\n", encoding="utf-8")
            try:
                password_file.chmod(0o600)
            except OSError:
                pass
    set_setting("oss_quota_bytes", str(settings.oss_default_quota_gb * 1024 ** 3))
    set_setting("web_base", settings.web_base)
    set_setting("nps_server_addr", settings.nps_server_addr)
    set_setting("nps_server_port", str(settings.nps_server_port))
    set_setting("nps_vkey", settings.nps_vkey)
    set_setting("nps_api_url", settings.nps_api_url)
    set_setting("nps_auth_key", settings.nps_auth_key)
    set_setting("nps_domain", settings.nps_domain)
    log_event("info", "system", "NexHub 服务端初始化完成")
