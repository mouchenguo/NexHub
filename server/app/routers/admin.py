"""ECS Web 管理后台（1Panel 简约风格）。

管理员通过 HttpOnly Cookie 登录；普通用户无法访问。
"""
from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlencode

from fastapi import APIRouter, Depends, Form, HTTPException, Request
from fastapi.responses import RedirectResponse

from .. import db
from ..common import GIB, client_ip, global_oss_used, quota_bytes, user_oss_used
from ..config import settings
from ..deps import ADMIN_COOKIE, admin_page_user, issue_token, use_secure_cookie
from ..nps_service import active_temp_tunnels, check_status, get_config as get_nps_config, save_config as save_nps_config
from ..oss_service import oss_service
from ..rate_limit import enforce_rate_limit
from ..registration import (
    STATUS_APPROVED,
    STATUS_LABELS,
    STATUS_PENDING,
    STATUS_REJECTED,
    auto_approve_enabled,
    set_auto_approve,
    status_error,
)
from ..restart_service import (
    RestartUnsupported,
    restart_hint,
    schedule_restart,
    strategy as restart_strategy,
)
from ..security import hash_password, verify_password
from ..share_ops import cancel_share, fetch_share, remove_share
from ..templating import render
from ..update_apply import (
    UpdateError,
    apply_server_update,
    read_pending,
)
from ..update_service import check_for_server_update

router = APIRouter(tags=["admin"])

LEVEL_LABELS = {"info": "信息", "warning": "警告", "error": "错误"}
CATEGORY_LABELS = {
    "auth": "认证",
    "share": "共享",
    "download": "下载",
    "device": "设备",
    "oss": "OSS",
    "nps": "NPS",
    "admin": "管理",
    "system": "系统",
    "error": "错误",
}


def _redirect(url: str, message: str = "", message_type: str = "success") -> RedirectResponse:
    if message:
        separator = "&" if "?" in url else "?"
        url = f"{url}{separator}{urlencode({'msg': message, 'type': message_type})}"
    return RedirectResponse(url, status_code=303)


def _base_context(admin: dict, active: str, title: str) -> dict:
    return {
        "admin": admin,
        "active": active,
        "title": title,
        "version": settings.version,
        "message": "",
        "message_type": "success",
    }


# ---------------------------------------------------------------------- 登录
@router.get("/admin/login")
def admin_login_page(request: Request):
    token = request.cookies.get(ADMIN_COOKIE, "")
    if token:
        from ..deps import _user_from_token  # 内部复用

        user = _user_from_token(token)
        if user and user.get("role") == "admin":
            return RedirectResponse("/admin", status_code=303)
    return render(request, "admin/login.html", {"title": "管理员登录", "version": settings.version})


@router.post("/admin/login")
def admin_login(
    request: Request,
    username: str = Form(...),
    password: str = Form(...),
):
    ip = client_ip(request)
    enforce_rate_limit(
        f"admin-login:{ip}",
        limit=10,
        window_seconds=300,
        message="登录尝试过于频繁",
    )
    user = db.query_one("SELECT * FROM users WHERE username = ?", (username.strip(),))
    if (
        not user
        or user.get("role") != "admin"
        or not verify_password(password, user["password_hash"], user["password_salt"])
    ):
        db.log_event("warning", "auth", f"管理后台登录失败：{username}", ip=ip)
        return render(
            request,
            "admin/login.html",
            {
                "title": "管理员登录",
                "version": settings.version,
                "error": "账号或密码错误，或该账号不是管理员",
                "username": username,
            },
        )
    if str(user.get("status") or STATUS_APPROVED) != STATUS_APPROVED:
        return render(
            request,
            "admin/login.html",
            {
                "title": "管理员登录",
                "version": settings.version,
                "error": status_error(str(user.get("status") or STATUS_APPROVED)),
            },
        )
    if not user.get("enabled"):
        return render(
            request,
            "admin/login.html",
            {"title": "管理员登录", "version": settings.version, "error": "账号已被禁用"},
        )
    token = issue_token(user)
    db.execute("UPDATE users SET last_login = ? WHERE id = ?", (db.utcnow(), user["id"]))
    db.log_event(
        "info", "auth", "管理员登录 Web 后台", user_id=user["id"], ip=ip
    )
    response = RedirectResponse("/admin", status_code=303)
    response.set_cookie(
        ADMIN_COOKIE,
        token,
        max_age=settings.token_ttl_hours * 3600,
        httponly=True,
        samesite="strict",
        secure=use_secure_cookie(request),
        path="/",
    )
    return response


