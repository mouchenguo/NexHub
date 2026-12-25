"""NPS 隧道管理 API。

NPS 主机（客户端）拥有唯一 vkey，多条 TCP 隧道共享同一主机；创建隧道不会
重复创建客户端。客户端拿到主机的 vkey 后写入本机
``C:\\Program Files\\npc\\conf\\npc.conf``，再重启 NPC。
"""
from __future__ import annotations

import re
import socket

from fastapi import APIRouter, Depends, HTTPException, Query, Request

from .. import db
from ..common import client_ip, tunnel_payload
from ..config import settings
from ..deps import get_current_user
from ..nps_api import (
    NpsApiError,
    create_tcp_tunnel,
    delete_tunnel,
    list_tunnels as list_nps_tunnels,
    set_tunnel_enabled,
)
from ..nps_hosts import (
    ensure_host,
    ensure_machine_host,
    get_host,
    get_host_for_access,
    host_payload,
    repair_host,
)
from ..nps_service import check_status as check_nps_status, get_config as get_nps_config
from ..schemas import NpsTunnelCreateIn, NpsTunnelUpdateIn

router = APIRouter(prefix="/api/tunnels", tags=["tunnels"])

LOCAL_HOST_RE = re.compile(r"^[A-Za-z0-9_.:-]+$")
RESERVED_EXTERNAL_PORTS = {
    22, 53, 80, 443, 8000, 8001, 8024, 8025, 8026, 8027, 8080, 8081, 8090, 8443, 18000,
}


def _validate_local_host(value: str) -> str:
    host = value.strip()
    if not host or not LOCAL_HOST_RE.match(host) or ".." in host:
        raise HTTPException(status_code=400, detail="本地服务 IP/主机名格式不正确")
    return host


def _row(tunnel_id: int) -> dict | None:
    return db.query_one("SELECT * FROM nps_tunnels WHERE id = ?", (tunnel_id,))


def _require_owner(tunnel: dict, user: dict) -> None:
    if int(tunnel["owner_id"]) != int(user["id"]) and user.get("role") != "admin":
        raise HTTPException(status_code=403, detail="只能管理自己的隧道")


def _nps_connection() -> tuple[str, int]:
    config = get_nps_config()
    server_addr = str(config.get("server_addr") or "").strip()
    server_port = int(config.get("server_port") or 8024)
    if not server_addr:
        raise HTTPException(
            status_code=503,
            detail="服务端尚未配置 NPS 服务地址，请在管理后台 /admin/nps 配置",
        )
    return server_addr, server_port


def _resolve_host(
    payload: NpsTunnelCreateIn,
    user: dict,
    server_addr: str,
    server_port: int,
) -> dict:
    """隧道只能挂在 NPS 主机下；有 machine_id 时按物理机全局唯一复用，绝不按账号新建。"""
    owner_id = int(user["id"])
    if payload.host_id:
        host = get_host_for_access(int(payload.host_id), owner_id, payload.machine_id)
        if not host:
            raise HTTPException(status_code=404, detail="NPS 主机不存在")
        return repair_host(host)
    if payload.machine_id.strip():
        host, _created = ensure_machine_host(
            owner_id,
            str(user["username"]),
            machine_id=payload.machine_id,
            hostname=payload.hostname or payload.host_name or "Windows-PC",
            local_vkey=payload.local_vkey,
            server_addr=server_addr,
            server_port=int(server_port),
        )
        if not host.get("nps_client_id") or not host.get("vkey"):
            raise HTTPException(status_code=502, detail="NPS 主机没有可用的客户端/vkey")
        return host
    host_name = payload.host_name.strip() or f"Host-{user['username']}"
    host = ensure_host(
        owner_id,
        str(user["username"]),
        host_name,
        server_addr,
        int(server_port),
        exact_name=bool(payload.host_name.strip()),
    )
    if not host.get("nps_client_id") or not host.get("vkey"):
        raise HTTPException(status_code=502, detail="NPS 主机没有可用的客户端/vkey")
    return host


