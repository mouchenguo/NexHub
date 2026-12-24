"""客户端兼容层冒烟测试。"""
from __future__ import annotations

import os
import shutil
import sys
from pathlib import Path

CLIENT_ROOT = Path(__file__).resolve().parents[1]
PROJECT_ROOT = CLIENT_ROOT.parent
DATA = PROJECT_ROOT / ".tmp" / "compat_smoke"
if DATA.exists():
    shutil.rmtree(DATA)
DATA.mkdir(parents=True)
os.environ["NEXHUB_DATA_DIR"] = str(DATA)
sys.path.insert(0, str(CLIENT_ROOT))

from nexhub.api_client import ApiClient, ApiError  # noqa: E402
from nexhub.compat import (  # noqa: E402
    FEATURE_AUTO_TUNNEL,
    FEATURE_PROFILE_UPDATE,
    ServerCompatibility,
)
from nexhub.config import (  # noqa: E402
    AppConfig,
    OFFICIAL_SERVER_URL,
    build_server_url,
    upgrade_legacy_official_server_url,
)
from nexhub.paths import VERSION  # noqa: E402
from nexhub.services.tunnel_service import TunnelService  # noqa: E402


def check(condition: bool, message: str) -> None:
    if not condition:
        raise AssertionError(message)
    print("PASS:", message)


current = ServerCompatibility.from_payload(
    {
        "version": "0.1.0-beta",
        "api_version": 1,
        "min_client_version": "0.1.0-beta",
        "features": ["auto_tunnel", "registration", "profile_update"],
    }
)
check(
    current.checked
    and not current.legacy
    and current.supports(FEATURE_AUTO_TUNNEL)
    and current.supports(FEATURE_PROFILE_UPDATE)
    and not current.message,
    "当前服务端兼容信息识别",
)

legacy = ServerCompatibility.from_payload(
    {"status": "ok", "version": "0.0.9", "service": "nexhub-server"}
)
check(
    legacy.checked
    and legacy.legacy
    and legacy.supports(FEATURE_AUTO_TUNNEL)
    and "旧版" in legacy.warning,
    "旧服务端降级为 legacy 兼容模式并保留尝试入口",
)

missing_feature = ServerCompatibility.from_payload(
    {
        "version": "0.1.0-beta",
        "api_version": 1,
        "min_client_version": "0.1.0-beta",
        "features": ["registration"],
    }
)
check(
    missing_feature.checked
    and not missing_feature.supports(FEATURE_AUTO_TUNNEL)
    and not missing_feature.supports(FEATURE_PROFILE_UPDATE),
    "新服务端明确缺少能力时禁用新功能",
)

future = ServerCompatibility.from_payload(
    {
        "version": "0.2.0-beta",
        "api_version": 2,
        "min_client_version": "0.1.0-beta",
        "features": ["auto_tunnel", "new_feature"],
    }
)
check(
    future.server_newer and future.supports(FEATURE_AUTO_TUNNEL) and future.warning,
    "服务端协议较新时保留能力并提示升级客户端",
)

too_old = ServerCompatibility.from_payload(
    {
        "version": "0.2.0-beta",
        "api_version": 1,
        "min_client_version": "9.9.9",
        "features": ["auto_tunnel"],
    }
)
check(too_old.client_too_old and bool(too_old.error), "客户端低于最低版本时给出错误")

unknown = ServerCompatibility.from_payload({})
check(
    not unknown.checked
    and unknown.supports(FEATURE_AUTO_TUNNEL)
    and unknown.supports(FEATURE_PROFILE_UPDATE),
    "未检查时保持乐观兼容",
)

client = ApiClient(AppConfig())
check(
    client.session.headers.get("X-NexHub-Client-Version") == VERSION
    and client.session.headers.get("X-NexHub-Client-Api-Version") == "1",
    "客户端请求携带版本头",
)
client.close()


class MissingAutoApi:
    def auto_nps_tunnel(self, _payload: dict) -> dict:
        raise ApiError("请求的资源不存在", 404)


config = AppConfig()
config.demo_mode = False
config.device_name = "compat-test"
service = TunnelService(config, MissingAutoApi(), demo=None)
try:
    service.auto_configure_local()
except RuntimeError as exc:
    check("服务端版本过低" in str(exc), "旧服务端 404 转为明确的兼容提示")
else:
    raise AssertionError("旧服务端 404 未转换为兼容提示")

check(
    upgrade_legacy_official_server_url("http://47.108.130.177:80")
    == OFFICIAL_SERVER_URL
    and upgrade_legacy_official_server_url("http://nexhub.oyeah.top")
    == OFFICIAL_SERVER_URL
    and upgrade_legacy_official_server_url("https://nexhub.oyeah.top")
    == OFFICIAL_SERVER_URL,
    "旧版官方 HTTP 服务器地址自动升级为 HTTPS",
)
check(
    upgrade_legacy_official_server_url("http://192.168.1.9:8000")
    == "http://192.168.1.9:8000",
    "自定义 HTTP 服务器地址保持原样",
)
legacy_config = AppConfig.from_dict(
    {
        "server_url": "http://47.108.130.177:80",
        "saved_account": {
            "username": "admin",
            "server_url": "http://47.108.130.177:80",
        },
    }
)
check(
    legacy_config.server_url == OFFICIAL_SERVER_URL
    and legacy_config.saved_account["server_url"] == OFFICIAL_SERVER_URL,
    "旧配置及记住的账号一起迁移到 HTTPS",
)
self_hosted_config = AppConfig.from_dict(
    {
        "server_url": "http://192.168.1.9:8000",
        "saved_account": {"username": "admin", "server_url": "http://192.168.1.9:8000"},
    }
)
check(
    self_hosted_config.server_url == "http://192.168.1.9:8000"
    and self_hosted_config.saved_account["server_url"] == "http://192.168.1.9:8000",
    "自定义服务器配置不被强制升级",
)
check(
    build_server_url("http", "47.108.130.177", 80) == OFFICIAL_SERVER_URL
    and build_server_url("http", "nexhub.oyeah.top", 8000) == OFFICIAL_SERVER_URL
    and build_server_url("https", "nexhub.oyeah.top", 443)
    == "https://nexhub.oyeah.top:443",
    "登录、注册和设置表单构建的官方 HTTP 地址自动升级为 HTTPS",
)
check(
    build_server_url("http", "192.168.1.9", 8000) == "http://192.168.1.9:8000",
    "设置表单保留自定义 HTTP 服务器地址",
)

print("\nALL COMPATIBILITY CHECKS PASSED")
