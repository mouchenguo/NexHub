"""NPS 主机（client）与隧道的关系服务。

NPS 的客户端就是承载 NPC 连接的“主机”，一个主机只有一个 vkey；同一主机下
可以有多条 TCP 隧道。旧版本把每条隧道都建成独立客户端，导致本机 npc.conf
只能保留最后一个 vkey，其他隧道全部失联。本模块统一负责主机的创建、复用与修复。
"""
from __future__ import annotations

from . import db
from .nps_api import NpsApiError, create_client, delete_client, find_client, set_client_enabled
from .security import generate_token


def host_payload(row: dict) -> dict:
    return {
        "id": int(row["id"]),
        "name": row.get("name") or "",
        "nps_client_id": row.get("nps_client_id"),
        "vkey": row.get("vkey") or "",
        "server_addr": row.get("server_addr") or "",
        "server_port": int(row.get("server_port") or 8024),
        "enabled": bool(row.get("enabled", 1)),
        "machine_id": row.get("machine_id") or "",
        "hostname": row.get("hostname") or "",
        "last_user_id": row.get("last_user_id"),
        "owner_username": row.get("owner_username") or "",
        "created_at": row.get("created_at"),
        "updated_at": row.get("updated_at"),
    }


def list_hosts(owner_id: int, machine_id: str = "") -> list[dict]:
    mid = (machine_id or "").strip()
    if mid:
        return db.query_all(
            "SELECT h.*, u.username AS owner_username FROM nps_hosts h "
            "LEFT JOIN users u ON u.id = h.owner_id "
            "WHERE h.owner_id = ? OR h.machine_id = ? "
            "ORDER BY CASE WHEN h.machine_id = ? THEN 0 ELSE 1 END, h.created_at ASC, h.id ASC",
            (int(owner_id), mid, mid),
        )
    return db.query_all(
        "SELECT h.*, u.username AS owner_username FROM nps_hosts h "
        "LEFT JOIN users u ON u.id = h.owner_id "
        "WHERE h.owner_id = ? ORDER BY h.created_at ASC, h.id ASC",
        (int(owner_id),),
    )


def get_host(host_id: int, owner_id: int) -> dict | None:
    return db.query_one(
        "SELECT h.*, u.username AS owner_username FROM nps_hosts h "
        "LEFT JOIN users u ON u.id = h.owner_id WHERE h.id = ? AND h.owner_id = ?",
        (int(host_id), int(owner_id)),
    )


def get_host_for_access(host_id: int, owner_id: int, machine_id: str = "") -> dict | None:
    """允许主机所有者或当前物理机（匹配 machine_id）访问同一主机。"""
    mid = (machine_id or "").strip()
    if mid:
        row = db.query_one(
            "SELECT h.*, u.username AS owner_username FROM nps_hosts h "
            "LEFT JOIN users u ON u.id = h.owner_id "
            "WHERE h.id = ? AND (h.owner_id = ? OR h.machine_id = ?)",
            (int(host_id), int(owner_id), mid),
        )
        if row:
            return row
    return get_host(host_id, owner_id)


def find_host_by_machine(machine_id: str) -> dict | None:
    mid = (machine_id or "").strip()
    if not mid:
        return None
    return db.query_one(
        "SELECT h.*, u.username AS owner_username FROM nps_hosts h "
        "LEFT JOIN users u ON u.id = h.owner_id "
        "WHERE h.machine_id = ? LIMIT 1",
        (mid,),
    )


def find_host_by_vkey(vkey: str) -> dict | None:
    vk = (vkey or "").strip()
    if not vk:
        return None
    return db.query_one(
        "SELECT h.*, u.username AS owner_username FROM nps_hosts h "
        "LEFT JOIN users u ON u.id = h.owner_id "
        "WHERE h.vkey = ? LIMIT 1",
        (vk,),
    )


def find_host(owner_id: int, name: str) -> dict | None:
    return db.query_one(
        "SELECT h.*, u.username AS owner_username FROM nps_hosts h "
        "LEFT JOIN users u ON u.id = h.owner_id "
        "WHERE h.owner_id = ? AND h.name = ? ORDER BY h.id ASC LIMIT 1",
        (int(owner_id), name),
    )


def _host_remark(hostname: str) -> str:
    label = (hostname or "PC").strip()
    return f"NexHub/Host/{label}"[:160]


def _remark(username: str, name: str) -> str:
    if name.startswith("Host-"):
        return _host_remark(name[5:])
    return f"NexHub/Host/{name}"[:160]


def _new_client(username: str, name: str) -> tuple[int, str]:
    last_error = "创建 NPS 客户端失败"
    for _ in range(3):
        vkey = generate_token(24)
        try:
            client = create_client(_remark(username, name), vkey)
            return int(client["id"]), vkey
        except NpsApiError as exc:
            last_error = str(exc)
            if "vkey" not in last_error.lower() and "密钥" not in last_error:
                break
    raise NpsApiError(last_error)


