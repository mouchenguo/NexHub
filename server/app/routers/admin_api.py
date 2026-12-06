"""管理员 API 接口（客户端「服务器管理」中心使用）。

鉴权复用 ``get_admin_user``：未登录 401，普通用户 403。
"""
from __future__ import annotations

from datetime import datetime, timezone

from fastapi import APIRouter, Depends, HTTPException, Query, Request

from .. import db
from ..common import (
    GIB,
    client_ip,
    drive_used,
    global_oss_used,
    quota_bytes,
    share_payload,
    user_oss_used,
    user_payload,
    web_base,
)
from ..config import settings
from ..deps import get_admin_user
from ..drive_service import delete_drive_file_by_id, drive_items
from ..nps_service import check_status as check_nps_status
from ..oss_service import oss_service
from ..registration import (
    STATUS_APPROVED,
    STATUS_REJECTED,
    auto_approve_enabled,
    set_auto_approve,
)
from ..schemas import (
    AdminResetPasswordIn,
    AdminSettingsIn,
    AdminUserQuotaIn,
    AdminUserReviewIn,
)
from ..security import hash_password
from ..share_ops import cancel_share, fetch_share, remove_share

router = APIRouter(prefix="/api/admin", tags=["admin-api"])

MAX_LOGS = 100


def _count(sql: str) -> int:
    row = db.query_one(sql)
    return int(row["count"]) if row else 0


@router.get("/overview")
def overview(
    request: Request,
    limit: int = Query(default=30, ge=1, le=MAX_LOGS),
    admin: dict = Depends(get_admin_user),
):
    oss_used = int(global_oss_used(active_only=True))
    oss_quota = int(quota_bytes())
    oss_percent = int(round(oss_used / oss_quota * 100)) if oss_quota else 0

    rows = db.query_all(
        "SELECT l.created_at, l.level, l.category, l.message, u.username "
        "FROM system_logs l LEFT JOIN users u ON u.id = l.user_id "
        "ORDER BY l.created_at DESC, l.id DESC LIMIT ?",
        (int(limit),),
    )
    started = getattr(request.app.state, "started_at", datetime.now(timezone.utc))
    uptime = datetime.now(timezone.utc) - started
    base = web_base(request)
    return {
        "usage": {
            "oss_used": oss_used,
            "oss_quota": oss_quota,
            "oss_percent": oss_percent,
            "active_shares": _count(
                "SELECT COUNT(*) AS count FROM shares WHERE status = 'active'"
            ),
            "downloads": _count("SELECT COUNT(*) AS count FROM download_logs"),
            "users": _count("SELECT COUNT(*) AS count FROM users"),
            "pending_users": _count(
                "SELECT COUNT(*) AS count FROM users WHERE status = 'pending'"
            ),
            "drive_files": _count("SELECT COUNT(*) AS count FROM drive_files"),
        },
        "logs": [
            {
                "created_at": row["created_at"],
                "level": row["level"],
                "category": row["category"],
                "username": row.get("username") or "",
                "message": row["message"],
            }
            for row in rows
        ],
        "server": {
            "version": settings.version,
            "uptime": f"{int(uptime.total_seconds() // 3600)}h",
            "web_url": f"{base.rstrip('/')}/admin" if base else "/admin",
            "oss_mode": oss_service.status()["mode"],
            "auto_approve": auto_approve_enabled(),
        },
    }


@router.get("/users")
def list_users(admin: dict = Depends(get_admin_user)):
    rows = db.query_all(
        "SELECT u.*, "
        "(SELECT COUNT(*) FROM shares s WHERE s.owner_id = u.id) AS share_count, "
        "(SELECT COUNT(*) FROM drive_files d WHERE d.owner_id = u.id) AS drive_count "
        "FROM users u "
        "ORDER BY CASE u.status WHEN 'pending' THEN 0 WHEN 'rejected' THEN 2 ELSE 1 END, "
        "u.created_at DESC"
    )
    items = []
    for row in rows:
        payload = user_payload(row)
        payload["share_count"] = int(row.get("share_count") or 0)
        payload["drive_count"] = int(row.get("drive_count") or 0)
        items.append(payload)
    return {
        "items": items,
        "global_quota": quota_bytes(),
        "auto_approve": auto_approve_enabled(),
    }