def _check_external_port(port: int, *, exclude_tunnel_id: int = 0) -> tuple[bool, str]:
    port = int(port)
    if port < 1024 or port > 65535:
        return False, "1-1023 为系统保留端口，请使用 1024-65535"
    if port in RESERVED_EXTERNAL_PORTS:
        return False, f"端口 {port} 为服务器核心服务保留端口"
    existing = db.query_one(
        "SELECT id, name FROM nps_tunnels WHERE public_port = ? AND id != ? LIMIT 1",
        (port, int(exclude_tunnel_id)),
    )
    if existing:
        return False, f"已被穿透隧道「{existing.get('name') or existing['id']}」占用"
    excluded_task_id = 0
    if exclude_tunnel_id:
        old_row = _row(int(exclude_tunnel_id))
        if old_row and old_row.get("nps_task_id"):
            excluded_task_id = int(old_row["nps_task_id"])
    try:
        for item in list_nps_tunnels("tcp"):
            if int(item.get("Port") or 0) == port and _nps_row_id(item) != excluded_task_id:
                return False, "已被 NPS 服务端现有隧道占用"
    except NpsApiError:
        pass
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=0.15):
            return False, "服务器该端口已有程序正在监听"
    except OSError:
        pass
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        sock.bind(("0.0.0.0", port))
    except OSError:
        return False, "服务器该端口已被系统进程占用"
    finally:
        sock.close()
    return True, "外部端口空闲可用"


def _suggest_free_port() -> int | None:
    for candidate in range(settings.nps_tunnel_port_start, settings.nps_tunnel_port_end + 1):
        ok, _ = _check_external_port(candidate)
        if ok:
            return candidate
    return None


def _create_tunnel_with_host(
    payload: NpsTunnelCreateIn,
    request: Request,
    user: dict,
    *,
    host: dict | None = None,
) -> dict:
    local_host = _validate_local_host(payload.local_host or "127.0.0.1")
    name = payload.name.strip() or (
        f"穿透-{payload.local_port}-{payload.public_port}"
        if payload.public_port
        else f"穿透-{payload.local_port}"
    )
    if payload.public_port is not None:
        ok, reason = _check_external_port(int(payload.public_port))
        if not ok:
            raise HTTPException(
                status_code=409,
                detail=f"外部端口 {payload.public_port} 不可用：{reason}",
            )
    server_addr, server_port = _nps_connection()
    host = host or _resolve_host(payload, user, server_addr, server_port)
    nps_client_id = int(host["nps_client_id"])
    vkey = str(host["vkey"])
    now = db.utcnow()
    try:
        tunnel_id = db.execute(
            "INSERT INTO nps_tunnels("
            "owner_id, host_id, name, local_host, local_port, nps_client_id, vkey, "
            "server_addr, server_port, enabled, created_at, updated_at"
            ") VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?, 1, ?, ?)",
            (
                int(user["id"]),
                int(host["id"]),
                name,
                local_host,
                int(payload.local_port),
                nps_client_id,
                vkey,
                server_addr,
                server_port,
                now,
                now,
            ),
        )
    except Exception as exc:
        # 主机是共享资源，数据库失败时不能删除主机/NPS 客户端。
        raise HTTPException(status_code=500, detail=f"保存隧道失败：{exc}") from exc

    # 方案 A（client_managed=True）：隧道由客户端写入 npc.conf 的 [tcp_*] 段上报，
    # 服务端仅记录并占住 public_port，避免与 npc.conf 重复向 NPS /index/add 注册冲突。
    public_port = int(payload.public_port) if payload.public_port is not None else None
    if payload.client_managed:
        if public_port is None:
            public_port = _suggest_free_port()
            if public_port is None:
                db.execute("DELETE FROM nps_tunnels WHERE id = ?", (tunnel_id,))
                raise HTTPException(status_code=409, detail="没有可用的 NPS 公网端口")
        db.execute(
            "UPDATE nps_tunnels SET public_port = ?, nps_task_id = NULL WHERE id = ?",
            (public_port, tunnel_id),
        )
    else:
        try:
            if public_port is not None:
                _create_tcp_task_on_port(
                    tunnel_id,
                    int(user["id"]),
                    nps_client_id,
                    local_host,
                    int(payload.local_port),
                    public_port,
                )
            else:
                _create_rdp_task(
                    tunnel_id,
                    int(user["id"]),
                    nps_client_id,
                    local_host,
                    int(payload.local_port),
                    server_addr,
                )
        except (NpsApiError, ValueError) as exc:
            db.execute("DELETE FROM nps_tunnels WHERE id = ?", (tunnel_id,))
            status = 409 if public_port is not None else 502
            raise HTTPException(status_code=status, detail=f"创建 TCP 隧道任务失败：{exc}") from exc

    row = _row(tunnel_id)
    db.log_event(
        "info",
        "nps",
        f"创建 NPS 隧道：{name}（主机 #{host['id']} / 客户端 #{nps_client_id}）",
        user_id=int(user["id"]),
        ip=client_ip(request),
    )
    return tunnel_payload(row) if row else {}