def create_host(
    owner_id: int,
    username: str,
    name: str,
    server_addr: str,
    server_port: int,
    *,
    machine_id: str = "",
    hostname: str = "",
) -> dict:
    clean_mid = (machine_id or "").strip() or None
    clean_host = (hostname or name).strip()[:128]
    client_id, vkey = _new_client(username, clean_host)
    now = db.utcnow()
    try:
        host_id = db.execute(
            "INSERT INTO nps_hosts(owner_id, name, nps_client_id, vkey, server_addr, "
            "server_port, enabled, machine_id, hostname, last_user_id, created_at, updated_at) "
            "VALUES(?, ?, ?, ?, ?, ?, 1, ?, ?, ?, ?, ?)",
            (
                int(owner_id),
                name,
                client_id,
                vkey,
                server_addr,
                int(server_port),
                clean_mid,
                clean_host,
                int(owner_id),
                now,
                now,
            ),
        )
    except Exception:
        try:
            delete_client(client_id)
        except NpsApiError:
            pass
        raise
    return get_host(host_id, owner_id) or {}


def ensure_machine_host(
    owner_id: int,
    username: str,
    *,
    machine_id: str,
    hostname: str,
    local_vkey: str = "",
    server_addr: str,
    server_port: int,
) -> tuple[dict, bool]:
    """按物理机唯一指纹查找/认领/创建 NPS 主机，返回 (host, created)。"""
    mid = (machine_id or "").strip()
    clean_host = (hostname or f"PC-{mid[:6]}").strip()[:128]
    host_name = f"Host-{clean_host}"[:80]

    # 1) 优先按 machine_id 全局复用（不同账号登录同一台电脑共享同一个主机）
    existing = find_host_by_machine(mid)
    if existing:
        db.execute(
            "UPDATE nps_hosts SET last_user_id = ?, hostname = COALESCE(NULLIF(?, ''), hostname), "
            "updated_at = ? WHERE id = ?",
            (int(owner_id), clean_host, db.utcnow(), int(existing["id"])),
        )
        return repair_host(find_host_by_machine(mid) or existing), False

    # 2) 若客户端上报了本机已有 vkey，尝试认领未被其他 machine_id 绑定的主机或原生客户端
    vk = (local_vkey or "").strip()
    if vk:
        by_vk = find_host_by_vkey(vk)
        if by_vk and not (by_vk.get("machine_id") or "").strip():
            db.execute(
                "UPDATE nps_hosts SET machine_id = ?, hostname = ?, last_user_id = ?, updated_at = ? "
                "WHERE id = ?",
                (mid, clean_host, int(owner_id), db.utcnow(), int(by_vk["id"])),
            )
            return repair_host(find_host_by_machine(mid) or by_vk), False
        if by_vk is None:
            try:
                remote = find_client(vk)
            except NpsApiError:
                remote = None
            if remote is not None:
                remote_id = int(remote.get("Id") or remote.get("id") or 0)
                if remote_id > 0:
                    now = db.utcnow()
                    db.execute(
                        "INSERT INTO nps_hosts(owner_id, name, nps_client_id, vkey, server_addr, "
                        "server_port, enabled, machine_id, hostname, last_user_id, created_at, updated_at) "
                        "VALUES(?, ?, ?, ?, ?, ?, 1, ?, ?, ?, ?, ?)",
                        (
                            int(owner_id),
                            host_name,
                            remote_id,
                            vk,
                            server_addr,
                            int(server_port),
                            mid,
                            clean_host,
                            int(owner_id),
                            now,
                            now,
                        ),
                    )
                    claimed = find_host_by_machine(mid)
                    if claimed:
                        return claimed, False

    # 3) 全新物理机：创建 1 个新的 NPS 客户端
    created = create_host(
        owner_id,
        username,
        host_name,
        server_addr,
        server_port,
        machine_id=mid,
        hostname=clean_host,
    )
    return created, True


def repair_host(host: dict) -> dict:
    """确认 host 对应的 NPS 客户端仍存在；不存在时重建并同步所有隧道。"""
    host_id = int(host["id"])
    vkey = str(host.get("vkey") or "")
    client = find_client(vkey) if vkey else None
    if client is None:
        client_id, vkey = _new_client(
            str(host.get("owner_username") or "nexhub"),
            str(host.get("name") or "NPS 主机"),
        )
        db.execute(
            "UPDATE nps_hosts SET nps_client_id = ?, vkey = ?, updated_at = ? WHERE id = ?",
            (client_id, vkey, db.utcnow(), host_id),
        )
        db.execute(
            "UPDATE nps_tunnels SET nps_client_id = ?, vkey = ? WHERE host_id = ?",
            (client_id, vkey, host_id),
        )
        host = get_host(host_id, int(host["owner_id"])) or host
    elif not client.get("status", True):
        try:
            set_client_enabled(int(host["nps_client_id"]), True)
        except NpsApiError:
            pass
    return host


def ensure_host(
    owner_id: int,
    username: str,
    name: str,
    server_addr: str,
    server_port: int,
    *,
    exact_name: bool = True,
) -> dict:
    host = find_host(owner_id, name) if exact_name else None
    if host is None and not exact_name:
        existing = list_hosts(owner_id)
        host = existing[0] if existing else None
    if host is None:
        host = create_host(owner_id, username, name, server_addr, server_port)
    return repair_host(host)


def delete_host(host: dict) -> None:
    owner_id = int(host["owner_id"])
    host_id = int(host["id"])
    row = db.query_one(
        "SELECT COUNT(*) AS count FROM nps_tunnels WHERE host_id = ?", (host_id,)
    )
    if row and int(row["count"] or 0) > 0:
        raise ValueError("主机下还有隧道，请先删除或迁移隧道")
    if host.get("nps_client_id"):
        delete_client(int(host["nps_client_id"]))
    db.execute("DELETE FROM nps_hosts WHERE id = ? AND owner_id = ?", (host_id, owner_id))