@router.get("/admin/logout")
def admin_logout(request: Request, admin: dict = Depends(admin_page_user)):
    db.log_event("info", "auth", "管理员退出 Web 后台", user_id=admin["id"], ip=client_ip(request))
    response = RedirectResponse("/admin/login", status_code=303)
    response.delete_cookie(ADMIN_COOKIE, path="/")
    return response


# ---------------------------------------------------------------------- 仪表盘
@router.get("/admin")
def admin_dashboard(request: Request, admin: dict = Depends(admin_page_user)):
    context = _base_context(admin, "dashboard", "仪表盘")
    users = db.query_one("SELECT COUNT(*) AS count FROM users")
    pending_users = db.query_one(
        "SELECT COUNT(*) AS count FROM users WHERE status = ?", (STATUS_PENDING,)
    )
    shares = db.query_one("SELECT COUNT(*) AS count FROM shares WHERE status = 'active'")
    downloads = db.query_one("SELECT COUNT(*) AS count FROM download_logs")
    recent_shares = db.query_all(
        "SELECT s.*, u.username AS owner_username FROM shares s JOIN users u ON u.id = s.owner_id "
        "ORDER BY s.created_at DESC LIMIT 6"
    )
    recent_logs = db.query_all(
        "SELECT * FROM system_logs ORDER BY created_at DESC, id DESC LIMIT 8"
    )
    oss_used = global_oss_used(active_only=True)
    quota = quota_bytes()
    started = getattr(request.app.state, "started_at", datetime.now(timezone.utc))
    uptime = datetime.now(timezone.utc) - started
    nps = check_status(timeout=0.8)
    context.update(
        {
            "stats": {
                "users": int(users["count"]) if users else 0,
                "pending_users": int(pending_users["count"]) if pending_users else 0,
                "shares": int(shares["count"]) if shares else 0,
                "downloads": int(downloads["count"]) if downloads else 0,
                "oss_used": oss_used,
                "oss_quota": quota,
                "oss_percent": round(oss_used / quota * 100, 1) if quota else 0,
            },
            "recent_shares": recent_shares,
            "recent_logs": recent_logs,
            "oss_mode": oss_service.status()["mode"],
            "nps_status": nps,
            "uptime": f"{int(uptime.total_seconds() // 3600)} 小时 "
            f"{int(uptime.total_seconds() % 3600 // 60)} 分钟",
            "message": request.query_params.get("msg", ""),
            "message_type": request.query_params.get("type", "success"),
        }
    )
    return render(request, "admin/dashboard.html", context)


# ---------------------------------------------------------------------- 用户
@router.get("/admin/users")
def admin_users(request: Request, admin: dict = Depends(admin_page_user)):
    context = _base_context(admin, "users", "用户管理")
    rows = db.query_all(
        "SELECT u.*, "
        "(SELECT COUNT(*) FROM shares s WHERE s.owner_id = u.id) AS share_count, "
        "(SELECT COUNT(*) FROM drive_files d WHERE d.owner_id = u.id) AS drive_count "
        "FROM users u "
        "ORDER BY CASE u.status WHEN 'pending' THEN 0 WHEN 'rejected' THEN 2 ELSE 1 END, "
        "u.created_at DESC"
    )
    for row in rows:
        uid = int(row["id"])
        row["oss_used"] = user_oss_used(uid)
        row["oss_quota"] = quota_bytes(uid)
    pending = db.query_one(
        "SELECT COUNT(*) AS count FROM users WHERE status = ?", (STATUS_PENDING,)
    )
    context.update(
        {
            "users": rows,
            "quota": quota_bytes(),
            "pending_count": int(pending["count"]) if pending else 0,
            "auto_approve": auto_approve_enabled(),
            "status_labels": STATUS_LABELS,
            "message": request.query_params.get("msg", ""),
            "message_type": request.query_params.get("type", "success"),
        }
    )
    return render(request, "admin/users.html", context)


