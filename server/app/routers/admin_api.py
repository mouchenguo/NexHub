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
    AdminNpsClientCreateIn,
    AdminNpsClientUpdateIn,
    AdminNpsTunnelCreateIn,
    AdminResetPasswordIn,
    AdminSettingsIn,
    AdminUserQuotaIn,
    AdminUserReviewIn,
)
from ..nps_api import (
    NpsApiError,
    create_client as nps_create_client,
    create_tcp_tunnel as nps_create_tcp_tunnel,
    delete_client as nps_delete_client,
    delete_tunnel as nps_delete_tunnel,
    list_clients as nps_list_clients,
    list_tunnels as nps_list_tunnels,
    set_client_enabled as nps_set_client_enabled,
    set_tunnel_enabled as nps_set_tunnel_enabled,
    update_client as nps_update_client,
)
from ..nps_service import get_config as get_nps_config
from ..security import generate_token, hash_password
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


# ---------------------------------------------------------------------- NPS 管理
def _gv(row: dict, *keys: str, default=None):
    for key in keys:
        if key in row:
            return row[key]
        for actual, val in row.items():
            if actual.lower() == key.lower():
                return val
    return default


def build_admin_nps_snapshot() -> dict:
    """合并 NPS 实时客户端/隧道 与 NexHub 本地主机/隧道记录。"""
    cfg = get_nps_config()
    probe = check_nps_status(timeout=1.0)
    api_error = ""
    raw_clients: list[dict] = []
    raw_tunnels: list[dict] = []
    try:
        raw_clients = nps_list_clients(limit=1000)
    except NpsApiError as exc:
        api_error = str(exc)
    try:
        raw_tunnels = nps_list_tunnels("tcp", limit=1000)
    except NpsApiError as exc:
        if not api_error:
            api_error = str(exc)

    hosts_by_cid: dict[int, dict] = {}
    for h in db.query_all(
        "SELECT h.*, u.username AS owner_username, lu.username AS last_username "
        "FROM nps_hosts h "
        "LEFT JOIN users u ON u.id = h.owner_id "
        "LEFT JOIN users lu ON lu.id = h.last_user_id"
    ):
        cid = int(h.get("nps_client_id") or 0)
        if cid > 0:
            hosts_by_cid[cid] = h

    db_tunnels = db.query_all(
        "SELECT t.*, u.username AS owner_username FROM nps_tunnels t "
        "LEFT JOIN users u ON u.id = t.owner_id ORDER BY t.id DESC"
    )
    db_tunnel_count_by_cid: dict[int, int] = {}
    for t in db_tunnels:
        cid = int(t.get("nps_client_id") or 0)
        if cid > 0:
            db_tunnel_count_by_cid[cid] = db_tunnel_count_by_cid.get(cid, 0) + 1

    nps_tunnel_count_by_cid: dict[int, int] = {}
    for item in raw_tunnels:
        client_obj = _gv(item, "Client", "client") or {}
        cid = int(_gv(client_obj, "Id", "id", default=0) or _gv(item, "ClientId", default=0) or 0)
        if cid > 0:
            nps_tunnel_count_by_cid[cid] = nps_tunnel_count_by_cid.get(cid, 0) + 1

    clients: list[dict] = []
    seen_cids: set[int] = set()
    client_map: dict[int, dict] = {}
    for row in raw_clients:
        cid = int(_gv(row, "Id", "id", default=0) or 0)
        if cid <= 0:
            continue
        seen_cids.add(cid)
        host = hosts_by_cid.get(cid)
        flow = _gv(row, "Flow", "flow") or {}
        flow_in = int(_gv(flow, "InletFlow", "inlet_flow", default=0) or 0)
        flow_out = int(_gv(flow, "ExportFlow", "export_flow", default=0) or 0)
        remark = str(_gv(row, "Remark", "remark", default="") or "")
        is_nexhub = host is not None or remark.startswith("NexHub/")
        entry = {
            "client_id": cid,
            "remark": remark or (host.get("name") if host else f"Client #{cid}"),
            "vkey": str(_gv(row, "VerifyKey", "vkey", "verify_key", default="") or ""),
            "version": str(_gv(row, "Version", "version", default="") or ""),
            "enabled": bool(_gv(row, "Status", "status", default=True)),
            "online": bool(_gv(row, "IsConnect", "is_connect", default=False)),
            "now_conn": int(_gv(row, "NowConn", "now_conn", default=0) or 0),
            "flow_in": flow_in,
            "flow_out": flow_out,
            "flow_total": flow_in + flow_out,
            "rate_limit": int(_gv(row, "RateLimit", "rate_limit", default=0) or 0),
            "max_conn": int(_gv(row, "MaxConn", "max_conn", default=0) or 0),
            "max_tunnel": int(_gv(row, "MaxTunnelNum", "max_tunnel", default=0) or 0),
            "source": "nexhub" if is_nexhub else "external",
            "host_id": int(host["id"]) if host else None,
            "machine_id": str(host.get("machine_id") or "") if host else "",
            "hostname": str(host.get("hostname") or host.get("name") or "") if host else "",
            "owner_username": str(host.get("owner_username") or "") if host else "",
            "last_username": str(host.get("last_username") or "") if host else "",
            "nps_tunnel_count": nps_tunnel_count_by_cid.get(cid, 0),
            "db_tunnel_count": db_tunnel_count_by_cid.get(cid, 0),
            "tunnel_count": max(
                nps_tunnel_count_by_cid.get(cid, 0),
                db_tunnel_count_by_cid.get(cid, 0),
            ),
        }
        clients.append(entry)
        client_map[cid] = entry

    clients.sort(key=lambda c: (0 if c["online"] else 1, 0 if c["source"] == "nexhub" else 1, c["client_id"]))

    tunnels: list[dict] = []
    seen_task_ids: set[int] = set()
    for item in raw_tunnels:
        task_id = int(_gv(item, "Id", "id", default=0) or 0)
        seen_task_ids.add(task_id)
        client_obj = _gv(item, "Client", "client") or {}
        cid = int(_gv(client_obj, "Id", "id", default=0) or 0)
        target_obj = _gv(item, "Target", "target") or {}
        target_str = (
            str(_gv(target_obj, "TargetStr", "target_str", default="") or "")
            if isinstance(target_obj, dict)
            else str(target_obj or "")
        )
        flow = _gv(item, "Flow", "flow") or {}
        t_in = int(_gv(flow, "InletFlow", "inlet_flow", default=0) or 0)
        t_out = int(_gv(flow, "ExportFlow", "export_flow", default=0) or 0)
        cinfo = client_map.get(cid)
        c_remark = cinfo["remark"] if cinfo else str(_gv(client_obj, "Remark", "remark", default="") or f"#{cid}")
        c_source = cinfo["source"] if cinfo else ("nexhub" if c_remark.startswith("NexHub/") else "external")
        tunnels.append(
            {
                "id": task_id,
                "source": "nps",
                "task_id": task_id,
                "db_id": None,
                "client_id": cid,
                "client_remark": c_remark,
                "client_source": c_source,
                "client_online": bool(cinfo["online"]) if cinfo else bool(_gv(client_obj, "IsConnect", default=False)),
                "remark": str(_gv(item, "Remark", "remark", default="") or ""),
                "public_port": int(_gv(item, "Port", "port", default=0) or 0),
                "target": target_str,
                "enabled": bool(_gv(item, "Status", "status", default=True)),
                "flow_total": t_in + t_out,
                "now_conn": int(_gv(item, "NowConn", "now_conn", default=0) or 0),
            }
        )

    for row in db_tunnels:
        task_id = int(row.get("nps_task_id") or 0)
        if task_id and task_id in seen_task_ids:
            continue
        cid = int(row.get("nps_client_id") or 0)
        cinfo = client_map.get(cid)
        tunnels.append(
            {
                "id": int(row["id"]),
                "source": "nexhub_conf",
                "task_id": task_id or None,
                "db_id": int(row["id"]),
                "client_id": cid,
                "client_remark": cinfo["remark"] if cinfo else f"#{cid}",
                "client_source": cinfo["source"] if cinfo else "nexhub",
                "client_online": bool(cinfo["online"]) if cinfo else False,
                "remark": f"{row.get('name') or ''} (@{row.get('owner_username') or ''})".strip(),
                "public_port": int(row.get("public_port") or 0),
                "target": f"{row.get('local_host') or '127.0.0.1'}:{row.get('local_port') or ''}",
                "enabled": bool(row.get("enabled", 1)),
                "flow_total": 0,
                "now_conn": 0,
            }
        )

    return {
        "status": probe,
        "config": {
            "server_addr": str(cfg.get("server_addr") or ""),
            "server_port": int(cfg.get("server_port") or 8024),
            "domain": str(cfg.get("domain") or ""),
            "api_url": str(cfg.get("api_url") or ""),
        },
        "api_error": api_error,
        "summary": {
            "total_clients": len(clients),
            "online_clients": sum(1 for c in clients if c["online"]),
            "nexhub_clients": sum(1 for c in clients if c["source"] == "nexhub"),
            "external_clients": sum(1 for c in clients if c["source"] == "external"),
            "total_tunnels": len(tunnels),
        },
        "clients": clients,
        "tunnels": tunnels,
    }


