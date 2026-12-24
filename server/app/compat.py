"""服务端协议版本、能力声明与最低客户端版本检查。"""
from __future__ import annotations

from fastapi import HTTPException, Request

from .config import settings
from .update_service import version_key

# 协议版本只在 API 发生不兼容变化时递增。
API_VERSION = 1
MIN_CLIENT_VERSION = "0.1.8"

# 客户端通过 /api/health 读取能力列表，避免仅凭版本号猜测功能。
FEATURES = (
    "auth",
    "registration",
    "registration_review",
    "shares",
    "devices",
    "nps_hosts",
    "nps_tunnels",
    "intranet_tunnel",
    "auto_tunnel",
    "server_update_check",
    "profile_update",
    "admin_manage",
    "mesh",
)


def server_info() -> dict:
    return {
        "version": settings.version,
        "api_version": API_VERSION,
        "min_client_version": MIN_CLIENT_VERSION,
        "features": list(FEATURES),
    }


def request_client_version(request: Request) -> str:
    raw = request.headers.get("x-nexhub-client-version", "").strip()
    return raw.lstrip("v")


def client_needs_update(request: Request) -> bool:
    """Missing or explicitly older clients must update before using features."""
    client_version = request_client_version(request)
    if not client_version:
        return True
    return version_key(client_version) < version_key(MIN_CLIENT_VERSION)


def require_compatible_client(request: Request) -> None:
    """Reject every feature API until the client meets the current minimum."""
    client_version = request_client_version(request)
    if client_needs_update(request):
        raise HTTPException(
            status_code=426,
            detail=(
                f"客户端 v{client_version or '未知'} 版本过低，最低要求 "
                f"v{MIN_CLIENT_VERSION}。登录可完成，但所有功能需升级后使用"
            ),
        )


def auth_server_info(request: Request) -> dict:
    """Return an auth-compatible handshake plus an explicit mandatory update flag.

    Older clients cannot parse a newer minimum version without aborting login.
    Their auth response therefore advertises their own version as session-compatible,
    while every protected endpoint still enforces ``MIN_CLIENT_VERSION``.
    """
    info = server_info()
    needs_update = client_needs_update(request)
    client_version = request_client_version(request)
    info.update(
        {
            "update_required": needs_update,
            "required_client_version": MIN_CLIENT_VERSION,
            "update_url": "/nexhub/downloads",
        }
    )
    if needs_update:
        info["min_client_version"] = client_version or "0.0.0"
    return info