@router.post("/admin/users/{user_id}/quota")
def admin_user_quota(
    user_id: int,
    request: Request,
    quota_gb: str = Form(default=""),
    admin: dict = Depends(admin_page_user),
):
    target = db.query_one("SELECT * FROM users WHERE id = ?", (user_id,))
    if not target:
        return _redirect("/admin/users", "用户不存在", "error")
    raw = quota_gb.strip()
    if not raw or raw == "0":
        db.execute("UPDATE users SET oss_quota_bytes = NULL WHERE id = ?", (user_id,))
        msg = f"已恢复 {target['username']} 跟随全站默认配额"
    else:
        try:
            gb_val = float(raw)
        except ValueError:
            return _redirect("/admin/users", "空间配额请输入数字（GB）", "error")
        if gb_val < 0:
            return _redirect("/admin/users", "空间配额不能为负数", "error")
        if gb_val == 0:
            db.execute("UPDATE users SET oss_quota_bytes = NULL WHERE id = ?", (user_id,))
            msg = f"已恢复 {target['username']} 跟随全站默认配额"
        else:
            db.execute(
                "UPDATE users SET oss_quota_bytes = ? WHERE id = ?",
                (int(round(gb_val * GIB)), user_id),
            )
            msg = f"已调整 {target['username']} 空间上限为 {gb_val:.2f} GB"
    db.log_event(
        "warning",
        "admin",
        msg,
        user_id=admin["id"],
        ip=client_ip(request),
    )
    return _redirect("/admin/users", msg)


@router.post("/admin/users/{user_id}/toggle")
def admin_toggle_user(
    user_id: int,
    request: Request,
    admin: dict = Depends(admin_page_user),
):
    target = db.query_one("SELECT * FROM users WHERE id = ?", (user_id,))
    if not target:
        return _redirect("/admin/users", "用户不存在", "error")
    if int(target["id"]) == int(admin["id"]):
        return _redirect("/admin/users", "不能禁用当前登录的管理员账号", "error")
    if target.get("role") == "admin":
        return _redirect("/admin/users", "管理员账号请通过数据库或 CLI 调整", "error")
    new_state = 0 if target["enabled"] else 1
    if new_state == 0:
        db.execute(
            "UPDATE users SET enabled = 0, session_version = session_version + 1 WHERE id = ?",
            (user_id,),
        )
    else:
        db.execute("UPDATE users SET enabled = 1 WHERE id = ?", (user_id,))
    db.log_event(
        "warning" if new_state == 0 else "info",
        "admin",
        f"{'禁用' if new_state == 0 else '启用'}用户：{target['username']}",
        user_id=admin["id"],
        ip=client_ip(request),
    )
    return _redirect(
        "/admin/users", f"已{'启用' if new_state else '禁用'}用户 {target['username']}"
    )


@router.post("/admin/users/{user_id}/review")
def admin_review_user(
    user_id: int,
    request: Request,
    action: str = Form(...),
    admin: dict = Depends(admin_page_user),
):
    target = db.query_one("SELECT * FROM users WHERE id = ?", (user_id,))
    if not target:
        return _redirect("/admin/users", "用户不存在", "error")
    if target.get("role") == "admin":
        return _redirect("/admin/users", "管理员账号无需注册审核", "error")
    action = action.strip().lower()
    if action not in ("approve", "reject"):
        return _redirect("/admin/users", "无效的审核操作", "error")
    if action == "approve":
        db.execute(
            "UPDATE users SET status = ?, enabled = 1 WHERE id = ?",
            (STATUS_APPROVED, user_id),
        )
        message = f"已通过 {target['username']} 的注册审核"
        level = "info"
    else:
        db.execute(
            "UPDATE users SET status = ? WHERE id = ?", (STATUS_REJECTED, user_id)
        )
        message = f"已拒绝 {target['username']} 的注册申请"
        level = "warning"
    db.log_event(
        level,
        "admin",
        message,
        user_id=admin["id"],
        ip=client_ip(request),
    )
    return _redirect("/admin/users", message)


@router.post("/admin/users/{user_id}/reset-password")
def admin_reset_password(
    user_id: int,
    request: Request,
    new_password: str = Form(...),
    admin: dict = Depends(admin_page_user),
):
    target = db.query_one("SELECT * FROM users WHERE id = ?", (user_id,))
    if not target:
        return _redirect("/admin/users", "用户不存在", "error")
    if len(new_password) < 10:
        return _redirect("/admin/users", "新密码至少需要 10 位", "error")
    password_hash, salt = hash_password(new_password)
    db.execute(
        "UPDATE users SET password_hash = ?, password_salt = ?, "
        "session_version = session_version + 1 WHERE id = ?",
        (password_hash, salt, user_id),
    )
    db.log_event(
        "warning",
        "admin",
        f"重置用户密码：{target['username']}",
        user_id=admin["id"],
        ip=client_ip(request),
    )
    return _redirect("/admin/users", f"已重置 {target['username']} 的密码")