@router.get("/nps/clients")
def admin_nps_clients(admin: dict = Depends(get_admin_user)):
    return build_admin_nps_snapshot()


@router.post("/nps/clients")
def admin_nps_create_client(
    payload: AdminNpsClientCreateIn,
    request: Request,
    admin: dict = Depends(get_admin_user),
):
    vkey = payload.vkey or generate_token(24)
    try:
        client = nps_create_client(payload.remark, vkey)
        if any(
            v > 0
            for v in (
                payload.rate_limit,
                payload.flow_limit,
                payload.max_conn,
                payload.max_tunnel,
            )
        ):
            nps_update_client(
                int(client["id"]),
                payload.remark,
                rate_limit=payload.rate_limit,
                flow_limit=payload.flow_limit,
                max_conn=payload.max_conn,
                max_tunnel=payload.max_tunnel,
            )
    except NpsApiError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc
    db.log_event(
        "info",
        "admin",
        f"创建 NPS 客户端：{payload.remark}（#{client['id']}）",
        user_id=int(admin["id"]),
        ip=client_ip(request),
    )
    return {"ok": True, "client": client}


@router.patch("/nps/clients/{client_id}")
def admin_nps_update_client(
    client_id: int,
    payload: AdminNpsClientUpdateIn,
    request: Request,
    admin: dict = Depends(get_admin_user),
):
    try:
        if any(
            v is not None
            for v in (
                payload.remark,
                payload.rate_limit,
                payload.flow_limit,
                payload.max_conn,
                payload.max_tunnel,
            )
        ):
            nps_update_client(
                int(client_id),
                payload.remark,
                rate_limit=payload.rate_limit,
                flow_limit=payload.flow_limit,
                max_conn=payload.max_conn,
                max_tunnel=payload.max_tunnel,
            )
        if payload.enabled is not None:
            nps_set_client_enabled(int(client_id), bool(payload.enabled))
    except NpsApiError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc
    db.log_event(
        "info",
        "admin",
        f"更新 NPS 客户端 #{client_id}",
        user_id=int(admin["id"]),
        ip=client_ip(request),
    )
    return {"ok": True}