@router.post("/users/{user_id}/review")
def review_user(
    user_id: int,
    payload: AdminUserReviewIn,
    request: Request,
    admin: dict = Depends(get_admin_user),
):
    target = db.query_one("SELECT * FROM users WHERE id = ?", (int(user_id),))
    if not target:
        raise HTTPException(status_code=404, detail="用户不存在")
    if target.get("role") == "admin":
        raise HTTPException(status_code=400, detail="管理员账号无需注册审核")
    if payload.action == "approve":
        db.execute(
            "UPDATE users SET status = ?, enabled = 1 WHERE id = ?",
            (STATUS_APPROVED, int(user_id)),
        )
        message = f"已通过 {target['username']} 的注册审核"
        level = "info"
    else:
        db.execute(
            "UPDATE users SET status = ?, session_version = session_version + 1 WHERE id = ?",
            (STATUS_REJECTED, int(user_id)),
        )
        message = f"已拒绝 {target['username']} 的注册申请"
        level = "warning"
    db.log_event(
        level,
        "admin",
        message,
        user_id=int(admin["id"]),
        ip=client_ip(request),
    )
    updated = db.query_one("SELECT * FROM users WHERE id = ?", (int(user_id),))
    return {"ok": True, "message": message, "user": user_payload(updated)}


@router.post("/users/{user_id}/toggle")
def toggle_user(
    user_id: int,
    request: Request,
    admin: dict = Depends(get_admin_user),
):
    target = db.query_one("SELECT * FROM users WHERE id = ?", (int(user_id),))
    if not target:
        raise HTTPException(status_code=404, detail="用户不存在")
    if int(target["id"]) == int(admin["id"]):
        raise HTTPException(status_code=400, detail="不能封禁当前登录的管理员账号")
    if target.get("role") == "admin":
        raise HTTPException(status_code=400, detail="不能通过客户端封禁管理员账号")
    new_state = 0 if target.get("enabled") else 1
    if new_state == 0:
        db.execute(
            "UPDATE users SET enabled = 0, session_version = session_version + 1 WHERE id = ?",
            (int(user_id),),
        )
    else:
        db.execute("UPDATE users SET enabled = 1 WHERE id = ?", (int(user_id),))
    verb = "启用" if new_state else "封禁"
    db.log_event(
        "warning" if new_state == 0 else "info",
        "admin",
        f"{verb}用户：{target['username']}",
        user_id=int(admin["id"]),
        ip=client_ip(request),
    )
    updated = db.query_one("SELECT * FROM users WHERE id = ?", (int(user_id),))
    return {
        "ok": True,
        "message": f"已{verb}用户 {target['username']}",
        "user": user_payload(updated),
    }


@router.patch("/users/{user_id}/quota")
def update_user_quota(
    user_id: int,
    payload: AdminUserQuotaIn,
    request: Request,
    admin: dict = Depends(get_admin_user),
):
    target = db.query_one("SELECT * FROM users WHERE id = ?", (int(user_id),))
    if not target:
        raise HTTPException(status_code=404, detail="用户不存在")
    if payload.quota_gb is None or payload.quota_gb <= 0:
        db.execute(
            "UPDATE users SET oss_quota_bytes = NULL WHERE id = ?", (int(user_id),)
        )
        desc = "恢复跟随全站默认配额"
    else:
        quota = int(round(float(payload.quota_gb) * GIB))
        db.execute(
            "UPDATE users SET oss_quota_bytes = ? WHERE id = ?",
            (quota, int(user_id)),
        )
        desc = f"调整专属空间为 {payload.quota_gb:.2f} GB"
    db.log_event(
        "warning",
        "admin",
        f"调整用户 {target['username']} 配额：{desc}",
        user_id=int(admin["id"]),
        ip=client_ip(request),
    )
    updated = db.query_one("SELECT * FROM users WHERE id = ?", (int(user_id),))
    return {"ok": True, "message": desc, "user": user_payload(updated)}