# ---------------------------------------------------------------------- 共享
@router.get("/admin/shares")
def admin_shares(
    request: Request,
    admin: dict = Depends(admin_page_user),
    status: str = "",
    q: str = "",
):
    context = _base_context(admin, "shares", "共享资源")
    where = []
    params: list = []
    if status in ("active", "cancelled"):
        where.append("s.status = ?")
        params.append(status)
    if q:
        where.append("(s.name LIKE ? OR u.username LIKE ?)")
        params.extend([f"%{q}%", f"%{q}%"])
    clause = "WHERE " + " AND ".join(where) if where else ""
    rows = db.query_all(
        "SELECT s.*, u.username AS owner_username, u.display_name AS owner_display "
        "FROM shares s JOIN users u ON u.id = s.owner_id "
        f"{clause} ORDER BY s.created_at DESC LIMIT 500",
        params,
    )
    context.update(
        {
            "shares": rows,
            "status": status,
            "q": q,
            "message": request.query_params.get("msg", ""),
            "message_type": request.query_params.get("type", "success"),
        }
    )
    return render(request, "admin/shares.html", context)


@router.post("/admin/shares/{share_id}/cancel")
def admin_cancel_share(
    share_id: int,
    request: Request,
    admin: dict = Depends(admin_page_user),
):
    share = fetch_share(share_id)
    if not share:
        return _redirect("/admin/shares", "共享不存在", "error")
    if share["status"] == "active":
        cancel_share(share, int(admin["id"]), client_ip(request), reason="管理员关闭")
    return _redirect("/admin/shares", f"共享「{share['name']}」已关闭")


@router.post("/admin/shares/{share_id}/delete")
def admin_delete_share(
    share_id: int,
    request: Request,
    admin: dict = Depends(admin_page_user),
):
    share = fetch_share(share_id)
    if not share:
        return _redirect("/admin/shares", "共享不存在", "error")
    remove_share(share, int(admin["id"]), client_ip(request))
    return _redirect("/admin/shares", f"共享「{share['name']}」已删除")


@router.get("/admin/shares/{share_id}/logs")
def admin_share_logs(
    share_id: int,
    request: Request,
    admin: dict = Depends(admin_page_user),
):
    share = fetch_share(share_id)
    if not share:
        raise HTTPException(status_code=404, detail="共享不存在")
    rows = db.query_all(
        "SELECT d.*, u.username FROM download_logs d LEFT JOIN users u ON u.id = d.user_id "
        "WHERE d.share_id = ? ORDER BY d.created_at DESC LIMIT 300",
        (share_id,),
    )
    context = _base_context(admin, "shares", f"访问日志 · {share['name']}")
    context.update({"share": share, "logs": rows})
    return render(request, "admin/share_logs.html", context)


# ---------------------------------------------------------------------- OSS
@router.get("/admin/oss")
def admin_oss(request: Request, admin: dict = Depends(admin_page_user)):
    context = _base_context(admin, "oss", "OSS 系统配置")
    objects = db.query_one(
        "SELECT COUNT(*) AS count, COALESCE(SUM(size), 0) AS bytes FROM oss_objects"
    )
    active_oss = db.query_one(
        "SELECT COUNT(*) AS count, COALESCE(SUM(total_size), 0) AS bytes FROM shares "
        "WHERE storage_type = 'oss' AND status = 'active'"
    )
    context.update(
        {
            "quota": quota_bytes(),
            "used": global_oss_used(active_only=True),
            "object_count": int(objects["count"]) if objects else 0,
            "object_bytes": int(objects["bytes"]) if objects else 0,
            "active_oss_count": int(active_oss["count"]) if active_oss else 0,
            "oss": oss_service.status(),
            "message": request.query_params.get("msg", ""),
            "message_type": request.query_params.get("type", "success"),
        }
    )
    return render(request, "admin/oss.html", context)