@router.get("")
def list_tunnels(
    machine_id: str = Query(default=""),
    user: dict = Depends(get_current_user),
):
    mid = (machine_id or "").strip()
    if mid:
        rows = db.query_all(
            "SELECT t.* FROM nps_tunnels t "
            "LEFT JOIN nps_hosts h ON h.id = t.host_id "
            "WHERE t.owner_id = ? OR (h.machine_id = ? AND h.machine_id <> '') "
            "ORDER BY t.created_at DESC, t.id DESC",
            (int(user["id"]), mid),
        )
    else:
        rows = db.query_all(
            "SELECT * FROM nps_tunnels WHERE owner_id = ? ORDER BY created_at DESC, id DESC",
            (int(user["id"]),),
        )
    return {"items": [tunnel_payload(row) for row in rows]}


@router.get("/node")
def get_node_status(user: dict = Depends(get_current_user)):
    cfg = get_nps_config()
    probe = check_nps_status(timeout=1.5)
    return {
        "node": {
            "name": "官方主节点 · 阿里云 ECS",
            "server_addr": str(cfg.get("server_addr") or ""),
            "server_port": int(cfg.get("server_port") or 8024),
            "domain": str(cfg.get("domain") or cfg.get("server_addr") or ""),
            "online": bool(probe.get("online")),
            "bridge_latency_ms": probe.get("latency_ms"),
            "message": str(probe.get("message") or ""),
            "port_range": [settings.nps_tunnel_port_start, settings.nps_tunnel_port_end],
        }
    }


@router.get("/check-port")
def check_external_port(
    port: int = Query(..., ge=1, le=65535),
    exclude_id: int = Query(0, ge=0),
    user: dict = Depends(get_current_user),
):
    available, reason = _check_external_port(port, exclude_tunnel_id=exclude_id)
    return {
        "port": int(port),
        "available": available,
        "occupied": not available,
        "reason": reason,
        "suggested_port": None if available else _suggest_free_port(),
    }


@router.post("")
def create_tunnel(
    payload: NpsTunnelCreateIn,
    request: Request,
    user: dict = Depends(get_current_user),
):
    return _create_tunnel_with_host(payload, request, user)