@router.post("/users/{user_id}/reset-password")
def reset_user_password(
    user_id: int,
    payload: AdminResetPasswordIn,
    request: Request,
    admin: dict = Depends(get_admin_user),
):
    target = db.query_one("SELECT * FROM users WHERE id = ?", (int(user_id),))
    if not target:
        raise HTTPException(status_code=404, detail="用户不存在")
    password_hash, salt = hash_password(payload.new_password)
    db.execute(
        "UPDATE users SET password_hash = ?, password_salt = ?, "
        "session_version = session_version + 1 WHERE id = ?",
        (password_hash, salt, int(user_id)),
    )
    db.log_event(
        "warning",
        "admin",
        f"管理员重置用户密码：{target['username']}",
        user_id=int(admin["id"]),
        ip=client_ip(request),
    )
    return {"ok": True, "message": f"已重置 {target['username']} 的密码并使其旧会话失效"}


@router.get("/users/{user_id}/files")
def user_files(
    user_id: int,
    request: Request,
    admin: dict = Depends(get_admin_user),
):
    target = db.query_one("SELECT * FROM users WHERE id = ?", (int(user_id),))
    if not target:
        raise HTTPException(status_code=404, detail="用户不存在")
    base = web_base(request)
    share_rows = db.query_all(
        "SELECT s.*, u.username AS owner_username, u.display_name AS owner_display "
        "FROM shares s JOIN users u ON u.id = s.owner_id "
        "WHERE s.owner_id = ? ORDER BY s.created_at DESC",
        (int(user_id),),
    )
    return {
        "user": user_payload(target),
        "drive_files": drive_items(int(user_id)),
        "shares": [share_payload(row, int(admin["id"]), base) for row in share_rows],
    }


@router.delete("/drive-files/{file_id}")
def admin_delete_drive_file(
    file_id: int,
    request: Request,
    admin: dict = Depends(get_admin_user),
):
    try:
        removed = delete_drive_file_by_id(
            int(file_id), int(admin["id"]), client_ip(request)
        )
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    return {
        "ok": True,
        "deleted": removed.get("rel_path") or removed.get("name"),
        "owner_id": int(removed["owner_id"]),
    }


@router.get("/shares")
def list_all_shares(
    request: Request,
    status: str = "",
    q: str = "",
    owner_id: int | None = None,
    admin: dict = Depends(get_admin_user),
):
    where = []
    params: list = []
    if status in ("active", "cancelled"):
        where.append("s.status = ?")
        params.append(status)
    if owner_id is not None:
        where.append("s.owner_id = ?")
        params.append(int(owner_id))
    if q.strip():
        like = f"%{q.strip()}%"
        where.append("(s.name LIKE ? OR u.username LIKE ? OR u.display_name LIKE ?)")
        params.extend([like, like, like])
    clause = "WHERE " + " AND ".join(where) if where else ""
    rows = db.query_all(
        "SELECT s.*, u.username AS owner_username, u.display_name AS owner_display "
        "FROM shares s JOIN users u ON u.id = s.owner_id "
        f"{clause} ORDER BY s.created_at DESC LIMIT 300",
        params,
    )
    base = web_base(request)
    return {
        "items": [share_payload(row, int(admin["id"]), base) for row in rows],
    }