@router.post("/admin/oss")
def admin_oss_update(
    request: Request,
    quota_gb: float = Form(...),
    admin: dict = Depends(admin_page_user),
):
    if quota_gb <= 0:
        return _redirect("/admin/oss", "容量上限必须大于 0", "error")
    quota = int(quota_gb * 1024 ** 3)
    db.set_setting("oss_quota_bytes", str(quota))
    db.log_event(
        "warning",
        "admin",
        f"更新 OSS 全局容量上限为 {quota_gb:.1f} GB",
        user_id=admin["id"],
        ip=client_ip(request),
    )
    if quota < global_oss_used(active_only=True):
        return _redirect(
            "/admin/oss",
            "容量上限已更新，但当前占用已超过上限；下次发布 OSS 共享将自动清理最早共享",
            "warning",
        )
    return _redirect("/admin/oss", "OSS 容量上限已更新")


@router.post("/admin/oss/network")
def admin_oss_network(
    request: Request,
    network: str = Form(...),
    admin: dict = Depends(admin_page_user),
):
    mode = network.strip().lower()
    labels = {"public": "公网", "internal": "内网"}
    if mode not in labels:
        return _redirect("/admin/oss", "OSS 网络类型不合法", "error")
    try:
        endpoint = oss_service.switch_network(mode)
    except Exception as exc:
        db.log_event(
            "warning",
            "oss",
            f"切换 OSS 网络失败：{exc}",
            user_id=admin["id"],
            ip=client_ip(request),
        )
        return _redirect("/admin/oss", f"切换失败：{exc}", "error")
    db.set_setting("oss_network", mode)
    db.log_event(
        "warning",
        "oss",
        f"切换 OSS 网络为{labels[mode]}：{endpoint}",
        user_id=admin["id"],
        ip=client_ip(request),
    )
    return _redirect("/admin/oss", f"OSS 已切换到{labels[mode]} endpoint")


# ---------------------------------------------------------------------- NPS
@router.get("/admin/nps")
def admin_nps(request: Request, admin: dict = Depends(admin_page_user)):
    from .admin_api import build_admin_nps_snapshot

    snap = build_admin_nps_snapshot()
    context = _base_context(admin, "nps", "NPS 客户端与穿透管理")
    context.update(
        {
            "config": get_nps_config(),
            "status": snap["status"],
            "nps_api_error": snap["api_error"],
            "nps_summary": snap["summary"],
            "nps_clients": snap["clients"],
            "nps_tunnels": snap["tunnels"],
            "tunnels": active_temp_tunnels(),
            "message": request.query_params.get("msg", ""),
            "message_type": request.query_params.get("type", "success"),
        }
    )
    return render(request, "admin/nps.html", context)


@router.post("/admin/nps/clients")
def admin_nps_create_client_form(
    request: Request,
    remark: str = Form(default=""),
    vkey: str = Form(default=""),
    admin: dict = Depends(admin_page_user),
):
    from ..nps_api import NpsApiError, create_client as nps_create_client
    from ..security import generate_token

    clean_remark = remark.strip()
    if not clean_remark:
        return _redirect("/admin/nps", "备注 / 主机名不能为空", "error")
    try:
        client = nps_create_client(clean_remark, vkey.strip() or generate_token(24))
    except NpsApiError as exc:
        return _redirect("/admin/nps", f"创建客户端失败：{exc}", "error")
    db.log_event(
        "info",
        "admin",
        f"网页后台创建 NPS 客户端：{clean_remark}（#{client['id']}）",
        user_id=int(admin["id"]),
        ip=client_ip(request),
    )
    return _redirect("/admin/nps", f"已创建 NPS 客户端 #{client['id']}（{clean_remark}）")


@router.post("/admin/nps/clients/{client_id}/remark")
def admin_nps_edit_client_remark_form(
    client_id: int,
    request: Request,
    remark: str = Form(default=""),
    admin: dict = Depends(admin_page_user),
):
    from ..nps_api import NpsApiError, update_client as nps_update_client

    clean_remark = remark.strip()
    if not clean_remark:
        return _redirect("/admin/nps", "备注不能为空", "error")
    try:
        nps_update_client(int(client_id), clean_remark)
    except NpsApiError as exc:
        return _redirect("/admin/nps", f"修改备注失败：{exc}", "error")
    db.log_event(
        "info",
        "admin",
        f"网页后台修改 NPS 客户端 #{client_id} 备注为：{clean_remark}",
        user_id=int(admin["id"]),
        ip=client_ip(request),
    )
    return _redirect("/admin/nps", f"已更新客户端 #{client_id} 备注")