@router.post("/auto")
def auto_tunnel(
    payload: NpsTunnelCreateIn,
    request: Request,
    user: dict = Depends(get_current_user),
):
    """幂等地为当前设备准备 NPS 主机与 TCP 隧道，供客户端一键配置 NPC。"""
    _validate_local_host(payload.local_host)
    name = payload.name.strip()
    if not name:
        raise HTTPException(status_code=400, detail="设备名称不能为空")
    server_addr, server_port = _nps_connection()

    # 优先按物理机 machine_id 全局复用唯一主机（避免 admin / demo 切换账号互抢）
    host = None
    if payload.machine_id.strip():
        host, _host_created = ensure_machine_host(
            int(user["id"]),
            str(user["username"]),
            machine_id=payload.machine_id,
            hostname=payload.hostname or payload.host_name or "Windows-PC",
            local_vkey=payload.local_vkey,
            server_addr=server_addr,
            server_port=int(server_port),
        )
        existing = db.query_one(
            "SELECT * FROM nps_tunnels WHERE host_id = ? AND local_port = ? "
            "ORDER BY id ASC LIMIT 1",
            (int(host["id"]), int(payload.local_port)),
        )
    else:
        existing = db.query_one(
            "SELECT * FROM nps_tunnels WHERE owner_id = ? AND name = ? AND local_port = ? "
            "ORDER BY id ASC LIMIT 1",
            (int(user["id"]), name, int(payload.local_port)),
        )
        if existing and existing.get("host_id"):
            host = get_host(int(existing["host_id"]), int(user["id"]))
        if host is None:
            host_name = payload.host_name.strip() or f"Host-{user['username']}"
            host = ensure_host(
                int(user["id"]),
                str(user["username"]),
                host_name,
                server_addr,
                int(server_port),
                exact_name=True,
            )

    if existing and int(existing.get("host_id") or 0) == int(host["id"]):
        row = _repair_auto_tunnel(
            existing,
            user,
            payload.rdp_task and not payload.client_managed,
            server_addr,
            server_port,
            host,
        )
        if payload.client_managed and row and not row.get("public_port"):
            free_port = _suggest_free_port()
            if free_port is not None:
                db.execute(
                    "UPDATE nps_tunnels SET public_port = ?, nps_task_id = NULL WHERE id = ?",
                    (int(free_port), int(row["id"])),
                )
                row = _row(int(row["id"]))
        created = False
    elif existing:
        # 旧客户端创建的隧道属于旧主机；直接迁移到当前物理机唯一主机。
        old_task = int(existing.get("nps_task_id") or 0)
        if payload.client_managed and old_task:
            try:
                delete_tunnel(old_task)
            except NpsApiError:
                pass
        db.execute(
            "UPDATE nps_tunnels SET host_id = ?, nps_client_id = ?, vkey = ?, "
            "nps_task_id = NULL WHERE id = ?",
            (int(host["id"]), host["nps_client_id"], host["vkey"], int(existing["id"])),
        )
        row = _repair_auto_tunnel(
            _row(int(existing["id"])),
            user,
            payload.rdp_task and not payload.client_managed,
            server_addr,
            server_port,
            host,
        )
        if payload.client_managed and row and not row.get("public_port"):
            free_port = _suggest_free_port()
            if free_port is not None:
                db.execute(
                    "UPDATE nps_tunnels SET public_port = ? WHERE id = ?",
                    (int(free_port), int(row["id"])),
                )
                row = _row(int(row["id"]))
        created = False
    else:
        tunnel = _create_tunnel_with_host(payload, request, user, host=host)
        row = _row(int(tunnel["id"]))
        created = True

    if not row:
        raise HTTPException(status_code=500, detail="NPS 隧道记录不存在")
    db.log_event(
        "info",
        "nps",
        f"{'创建' if created else '复用'}自动配置隧道：{row['name']}"
        f"（主机 #{host['id']} / 公网端口 {row.get('public_port') or '--'}）",
        user_id=int(user["id"]),
        ip=client_ip(request),
    )
    return {"created": created, "tunnel": tunnel_payload(row), "host": host_payload(host)}


def _nps_row_id(row: dict) -> int:
    return int(row.get("Id") or row.get("id") or 0)


