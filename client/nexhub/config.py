"""本地配置模块（JSON 持久化）。

注意：客户端配置中 **绝不保存阿里云 OSS AccessKey / Secret**。
OSS 的全部读写都由 ECS 后端代理，客户端只保存服务器地址与普通设置。
"""
from __future__ import annotations

import json
import re
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from .paths import config_path, default_download_dir, remembered_avatar_path

THEME_CHOICES = ("dark", "light", "system")
SURFACE_CHOICES = ("solid", "liquid_glass")
OFFICIAL_SERVER_URL = "https://nexhub.oyeah.top"
_OFFICIAL_SERVER_HOSTS = frozenset({"nexhub.oyeah.top", "47.108.130.177"})


def normalize_server_url(raw: str) -> str:
    """补全协议并去掉末尾斜杠，例如 ``1.2.3.4`` -> ``http://1.2.3.4``。"""
    value = (raw or "").strip().rstrip("/")
    if not value:
        return ""
    if not re.match(r"^https?://", value, re.IGNORECASE):
        value = "http://" + value
    return value


def upgrade_legacy_official_server_url(raw: str) -> str:
    """把旧版官方服务的明文 HTTP 地址升级为 HTTPS。

    v0.3.0 的 EasyTier 连接要求通过 HTTPS 下发组网密钥。老客户端保存的
    ``http://47.108.130.177:80`` 等地址会在升级后自动切换，避免用户看到
    “组网密钥只能通过 HTTPS 获取”。自定义服务器保持原样，由用户明确选择协议。
    """
    value = normalize_server_url(raw)
    if not value:
        return ""
    try:
        parsed = urlsplit(value)
    except ValueError:
        return value
    if (parsed.scheme or "").lower() != "http":
        return value
    if (parsed.hostname or "").lower() not in _OFFICIAL_SERVER_HOSTS:
        return value
    return OFFICIAL_SERVER_URL


def split_server_url(raw: str) -> tuple[str, str, int]:
    """把服务器 URL 拆成 ``(http/https, IP或域名, 端口)``。"""
    value = normalize_server_url(raw) or "http://127.0.0.1"
    try:
        parsed = urlsplit(value)
    except ValueError:
        return "http", "127.0.0.1", 80
    scheme = (parsed.scheme or "http").lower()
    if scheme not in ("http", "https"):
        scheme = "http"
    host = parsed.hostname or "127.0.0.1"
    try:
        port = parsed.port
    except ValueError:
        port = None
    if not port:
        port = 443 if scheme == "https" else 80
    return scheme, host, int(port)


def build_server_url(scheme: str, host: str, port: int) -> str:
    """由协议、IP/域名和端口生成统一 URL，始终保留端口。

    官方服务器的 HTTP 地址（包括登录、注册和设置里手动填写的）统一
    规范为 HTTPS，避免组网密钥接口因明文协议而被拒绝。
    """
    scheme = (scheme or "http").strip().lower()
    if scheme not in ("http", "https"):
        scheme = "http"
    value = (host or "").strip().strip("/")
    if not value:
        return ""
    if value.lower().startswith(("http://", "https://")):
        value = value.split("://", 1)[1]
    value = value.split("/", 1)[0]
    if not value.startswith("["):
        if value.count(":") == 1:
            host_part, port_part = value.rsplit(":", 1)
            if port_part.isdigit():
                value = host_part
        elif ":" in value:
            value = f"[{value}]"
    elif "]" not in value:
        value = value.split("]", 1)[0] + "]"
    try:
        port_value = int(port)
    except (TypeError, ValueError):
        port_value = 443 if scheme == "https" else 80
    if port_value < 1 or port_value > 65535:
        port_value = 443 if scheme == "https" else 80
    return upgrade_legacy_official_server_url(f"{scheme}://{value}:{port_value}")


@dataclass
class NpsConfig:
    """nps 内网穿透客户端参数（客户端本地使用）。"""

    server_addr: str = ""
    server_port: int = 8024
    vkey: str = ""
    web_domain: str = ""
    host_domain: str = ""
    local_port: int = 8765

    @classmethod
    def from_dict(cls, data: dict[str, Any] | None) -> "NpsConfig":
        data = data or {}
        return cls(
            server_addr=str(data.get("server_addr", "")),
            server_port=_as_int(data.get("server_port"), 8024),
            vkey=str(data.get("vkey", "")),
            web_domain=str(data.get("web_domain", "")),
            host_domain=str(data.get("host_domain", "")),
            local_port=_as_int(data.get("local_port"), 8765),
        )