@router.post("/nps/clients/{client_id}/toggle")
def admin_nps_toggle_client(
    client_id: int,
    enabled: bool = Query(...),
    request: Request = None,
    admin: dict = Depends(get_admin_user),
):
    try:
        nps_set_client_enabled(int(client_id), bool(enabled))
    except NpsApiError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc
    db.execute(
        "UPDATE nps_hosts SET enabled = ?, updated_at = ? WHERE nps_client_id = ?",
        (1 if enabled else 0, db.utcnow(), int(client_id)),
    )
    db.log_event(
        "info",
        "admin",
        f"{'启用' if enabled else '停用'} NPS 客户端 #{client_id}",
        user_id=int(admin["id"]),
        ip=client_ip(request) if request else "",
    )
    return {"ok": True}


@router.delete("/nps/clients/{client_id}")
def admin_nps_delete_client(
    client_id: int,
    request: Request,
    admin: dict = Depends(get_admin_user),
):
    try:
        nps_delete_client(int(client_id))
    except NpsApiError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc
    db.execute("DELETE FROM nps_tunnels WHERE nps_client_id = ?", (int(client_id),))
    db.execute("DELETE FROM nps_hosts WHERE nps_client_id = ?", (int(client_id),))
    db.log_event(
        "warning",
        "admin",
        f"删除 NPS 客户端 #{client_id}（含关联记录）",
        user_id=int(admin["id"]),
        ip=client_ip(request),
    )
    return {"ok": True}