@router.post("/shares/{share_id}/cancel")
def admin_cancel_share(
    share_id: int,
    request: Request,
    admin: dict = Depends(get_admin_user),
):
    share = fetch_share(int(share_id))
    if not share:
        raise HTTPException(status_code=404, detail="共享不存在")
    if share.get("status") == "active":
        cancel_share(share, int(admin["id"]), client_ip(request), reason="管理员关闭")
    return {"ok": True, "message": f"共享「{share['name']}」已关闭"}


@router.delete("/shares/{share_id}")
def admin_delete_share(
    share_id: int,
    request: Request,
    admin: dict = Depends(get_admin_user),
):
    share = fetch_share(int(share_id))
    if not share:
        raise HTTPException(status_code=404, detail="共享不存在")
    remove_share(share, int(admin["id"]), client_ip(request))
    return {"ok": True, "message": f"共享「{share['name']}」已删除"}


@router.get("/settings")
def get_admin_settings(request: Request, admin: dict = Depends(get_admin_user)):
    global_quota = quota_bytes()
    base = web_base(request)
    return {
        "oss_quota_bytes": global_quota,
        "oss_quota_gb": round(global_quota / GIB, 2),
        "oss_used": int(global_oss_used(active_only=True)),
        "registration_auto_approve": auto_approve_enabled(),
        "web_base": db.get_setting("web_base", settings.web_base),
        "oss": oss_service.status(),
        "nps_status": check_nps_status(timeout=0.8),
        "server_version": settings.version,
        "web_admin_url": f"{base.rstrip('/')}/admin" if base else "/admin",
    }


@router.patch("/settings")
def update_admin_settings(
    payload: AdminSettingsIn,
    request: Request,
    admin: dict = Depends(get_admin_user),
):
    changes: list[str] = []
    if payload.oss_quota_gb is not None:
        quota = int(round(float(payload.oss_quota_gb) * GIB))
        db.set_setting("oss_quota_bytes", str(quota))
        changes.append(f"全站配额={payload.oss_quota_gb:.1f}GB")
    if payload.registration_auto_approve is not None:
        set_auto_approve(bool(payload.registration_auto_approve))
        changes.append(
            f"自动审核={'开启' if payload.registration_auto_approve else '关闭'}"
        )
    if payload.web_base is not None:
        value = payload.web_base.strip().rstrip("/")
        if value and not value.startswith(("http://", "https://")):
            raise HTTPException(status_code=400, detail="域名必须以 http(s):// 开头")
        db.set_setting("web_base", value)
        changes.append(f"公网域名={value or '自动'}")
    if payload.oss_network is not None:
        try:
            endpoint = oss_service.switch_network(payload.oss_network)
        except Exception as exc:  # noqa: BLE001
            raise HTTPException(status_code=400, detail=f"切换 OSS 网络失败：{exc}") from exc
        db.set_setting("oss_network", payload.oss_network)
        changes.append(f"OSS网络={payload.oss_network}({endpoint})")

    if changes:
        db.log_event(
            "info",
            "admin",
            "修改服务器设置：" + "，".join(changes),
            user_id=int(admin["id"]),
            ip=client_ip(request),
        )
    return get_admin_settings(request, admin)


@router.get("/logs")
def admin_logs(
    level: str = "",
    category: str = "",
    limit: int = Query(default=60, ge=1, le=200),
    admin: dict = Depends(get_admin_user),
):
    where = []
    params: list = []
    if level in ("info", "warning", "error"):
        where.append("l.level = ?")
        params.append(level)
    if category.strip():
        where.append("l.category = ?")
        params.append(category.strip())
    clause = "WHERE " + " AND ".join(where) if where else ""
    params.append(int(limit))
    rows = db.query_all(
        "SELECT l.created_at, l.level, l.category, l.message, l.ip, u.username "
        "FROM system_logs l LEFT JOIN users u ON u.id = l.user_id "
        f"{clause} ORDER BY l.created_at DESC, l.id DESC LIMIT ?",
        params,
    )
    return {"items": rows}