@dataclass
class AppConfig:
    """客户端完整本地配置。"""

    theme: str = "dark"
    server_url: str = "http://127.0.0.1"
    download_dir: str = field(default_factory=lambda: str(default_download_dir()))
    local_api_port: int = 8765
    nps: NpsConfig = field(default_factory=NpsConfig)
    # RDP 主机；password_enc 为 AES-GCM 密文，绝不保存明文密码
    rdp_hosts: list[dict[str, Any]] = field(default_factory=list)
    # 在线设备心跳标识（同一账号多台电脑）
    device_id: str = ""
    device_name: str = ""
    # 记住我：只保存 DPAPI 加密后的用户名/密码，不保存明文 token
    remember_me: bool = False
    auto_login_enabled: bool = False
    credential_enc: str = ""
    saved_account: dict[str, Any] = field(default_factory=dict)
    # 登录会话（仅内存使用，to_dict 不落盘）
    token: str = ""
    username: str = ""
    display_name: str = ""
    role: str = "user"
    demo_mode: bool = False
    # 插件广场 API 地址（默认值固定；设置页可修改）
    plugin_market_url: str = "http://47.108.130.177:8001/nexhub/plugin"
    # 旧版插件过滤字段（仅用于老配置迁移，新逻辑不再写入）
    disabled_plugins: list[str] = field(default_factory=list)
    # 插件宿主进程是否在运行；下次启动时在后台恢复（不自动弹窗）
    active_plugins: list[str] = field(default_factory=list)
    # ---------------- 工作空间（v0.1.7+） ----------------
    # 隐藏的内置页面 id；home / settings 为固定项，读写时强制忽略
    workspace_hidden_pages: list[str] = field(default_factory=list)
    # 已加载到工作空间的插件 id（有侧栏选项卡）；与“进程是否运行”解耦
    workspace_loaded_plugins: list[str] = field(default_factory=list)
    # 预留的选项卡顺序（第一阶段只写不读，固定“内置在前、插件在后”）
    workspace_tab_order: list[str] = field(default_factory=list)
    # 我的网盘排版：comfortable（宽松卡片）/ compact（紧凑列表），页面内一键切换
    drive_density: str = "comfortable"
    # 表面材质模式：liquid_glass（液态玻璃）/ solid（经典实色）
    surface_mode: str = "liquid_glass"
    # 按键与胶囊圆角（px，范围 4..20；>=16 时在标准高度下呈全圆角胶囊）
    button_radius: int = 16
    liquid_glass_ready: bool = True

    # ------------------------------------------------------------------
    @classmethod
    def load(cls, path: Path | None = None) -> "AppConfig":
        target = path or config_path()
        if not target.exists():
            cfg = cls()
            cfg.save(target)
            return cfg
        try:
            raw = json.loads(target.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            raw = {}
        return cls.from_dict(raw)

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> "AppConfig":
        theme = str(raw.get("theme", "dark"))
        config = cls(
            theme=theme if theme in THEME_CHOICES else "dark",
            server_url=upgrade_legacy_official_server_url(
                str(raw.get("server_url", ""))
            )
            or "http://127.0.0.1",
            download_dir=str(raw.get("download_dir") or default_download_dir()),
            local_api_port=_as_int(raw.get("local_api_port"), 8765),
            nps=NpsConfig.from_dict(raw.get("nps")),
            rdp_hosts=[
                item for item in raw.get("rdp_hosts", []) if isinstance(item, dict)
            ],
            device_id=str(raw.get("device_id", "")),
            device_name=str(raw.get("device_name", "")),
            remember_me=bool(raw.get("remember_me", False)),
            auto_login_enabled=bool(
                raw.get("auto_login_enabled", bool(raw.get("remember_me", False)))
            ),
            credential_enc=str(raw.get("credential_enc", "")),
            saved_account=_saved_account(raw.get("saved_account")),
            token=str(raw.get("token", "")),
            username=str(raw.get("username", "")),
            display_name=str(raw.get("display_name", "")),
            role=str(raw.get("role", "user")),
            demo_mode=bool(raw.get("demo_mode", False)),
            plugin_market_url=str(
                raw.get("plugin_market_url")
                or "http://47.108.130.177:8001/nexhub/plugin"
            ),
            disabled_plugins=[
                str(item)
                for item in raw.get("disabled_plugins", [])
                if isinstance(item, str)
            ],
            active_plugins=[
                str(item)
                for item in raw.get("active_plugins", [])
                if isinstance(item, str)
            ],
            workspace_hidden_pages=[
                str(item)
                for item in raw.get("workspace_hidden_pages", [])
                if isinstance(item, str)
            ],
            workspace_loaded_plugins=[
                str(item)
                for item in raw.get("workspace_loaded_plugins", [])
                if isinstance(item, str)
            ],
            workspace_tab_order=[
                str(item)
                for item in raw.get("workspace_tab_order", [])
                if isinstance(item, str)
            ],
            drive_density=_density(raw.get("drive_density")),
            surface_mode=(
                _surface_mode(raw.get("surface_mode"))
                if raw.get("liquid_glass_ready")
                else "liquid_glass"
            ),
            button_radius=_button_radius(raw.get("button_radius")),
            liquid_glass_ready=True,
        )
        # 运行期标记，不是 dataclass 字段，因此不会被 to_dict() 写盘。
        # 老版本升级时缺少该键：由 WorkspaceRegistry 按“已安装且未禁用”初始化。
        config.workspace_bootstrap = "workspace_loaded_plugins" not in raw
        return config

    # ------------------------------------------------------------------
    def to_dict(self) -> dict[str, Any]:
        data = asdict(self)
        # token 只在内存中使用；重启后通过加密凭证重新登录。
        data.pop("token", None)
        # 防御性清理：即使旧版本误存了 OSS 凭证，也永不写入磁盘
        for key in ("oss_access_key_id", "oss_access_key_secret", "oss"):
            data.pop(key, None)
        return data

    def save(self, path: Path | None = None) -> None:
        target = path or config_path()
        target.parent.mkdir(parents=True, exist_ok=True)
        tmp = target.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(self.to_dict(), ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(target)

    def update(self, **values: Any) -> None:
        for key, value in values.items():
            if hasattr(self, key):
                setattr(self, key, value)
        self.save()

    @property
    def is_admin(self) -> bool:
        return self.role == "admin"

    @property
    def is_logged_in(self) -> bool:
        return bool(self.demo_mode or self.token)

    def enter_demo(self, *, keep_remembered: bool = False) -> None:
        self.token = ""
        self.username = "demo"
        self.display_name = "请登录"
        self.role = "user"
        self.demo_mode = True
        self.auto_login_enabled = False
        if not keep_remembered:
            self.remember_me = False
            self.credential_enc = ""
            self.saved_account = {}
        self.save()

    def clear_remembered_account(self) -> None:
        self.remember_me = False
        self.auto_login_enabled = False
        self.credential_enc = ""
        self.saved_account = {}
        try:
            remembered_avatar_path().unlink(missing_ok=True)
        except OSError:
            pass
        self.save()

    def clear_session(self) -> None:
        self.token = ""
        self.username = ""
        self.display_name = ""
        self.role = "user"
        self.demo_mode = False
        self.remember_me = False
        self.auto_login_enabled = False
        self.credential_enc = ""
        self.saved_account = {}
        self.save()

    @property
    def download_path(self) -> Path:
        path = Path(self.download_dir).expanduser()
        path.mkdir(parents=True, exist_ok=True)
        return path


def _as_int(value: Any, default: int) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _density(value: Any) -> str:
    text = str(value or "").strip().lower()
    return text if text in ("comfortable", "compact") else "comfortable"


def _surface_mode(value: Any) -> str:
    text = str(value or "").strip().lower()
    return text if text in SURFACE_CHOICES else "liquid_glass"


def _button_radius(value: Any) -> int:
    return max(4, min(20, _as_int(value, 16)))


def _saved_account(value: Any) -> dict[str, str]:
    if not isinstance(value, dict):
        return {}
    username = str(value.get("username", "")).strip()
    if not username:
        return {}
    return {
        "username": username,
        "display_name": str(value.get("display_name") or username).strip(),
        "role": str(value.get("role") or "user").strip(),
        "server_url": upgrade_legacy_official_server_url(
            str(value.get("server_url") or "")
        ),
    }