def _repair_auto_tunnel(
    tunnel: dict,
    user: dict,
    rdp_task: bool,
    server_addr: str,
    server_port: int,
    host: dict,
) -> dict | None:
    """确认共享主机和该隧道对应的 TCP 任务仍存在。"""
    tunnel_id = int(tunnel["id"])
    host = repair_host(host)
    nps_client_id = int(host["nps_client_id"])
    if nps_client_id <= 0:
        raise HTTPException(status_code=502, detail="NPS 主机客户端 id 无效")

    now = db.utcnow()
    db.execute(
        "UPDATE nps_tunnels SET host_id = ?, nps_client_id = ?, vkey = ?, "
        "server_addr = ?, server_port = ?, enabled = 1, updated_at = ? WHERE id = ?",
        (
            int(host["id"]),
            nps_client_id,
            host["vkey"],
            server_addr,
            int(server_port),
            now,
            tunnel_id,
        ),
    )
    tunnel = _row(tunnel_id)

    if rdp_task:
        task_id = int(tunnel.get("nps_task_id") or 0)
        try:
            tasks = list_nps_tunnels("tcp")
        except NpsApiError as exc:
            raise HTTPException(status_code=502, detail=f"查询 NPS 隧道失败：{exc}") from exc
        if not task_id or not any(_nps_row_id(row) == task_id for row in tasks):
            local_host = str(tunnel.get("local_host") or "127.0.0.1")
            try:
                _create_rdp_task(
                    tunnel_id,
                    int(user["id"]),
                    nps_client_id,
                    local_host,
                    int(tunnel["local_port"]),
                    server_addr,
                )
            except (NpsApiError, ValueError) as exc:
                raise HTTPException(
                    status_code=502, detail=f"创建 NPS TCP 隧道失败：{exc}"
                ) from exc
            tunnel = _row(tunnel_id)
    return tunnel


def _create_tcp_task_on_port(
    tunnel_id: int,
    owner_id: int,
    nps_client_id: int,
    local_host: str,
    local_port: int,
    public_port: int,
) -> int:
    task = create_tcp_tunnel(
        nps_client_id,
        f"{local_host}:{local_port}",
        int(public_port),
        f"NexHub/{owner_id}/{local_port}->{public_port}"[:160],
    )
    task_id = int(task["id"])
    db.execute(
        "UPDATE nps_tunnels SET nps_task_id = ?, public_port = ? WHERE id = ?",
        (task_id, int(public_port), tunnel_id),
    )
    return task_id


def _create_rdp_task(
    tunnel_id: int,
    owner_id: int,
    nps_client_id: int,
    local_host: str,
    local_port: int,
    server_addr: str,
) -> None:
    used = {
        int(row.get("Port") or 0)
        for row in list_nps_tunnels("tcp")
        if row.get("Port")
    }
    last_error = ""
    for port in range(settings.nps_tunnel_port_start, settings.nps_tunnel_port_end + 1):
        if port in used:
            continue
        try:
            task = create_tcp_tunnel(
                nps_client_id,
                f"{local_host}:{local_port}",
                port,
                f"NexHub RDP/{owner_id}"[:160],
            )
            db.execute(
                "UPDATE nps_tunnels SET nps_task_id = ?, public_port = ? WHERE id = ?",
                (int(task["id"]), int(port), tunnel_id),
            )
            return
        except NpsApiError as exc:
            last_error = str(exc)
    raise ValueError(last_error or "没有可用的 NPS 公网端口")