@router.post("/admin/nps/clients/{client_id}/toggle")
def admin_nps_toggle_client_form(
    client_id: int,
    request: Request,
    enabled: int = Form(default=1),
    admin: dict = Depends(admin_page_user),
):
    from ..nps_api import NpsApiError, set_client_enabled as nps_set_client_enabled

    target = bool(int(enabled))
    try:
        nps_set_client_enabled(int(client_id), target)
    except NpsApiError as exc:
        return _redirect("/admin/nps", f"切换客户端状态失败：{exc}", "error")
    db.execute(
        "UPDATE nps_hosts SET enabled = ?, updated_at = ? WHERE nps_client_id = ?",
        (1 if target else 0, db.utcnow(), int(client_id)),
    )
    return _redirect("/admin/nps", f"客户端 #{client_id} 已{'启用' if target else '停用'}")


@router.post("/admin/nps/clients/{client_id}/delete")
def admin_nps_delete_client_form(
    client_id: int,
    request: Request,
    admin: dict = Depends(admin_page_user),
):
    from ..nps_api import NpsApiError, delete_client as nps_delete_client

    try:
        nps_delete_client(int(client_id))
    except NpsApiError as exc:
        return _redirect("/admin/nps", f"删除客户端失败：{exc}", "error")
    db.execute("DELETE FROM nps_tunnels WHERE nps_client_id = ?", (int(client_id),))
    db.execute("DELETE FROM nps_hosts WHERE nps_client_id = ?", (int(client_id),))
    db.log_event(
        "warning",
        "admin",
        f"网页后台删除 NPS 客户端 #{client_id}",
        user_id=int(admin["id"]),
        ip=client_ip(request),
    )
    return _redirect("/admin/nps", f"已删除 NPS 客户端 #{client_id}")


@router.post("/admin/nps/tasks/{tunnel_id}/toggle")
def admin_nps_toggle_task_form(
    tunnel_id: int,
    request: Request,
    source: str = Form(default="nps"),
    enabled: int = Form(default=1),
    admin: dict = Depends(admin_page_user),
):
    from ..nps_api import NpsApiError, set_tunnel_enabled as nps_set_tunnel_enabled

    target = bool(int(enabled))
    if source == "nexhub_conf":
        db.execute(
            "UPDATE nps_tunnels SET enabled = ?, updated_at = ? WHERE id = ?",
            (1 if target else 0, db.utcnow(), int(tunnel_id)),
        )
    else:
        try:
            nps_set_tunnel_enabled(int(tunnel_id), target)
        except NpsApiError as exc:
            return _redirect("/admin/nps", f"切换隧道状态失败：{exc}", "error")
        db.execute(
            "UPDATE nps_tunnels SET enabled = ?, updated_at = ? WHERE nps_task_id = ?",
            (1 if target else 0, db.utcnow(), int(tunnel_id)),
        )
    return _redirect("/admin/nps", f"隧道 #{tunnel_id} 已{'启用' if target else '停用'}")


@router.post("/admin/nps/tasks/{tunnel_id}/delete")
def admin_nps_delete_task_form(
    tunnel_id: int,
    request: Request,
    source: str = Form(default="nps"),
    admin: dict = Depends(admin_page_user),
):
    from ..nps_api import NpsApiError, delete_tunnel as nps_delete_tunnel

    if source == "nexhub_conf":
        db.execute("DELETE FROM nps_tunnels WHERE id = ?", (int(tunnel_id),))
    else:
        try:
            nps_delete_tunnel(int(tunnel_id))
        except NpsApiError as exc:
            return _redirect("/admin/nps", f"删除隧道失败：{exc}", "error")
        db.execute("DELETE FROM nps_tunnels WHERE nps_task_id = ?", (int(tunnel_id),))
    return _redirect("/admin/nps", f"已删除隧道 #{tunnel_id}")