def _filter_nps_tunnels(tunnels: list[dict], q: str = "", mode: str = "") -> list[dict]:
    kw = q.strip().lower()
    flt = mode.strip().lower()
    out: list[dict] = []
    for t in tunnels:
        if kw:
            hay = (
                f"{t.get('id')} {t.get('client_id')} {t.get('client_remark')} "
                f"{t.get('remark')} {t.get('public_port')} {t.get('target')}"
            ).lower()
            if kw not in hay:
                continue
        if flt == "nexhub" and t.get("client_source") != "nexhub":
            continue
        if flt == "external" and t.get("client_source") != "external":
            continue
        if flt == "nexhub_conf" and t.get("source") != "nexhub_conf":
            continue
        if flt == "nps" and t.get("source") != "nps":
            continue
        if flt == "enabled" and not t.get("enabled"):
            continue
        if flt == "disabled" and t.get("enabled"):
            continue
        if flt == "online" and not t.get("client_online"):
            continue
        if flt == "offline" and t.get("client_online"):
            continue
        out.append(t)
    return out


@router.get("/nps/tunnels")
def admin_nps_tunnels(
    q: str = "",
    filter: str = "",
    admin: dict = Depends(get_admin_user),
):
    snap = build_admin_nps_snapshot()
    items = _filter_nps_tunnels(snap["tunnels"], q=q, mode=filter)
    return {"items": items, "total": len(snap["tunnels"]), "api_error": snap["api_error"]}


@router.post("/nps/tunnels")
def admin_nps_create_tunnel(
    payload: AdminNpsTunnelCreateIn,
    request: Request,
    admin: dict = Depends(get_admin_user),
):
    try:
        task = nps_create_tcp_tunnel(
            int(payload.client_id),
            payload.target,
            int(payload.public_port),
            payload.remark or f"Admin/{payload.public_port}",
        )
    except NpsApiError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc
    db.log_event(
        "info",
        "admin",
        f"新建 NPS TCP 隧道：{payload.target} -> :{payload.public_port}（客户端 #{payload.client_id}）",
        user_id=int(admin["id"]),
        ip=client_ip(request),
    )
    return {"ok": True, "tunnel": task}


@router.post("/nps/tunnels/{tunnel_id}/toggle")
def admin_nps_toggle_tunnel(
    tunnel_id: int,
    source: str = Query(default="nps"),
    enabled: bool = Query(...),
    request: Request = None,
    admin: dict = Depends(get_admin_user),
):
    if source == "nexhub_conf":
        db.execute(
            "UPDATE nps_tunnels SET enabled = ?, updated_at = ? WHERE id = ?",
            (1 if enabled else 0, db.utcnow(), int(tunnel_id)),
        )
    else:
        try:
            nps_set_tunnel_enabled(int(tunnel_id), bool(enabled))
        except NpsApiError as exc:
            raise HTTPException(status_code=502, detail=str(exc)) from exc
        db.execute(
            "UPDATE nps_tunnels SET enabled = ?, updated_at = ? WHERE nps_task_id = ?",
            (1 if enabled else 0, db.utcnow(), int(tunnel_id)),
        )
    db.log_event(
        "info",
        "admin",
        f"{'启用' if enabled else '停用'} NPS TCP 隧道 #{tunnel_id}（{source}）",
        user_id=int(admin["id"]),
        ip=client_ip(request) if request else "",
    )
    return {"ok": True}


@router.delete("/nps/tunnels/{tunnel_id}")
def admin_nps_delete_tunnel(
    tunnel_id: int,
    source: str = Query(default="nps"),
    request: Request = None,
    admin: dict = Depends(get_admin_user),
):
    if source == "nexhub_conf":
        db.execute("DELETE FROM nps_tunnels WHERE id = ?", (int(tunnel_id),))
    else:
        try:
            nps_delete_tunnel(int(tunnel_id))
        except NpsApiError as exc:
            raise HTTPException(status_code=502, detail=str(exc)) from exc
        db.execute("DELETE FROM nps_tunnels WHERE nps_task_id = ?", (int(tunnel_id),))
    db.log_event(
        "warning",
        "admin",
        f"删除 NPS TCP 隧道 #{tunnel_id}（{source}）",
        user_id=int(admin["id"]),
        ip=client_ip(request) if request else "",
    )
    return {"ok": True}