@router.patch("/{tunnel_id}")
def edit_tunnel(
    tunnel_id: int,
    payload: NpsTunnelUpdateIn,
    request: Request,
    user: dict = Depends(get_current_user),
):
    tunnel = _row(tunnel_id)
    if not tunnel:
        raise HTTPException(status_code=404, detail="隧道不存在")
    _require_owner(tunnel, user)
    local_host = _validate_local_host(payload.local_host or "127.0.0.1")
    name = payload.name.strip()
    if not name:
        raise HTTPException(status_code=400, detail="隧道名称不能为空")

    old_public = int(tunnel.get("public_port") or 0)
    new_public = int(payload.public_port) if payload.public_port is not None else old_public
    if payload.public_port is not None and new_public != old_public:
        ok, reason = _check_external_port(new_public, exclude_tunnel_id=tunnel_id)
        if not ok:
            raise HTTPException(
                status_code=409,
                detail=f"外部端口 {new_public} 不可用：{reason}",
            )

    old_task_id = int(tunnel.get("nps_task_id") or 0)
    if (
        old_task_id
        and new_public
        and tunnel.get("nps_client_id")
        and (
            new_public != old_public
            or int(tunnel.get("local_port") or 0) != int(payload.local_port)
            or str(tunnel.get("local_host") or "") != local_host
        )
    ):
        try:
            delete_tunnel(old_task_id)
        except NpsApiError:
            pass
        try:
            _create_tcp_task_on_port(
                tunnel_id,
                int(user["id"]),
                int(tunnel["nps_client_id"]),
                local_host,
                int(payload.local_port),
                new_public,
            )
        except NpsApiError as exc:
            raise HTTPException(status_code=502, detail=f"重建 NPS TCP 任务失败：{exc}") from exc

    now = db.utcnow()
    db.execute(
        "UPDATE nps_tunnels SET name = ?, local_host = ?, local_port = ?, "
        "public_port = ?, updated_at = ? WHERE id = ?",
        (name, local_host, int(payload.local_port), new_public or None, now, tunnel_id),
    )
    row = _row(tunnel_id)
    db.log_event(
        "info",
        "nps",
        f"编辑 NPS 隧道：{name}",
        user_id=int(user["id"]),
        ip=client_ip(request),
    )
    return tunnel_payload(row) if row else {}


@router.post("/{tunnel_id}/start")
def start_tunnel(
    tunnel_id: int,
    request: Request,
    user: dict = Depends(get_current_user),
):
    return _set_state(tunnel_id, True, request, user)


@router.post("/{tunnel_id}/stop")
def stop_tunnel(
    tunnel_id: int,
    request: Request,
    user: dict = Depends(get_current_user),
):
    return _set_state(tunnel_id, False, request, user)


def _set_state(tunnel_id: int, enabled: bool, request: Request, user: dict) -> dict:
    tunnel = _row(tunnel_id)
    if not tunnel:
        raise HTTPException(status_code=404, detail="隧道不存在")
    _require_owner(tunnel, user)
    if tunnel.get("nps_task_id"):
        try:
            set_tunnel_enabled(int(tunnel["nps_task_id"]), enabled)
        except NpsApiError as exc:
            raise HTTPException(status_code=502, detail=str(exc)) from exc
    db.execute(
        "UPDATE nps_tunnels SET enabled = ?, updated_at = ? WHERE id = ?",
        (1 if enabled else 0, db.utcnow(), tunnel_id),
    )
    row = _row(tunnel_id)
    db.log_event(
        "info",
        "nps",
        f"{'启用' if enabled else '停用'} NPS 隧道：{tunnel['name']}",
        user_id=int(user["id"]),
        ip=client_ip(request),
    )
    return tunnel_payload(row) if row else {}


@router.delete("/{tunnel_id}")
def remove_tunnel(
    tunnel_id: int,
    request: Request,
    user: dict = Depends(get_current_user),
):
    tunnel = _row(tunnel_id)
    if not tunnel:
        raise HTTPException(status_code=404, detail="隧道不存在")
    _require_owner(tunnel, user)
    if tunnel.get("nps_task_id"):
        try:
            delete_tunnel(int(tunnel["nps_task_id"]))
        except NpsApiError as exc:
            raise HTTPException(
                status_code=502,
                detail=f"删除 NPS TCP 任务失败，未删除本地记录：{exc}",
            ) from exc
    # 主机（NPS 客户端）是共享资源，删除隧道时只删除 TCP 任务。
    # 主机由用户在“主机”管理中单独删除，避免误删其他隧道共用的 vkey。
    db.execute("DELETE FROM nps_tunnels WHERE id = ?", (tunnel_id,))
    db.log_event(
        "info",
        "nps",
        f"删除 NPS 隧道：{tunnel['name']}",
        user_id=int(user["id"]),
        ip=client_ip(request),
    )
    return {"ok": True}