@router.post("/admin/nps")
def admin_nps_update(
    request: Request,
    server_addr: str = Form(default=""),
    server_port: int = Form(default=8024),
    vkey: str = Form(default=""),
    api_url: str = Form(default=""),
    auth_key: str = Form(default=""),
    domain: str = Form(default=""),
    admin: dict = Depends(admin_page_user),
):
    if not (1 <= int(server_port) <= 65535):
        return _redirect("/admin/nps", "nps 端口不合法", "error")
    payload = {
        "nps_server_addr": server_addr.strip(),
        "nps_server_port": int(server_port),
        "nps_api_url": api_url.strip(),
        "nps_domain": domain.strip(),
    }
    if vkey.strip():
        payload["nps_vkey"] = vkey.strip()
    if auth_key.strip():
        payload["nps_auth_key"] = auth_key.strip()
    save_nps_config(payload)
    db.log_event(
        "info", "admin", "更新 nps 穿透配置", user_id=admin["id"], ip=client_ip(request)
    )
    return _redirect("/admin/nps", "nps 配置已保存")


@router.post("/admin/nps/tunnels/{share_id}/cancel")
def admin_close_tunnel(
    share_id: int,
    request: Request,
    admin: dict = Depends(admin_page_user),
):
    share = fetch_share(share_id)
    if not share:
        return _redirect("/admin/nps", "穿透通道不存在", "error")
    cancel_share(share, int(admin["id"]), client_ip(request), reason="管理员关闭通道")
    return _redirect("/admin/nps", "穿透通道已关闭")


# ---------------------------------------------------------------------- 日志
@router.get("/admin/logs")
def admin_logs(
    request: Request,
    admin: dict = Depends(admin_page_user),
    category: str = "",
    level: str = "",
    q: str = "",
):
    context = _base_context(admin, "logs", "全局日志")
    where = []
    params: list = []
    if category:
        where.append("l.category = ?")
        params.append(category)
    if level in ("info", "warning", "error"):
        where.append("l.level = ?")
        params.append(level)
    if q:
        where.append("l.message LIKE ?")
        params.append(f"%{q}%")
    clause = "WHERE " + " AND ".join(where) if where else ""
    rows = db.query_all(
        "SELECT l.*, u.username FROM system_logs l LEFT JOIN users u ON u.id = l.user_id "
        f"{clause} ORDER BY l.created_at DESC, l.id DESC LIMIT 500",
        params,
    )
    categories = db.query_all("SELECT DISTINCT category FROM system_logs ORDER BY category")
    context.update(
        {
            "logs": rows,
            "categories": [row["category"] for row in categories],
            "category": category,
            "level": level,
            "q": q,
            "level_labels": LEVEL_LABELS,
            "category_labels": CATEGORY_LABELS,
        }
    )
    return render(request, "admin/logs.html", context)


# ---------------------------------------------------------------------- 设置
@router.get("/admin/settings")
def admin_settings(request: Request, admin: dict = Depends(admin_page_user)):
    context = _base_context(admin, "settings", "系统设置")
    update_check = None
    update_error = ""
    if request.query_params.get("check", "").strip().lower() in (
        "1",
        "true",
        "yes",
        "on",
    ):
        try:
            update_check = check_for_server_update(
                settings.version,
                settings.update_feed_url,
                mirror_url=settings.update_mirror_url,
            )
            db.log_event(
                "info",
                "system",
                f"检查服务端更新：当前 v{update_check.current_version}，"
                f"最新 v{update_check.latest_version}，"
                f"{'发现新版本' if update_check.update_available else '已是最新'}",
                user_id=admin["id"],
                ip=client_ip(request),
            )
        except Exception as exc:
            update_error = str(exc) or exc.__class__.__name__
            db.log_event(
                "warning",
                "system",
                f"检查服务端更新失败：{update_error}",
                user_id=admin["id"],
                ip=client_ip(request),
            )
    pending = read_pending()
    ask_restart = bool(pending) and request.query_params.get("restart", "").strip().lower() in (
        "1",
        "true",
        "yes",
        "on",
    )
    context.update(
        {
            "cfg": settings,
            "web_base_value": db.get_setting("web_base", settings.web_base),
            "auto_approve_value": auto_approve_enabled(),
            "oss": oss_service.status(),
            "secret_is_default": not bool(db.get_setting("jwt_secret", "")),
            "update_check": update_check,
            "update_error": update_error,
            "update_feed_url": settings.update_feed_url,
            "update_mirror_url": settings.update_mirror_url,
            "pending_restart": pending,
            "ask_restart": ask_restart,
            "restart_hint": restart_hint() if pending else "",
            "message": request.query_params.get("msg", ""),
            "message_type": request.query_params.get("type", "success"),
        }
    )
    return render(request, "admin/settings.html", context)


