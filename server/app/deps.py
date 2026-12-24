"""鉴权依赖：Bearer Token 与管理员 Web 会话。"""
from __future__ import annotations

from fastapi import Header, HTTPException, Request

from . import db
from .compat import require_compatible_client
from .security import create_token, decode_token

ADMIN_COOKIE = "nexhub_admin"


def use_secure_cookie(request: Request) -> bool:
    """按浏览器实际使用的协议决定 Web 登录 Cookie 是否加 Secure。

    HTTPS 由外层反向代理终止时，内层代理必须保留 X-Forwarded-Proto，
    Uvicorn 才会把 request.url.scheme 识别为 https。不能在明文 HTTP 上
    强行加 Secure：浏览器不会保存/回传这种 Cookie，会导致登录后立刻掉线。
    """
    return request.url.scheme == "https"


def _user_from_token(token: str) -> dict | None:
    payload = decode_token(token)
    if not payload:
        return None
    user = db.query_one("SELECT * FROM users WHERE id = ?", (payload.get("sub"),))
    if not user or not user.get("enabled"):
        return None
    if str(user.get("status") or "approved") != "approved":
        return None
    try:
        if int(payload.get("sv", 0)) != int(user.get("session_version") or 1):
            return None
    except (TypeError, ValueError):
        return None
    return user


def _bearer_token(authorization: str | None) -> str:
    if not authorization:
        return ""
    scheme, _, token = authorization.partition(" ")
    return token.strip() if scheme.lower() == "bearer" else ""


def get_current_user(
    request: Request, authorization: str | None = Header(default=None)
) -> dict:
    bearer = _bearer_token(authorization)
    token = bearer or request.cookies.get(ADMIN_COOKIE, "")
    user = _user_from_token(token)
    if not user:
        raise HTTPException(status_code=401, detail="未登录或登录状态已失效")
    # 版本检查针对桌面客户端（Bearer Token）。网页端使用浏览器 Cookie 会话，
    # 普通下载链接/表单无法附加 X-NexHub-Client-Version 请求头，不应被拦截。
    if bearer:
        require_compatible_client(request)
    return user


def get_optional_user(
    request: Request, authorization: str | None = Header(default=None)
) -> dict | None:
    token = _bearer_token(authorization) or request.cookies.get(ADMIN_COOKIE, "")
    return _user_from_token(token)


def get_admin_user(
    request: Request, authorization: str | None = Header(default=None)
) -> dict:
    bearer = _bearer_token(authorization)
    token = bearer or request.cookies.get(ADMIN_COOKIE, "")
    user = _user_from_token(token)
    if not user:
        raise HTTPException(status_code=401, detail="管理员未登录")
    if bearer:
        require_compatible_client(request)
    if user.get("role") != "admin":
        raise HTTPException(status_code=403, detail="需要管理员权限")
    return user


def admin_page_user(request: Request) -> dict:
    """管理后台页面依赖：未登录时 303 跳转到登录页。"""
    token = request.cookies.get(ADMIN_COOKIE, "")
    user = _user_from_token(token)
    if not user or user.get("role") != "admin":
        raise HTTPException(
            status_code=303, headers={"Location": "/admin/login"}, detail="redirect"
        )
    return user


def issue_token(user: dict) -> str:
    return create_token(
        int(user["id"]),
        user.get("role", "user"),
        session_version=int(user.get("session_version") or 1),
    )