@router.post("/admin/settings")
def admin_settings_update(
    request: Request,
    web_base: str = Form(default=""),
    registration_auto_approve: str = Form(default=""),
    admin: dict = Depends(admin_page_user),
):
    value = web_base.strip().rstrip("/")
    if value and not value.startswith(("http://", "https://")):
        return _redirect("/admin/settings", "域名必须以 http(s):// 开头", "error")
    db.set_setting("web_base", value)
    auto_approve = registration_auto_approve.strip().lower() in ("1", "true", "yes", "on")
    set_auto_approve(auto_approve)
    db.log_event(
        "info",
        "admin",
        f"更新系统设置：域名={value or '（使用请求地址）'}，"
        f"注册自动审核={'开启' if auto_approve else '关闭'}",
        user_id=admin["id"],
        ip=client_ip(request),
    )
    return _redirect("/admin/settings", "系统设置已保存")


@router.post("/admin/settings/apply-update")
def admin_apply_update(
    request: Request,
    force: str = Form(default=""),
    admin: dict = Depends(admin_page_user),
):
    """一键更新：下载 → 校验 → 备份 → 安装，完成后提示重启。"""
    force_apply = force.strip().lower() in ("1", "true", "yes", "on")
    try:
        info = check_for_server_update(
            settings.version,
            settings.update_feed_url,
            mirror_url=settings.update_mirror_url,
        )
        result = apply_server_update(
            info,
            mirror_url=settings.update_mirror_url,
            force=force_apply,
        )
    except Exception as exc:
        message = str(exc) or exc.__class__.__name__
        db.log_event(
            "error",
            "system",
            f"一键更新服务端失败：{message}",
            user_id=admin["id"],
            ip=client_ip(request),
        )
        return _redirect("/admin/settings", f"一键更新失败：{message}", "error")

    backup_name = Path(str(result.get("backup", ""))).name or "未备份"
    db.log_event(
        "warning",
        "system",
        f"一键更新服务端：v{result.get('previous_version')} → v{result.get('version')}，"
        f"备份 {result.get('backup')}，等待重启生效",
        user_id=admin["id"],
        ip=client_ip(request),
    )
    return _redirect(
        "/admin/settings?restart=1",
        f"已安装 v{result.get('version')}（备份 {backup_name}），重启服务端后生效",
    )


@router.post("/admin/settings/restart")
def admin_restart_server(
    request: Request,
    admin: dict = Depends(admin_page_user),
):
    """重启服务端，让刚安装的版本生效。"""
    pending = read_pending()
    try:
        outcome = schedule_restart()
    except RestartUnsupported as exc:
        db.log_event(
            "warning",
            "system",
            f"服务端自动重启不可用：{exc}",
            user_id=admin["id"],
            ip=client_ip(request),
        )
        return _redirect("/admin/settings", f"自动重启不可用：{exc}", "error")
    except Exception as exc:
        return _redirect("/admin/settings", f"重启失败：{exc}", "error")

    db.log_event(
        "warning",
        "system",
        f"管理员触发服务端重启（{outcome['mode']}）：{outcome['detail']}",
        user_id=admin["id"],
        ip=client_ip(request),
    )
    context = _base_context(admin, "settings", "重启服务端")
    context.update(
        {
            "mode": outcome["mode"],
            "detail": outcome["detail"],
            "command": " ".join(outcome.get("command") or []),
            "target_version": pending.get("version", settings.version),
            "current_version": settings.version,
        }
    )
    return render(request, "admin/restarting.html", context)


@router.post("/admin/settings/rotate-secret")
def admin_rotate_secret(
    request: Request,
    new_secret: str = Form(...),
    admin: dict = Depends(admin_page_user),
):
    if len(new_secret.strip()) < 16:
        return _redirect("/admin/settings", "新密钥至少需要 16 个字符", "error")
    db.set_setting("jwt_secret", new_secret.strip())
    db.log_event(
        "warning",
        "admin",
        "轮换后端签名密钥，所有登录会话已失效",
        user_id=admin["id"],
        ip=client_ip(request),
    )
    response = RedirectResponse(
        "/admin/login?" + urlencode({"msg": "密钥已轮换，请重新登录"}), status_code=303
    )
    response.delete_cookie(ADMIN_COOKIE, path="/")
    return response
