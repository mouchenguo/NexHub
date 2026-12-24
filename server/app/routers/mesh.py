"""NexHub × EasyTier 组网控制面。

只负责成员/虚拟 IP/邀请/密钥分发，不在服务端运行用户流量。
"""
from __future__ import annotations

import base64
import hashlib
import ipaddress
import secrets
import sqlite3
from datetime import datetime, timedelta, timezone

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from cryptography.fernet import Fernet, InvalidToken

from .. import db
from ..common import client_ip
from ..config import settings
from ..deps import get_current_user
from ..schemas import (
    MeshDeviceIn,
    MeshInviteAcceptIn,
    MeshInviteCreateIn,
    MeshMemberUpdateIn,
    MeshNetworkCreateIn,
)

router = APIRouter(prefix="/api/mesh", tags=["mesh"])

MESH_SUPERNET = ipaddress.ip_network("10.126.0.0/16")
ONLINE_SECONDS = 120


def _require_enabled() -> None:
    if not settings.mesh_enabled:
        raise HTTPException(status_code=503, detail="EasyTier 组网功能未启用")


def _fernet() -> Fernet:
    material = settings.mesh_secret_key.strip()
    if not material:
        material = db.get_setting("mesh_master_key", "")
        if not material:
            material = secrets.token_urlsafe(48)
            db.set_setting("mesh_master_key", material)
    key = base64.urlsafe_b64encode(hashlib.sha256(material.encode("utf-8")).digest())
    return Fernet(key)


def _encrypt_secret(value: str) -> str:
    return _fernet().encrypt(value.encode("utf-8")).decode("ascii")


def _decrypt_secret(value: str) -> str:
    try:
        return _fernet().decrypt(value.encode("ascii")).decode("utf-8")
    except (InvalidToken, ValueError) as exc:
        raise HTTPException(status_code=500, detail="组网密钥无法解密，请检查 NEXHUB_MESH_SECRET_KEY") from exc


def _relay_peers() -> list[str]:
    peers: list[str] = []
    for item in settings.mesh_relay_peers.replace("\n", ",").split(","):
        value = item.strip()
        if not value:
            continue
        if not value.startswith(("tcp://", "udp://", "wg://", "wss://", "ws://")):
            continue
        if value not in peers:
            peers.append(value)
    return peers


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _member_payload(row: dict) -> dict:
    last = row.get("last_seen_at") or ""
    online = False
    if last:
        try:
            online = _now() - datetime.fromisoformat(last) < timedelta(seconds=ONLINE_SECONDS)
        except ValueError:
            pass
    return {
        "id": row["id"],
        "network_id": row["network_id"],
        "user_id": row["user_id"],
        "username": row.get("username", ""),
        "display_name": row.get("display_name", ""),
        "device_id": row["device_id"],
        "device_name": row["device_name"],
        "virtual_ip": row["virtual_ip"],
        "role": row["role"],
        "enabled": bool(row.get("enabled", 1)),
        "created_at": row["created_at"],
        "last_seen_at": row.get("last_seen_at"),
        "online": online,
    }


def _members(network_id: int) -> list[dict]:
    rows = db.query_all(
        "SELECT m.*, u.username, u.display_name FROM mesh_members m "
        "JOIN users u ON u.id = m.user_id WHERE m.network_id = ? "
        "ORDER BY m.role = 'owner' DESC, m.id",
        (network_id,),
    )
    return [_member_payload(row) for row in rows]


def _network_payload(row: dict, user_id: int) -> dict:
    members = _members(int(row["id"]))
    own = [item for item in members if int(item["user_id"]) == int(user_id)]
    owner = db.query_one("SELECT username, display_name FROM users WHERE id = ?", (row["owner_id"],)) or {}
    return {
        "id": row["id"],
        "name": row["name"],
        "network_name": row["network_name"],
        "cidr": row["cidr"],
        "secret_version": row["secret_version"],
        "owner_id": row["owner_id"],
        "owner_name": owner.get("display_name") or owner.get("username") or "",
        "role": "owner" if int(row["owner_id"]) == int(user_id) else (own[0]["role"] if own else "member"),
        "member_count": len(members),
        "members": members,
        "my_members": own,
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
    }


def _network_or_404(network_id: int) -> dict:
    row = db.query_one("SELECT * FROM mesh_networks WHERE id = ?", (network_id,))
    if not row:
        raise HTTPException(status_code=404, detail="组网不存在")
    return row


def _require_member(network: dict, user_id: int) -> dict:
    member = db.query_one(
        "SELECT * FROM mesh_members WHERE network_id = ? AND user_id = ? ORDER BY id LIMIT 1",
        (network["id"], user_id),
    )
    if not member:
        raise HTTPException(status_code=404, detail="你不是该网络成员")
    return member


def _require_owner(network: dict, user_id: int) -> None:
    if int(network["owner_id"]) != int(user_id):
        raise HTTPException(status_code=403, detail="仅网络所有者可以执行该操作")


def _allocate_ip(conn: sqlite3.Connection, network_id: int, cidr: str) -> str:
    net = ipaddress.ip_network(cidr)
    used = {
        row["virtual_ip"]
        for row in conn.execute(
            "SELECT virtual_ip FROM mesh_members WHERE network_id = ?", (network_id,)
        ).fetchall()
    }
    start = int(net.network_address) + 2
    end = int(net.broadcast_address) - 1
    for value in range(start, end + 1):
        candidate = str(ipaddress.ip_address(value))
        if candidate not in used:
            return candidate
    raise HTTPException(status_code=409, detail="该网络虚拟 IP 已分配完")


def _normalize_code(code: str) -> str:
    return "".join(ch for ch in code.strip().upper() if ch.isalnum())


def _code_hash(code: str) -> str:
    return hashlib.sha256(_normalize_code(code).encode("utf-8")).hexdigest()


def _clean_device(device_id: str, device_name: str) -> tuple[str, str]:
    did = device_id.strip()
    name = device_name.strip()
    if len(did) < 8 or len(did) > 64:
        raise HTTPException(status_code=400, detail="设备标识无效")
    if not name:
        raise HTTPException(status_code=400, detail="设备名称不能为空")
    return did, name


@router.get("/networks")
def list_networks(user: dict = Depends(get_current_user)):
    _require_enabled()
    rows = db.query_all(
        "SELECT DISTINCT n.* FROM mesh_networks n "
        "LEFT JOIN mesh_members m ON m.network_id = n.id "
        "WHERE n.owner_id = ? OR m.user_id = ? ORDER BY n.id DESC",
        (user["id"], user["id"]),
    )
    return {
        "enabled": True,
        "relay_peers": _relay_peers(),
        "items": [_network_payload(row, int(user["id"])) for row in rows],
    }


@router.post("/networks")
def create_network(payload: MeshNetworkCreateIn, request: Request, user: dict = Depends(get_current_user)):
    _require_enabled()
    name = payload.name.strip()
    if not name:
        raise HTTPException(status_code=400, detail="网络名称不能为空")
    device_id, device_name = _clean_device(payload.device_id, payload.device_name)
    now = db.utcnow()
    try:
        with db.connection() as conn:
            used = {int(r["subnet_index"]) for r in conn.execute("SELECT subnet_index FROM mesh_networks").fetchall()}
            subnet_index = next((i for i in range(1, 255) if i not in used), None)
            if subnet_index is None:
                raise HTTPException(status_code=409, detail="组网数量已达上限")
            cidr = f"10.126.{subnet_index}.0/24"
            for _ in range(12):
                network_name = "nh-" + secrets.token_hex(5)
                exists = conn.execute("SELECT 1 FROM mesh_networks WHERE network_name = ?", (network_name,)).fetchone()
                if not exists:
                    break
            else:
                raise HTTPException(status_code=500, detail="无法生成唯一网络标识")
            secret = secrets.token_urlsafe(32)
            cursor = conn.execute(
                "INSERT INTO mesh_networks(owner_id, name, network_name, secret_enc, secret_version, cidr, subnet_index, created_at, updated_at) "
                "VALUES(?, ?, ?, ?, 1, ?, ?, ?, ?)",
                (user["id"], name, network_name, _encrypt_secret(secret), cidr, subnet_index, now, now),
            )
            network_id = int(cursor.lastrowid)
            virtual_ip = _allocate_ip(conn, network_id, cidr)
            conn.execute(
                "INSERT INTO mesh_members(network_id, user_id, device_id, device_name, virtual_ip, role, enabled, created_at) "
                "VALUES(?, ?, ?, ?, ?, 'owner', 1, ?)",
                (network_id, user["id"], device_id, device_name, virtual_ip, now),
            )
    except sqlite3.IntegrityError as exc:
        raise HTTPException(status_code=409, detail="网络创建冲突，请重试") from exc
    network = _network_or_404(network_id)
    db.log_event("info", "mesh", f"创建组网：{name}", user_id=user["id"], ip=client_ip(request))
    return {"network": _network_payload(network, int(user["id"]))}


@router.get("/networks/{network_id}/bootstrap")
def get_bootstrap(network_id: int, device_id: str, request: Request, response: Response, user: dict = Depends(get_current_user)):
    _require_enabled()
    if request.url.scheme != "https" and not settings.mesh_allow_insecure_bootstrap:
        raise HTTPException(status_code=400, detail="组网密钥只能通过 HTTPS 获取，请使用 HTTPS 域名访问")
    network = _network_or_404(network_id)
    member = db.query_one(
        "SELECT * FROM mesh_members WHERE network_id = ? AND user_id = ? AND device_id = ?",
        (network_id, user["id"], device_id.strip()),
    )
    if not member:
        raise HTTPException(status_code=403, detail="当前设备不是该网络成员")
    if not member.get("enabled"):
        raise HTTPException(status_code=403, detail="当前设备已被停用")
    now = db.utcnow()
    db.execute("UPDATE mesh_members SET last_seen_at = ? WHERE id = ?", (now, member["id"]))
    member["last_seen_at"] = now
    response.headers["Cache-Control"] = "no-store"
    response.headers["Pragma"] = "no-cache"
    return {
        "network": _network_payload(network, int(user["id"])),
        "member": _member_payload(member),
        "bootstrap": {
            "network_name": network["network_name"],
            "network_secret": _decrypt_secret(network["secret_enc"]),
            "virtual_ip": member["virtual_ip"],
            "cidr": network["cidr"],
            "peers": _relay_peers(),
            "listen_port": settings.mesh_client_listen_port,
            "rpc_port": settings.mesh_rpc_port,
            "secret_version": network["secret_version"],
            "instance_name": f"nh-{network['id']}",
            "hostname": "nexhub-" + "".join(ch for ch in member["device_id"].lower() if ch.isalnum())[:8],
        },
    }


@router.post("/networks/{network_id}/invites")
def create_invite(network_id: int, payload: MeshInviteCreateIn, request: Request, user: dict = Depends(get_current_user)):
    _require_enabled()
    network = _network_or_404(network_id)
    _require_owner(network, int(user["id"]))
    now = _now()
    expires = now + timedelta(hours=payload.expires_hours)
    raw = secrets.token_hex(6).upper()
    code = "NH-" + "-".join(raw[i:i + 4] for i in range(0, 12, 4))
    invite_id = db.execute(
        "INSERT INTO mesh_invites(network_id, code_hash, created_by, expires_at, max_uses, used_count, revoked, created_at) "
        "VALUES(?, ?, ?, ?, ?, 0, 0, ?)",
        (network_id, _code_hash(code), user["id"], expires.isoformat(timespec="seconds"), payload.max_uses, now.isoformat(timespec="seconds")),
    )
    db.log_event("info", "mesh", f"创建组网邀请：网络 {network_id}", user_id=user["id"], ip=client_ip(request))
    return {
        "invite": {
            "id": invite_id,
            "network_id": network_id,
            "expires_at": expires.isoformat(timespec="seconds"),
            "max_uses": payload.max_uses,
            "used_count": 0,
            "revoked": False,
            "created_at": now.isoformat(timespec="seconds"),
        },
        "code": code,
    }


@router.get("/networks/{network_id}/invites")
def list_invites(network_id: int, user: dict = Depends(get_current_user)):
    _require_enabled()
    network = _network_or_404(network_id)
    _require_owner(network, int(user["id"]))
    rows = db.query_all("SELECT * FROM mesh_invites WHERE network_id = ? ORDER BY id DESC", (network_id,))
    now = _now()
    items = []
    for row in rows:
        try:
            expired = datetime.fromisoformat(row["expires_at"]) <= now
        except ValueError:
            expired = True
        items.append({
            "id": row["id"], "network_id": row["network_id"], "expires_at": row["expires_at"],
            "max_uses": row["max_uses"], "used_count": row["used_count"],
            "revoked": bool(row["revoked"]), "created_at": row["created_at"],
            "active": not row["revoked"] and row["used_count"] < row["max_uses"] and not expired,
        })
    return {"items": items}


@router.delete("/invites/{invite_id}")
def revoke_invite(invite_id: int, request: Request, user: dict = Depends(get_current_user)):
    _require_enabled()
    invite = db.query_one("SELECT * FROM mesh_invites WHERE id = ?", (invite_id,))
    if not invite:
        raise HTTPException(status_code=404, detail="邀请不存在")
    network = _network_or_404(int(invite["network_id"]))
    _require_owner(network, int(user["id"]))
    db.execute("UPDATE mesh_invites SET revoked = 1 WHERE id = ?", (invite_id,))
    db.log_event("info", "mesh", f"撤销组网邀请：{invite_id}", user_id=user["id"], ip=client_ip(request))
    return {"ok": True}


@router.post("/invites/accept")
def accept_invite(payload: MeshInviteAcceptIn, request: Request, user: dict = Depends(get_current_user)):
    _require_enabled()
    device_id, device_name = _clean_device(payload.device_id, payload.device_name)
    code_hash = _code_hash(payload.code)
    now = _now()
    now_text = now.isoformat(timespec="seconds")
    try:
        with db.connection() as conn:
            invite = conn.execute("SELECT * FROM mesh_invites WHERE code_hash = ?", (code_hash,)).fetchone()
            if not invite:
                raise HTTPException(status_code=404, detail="邀请码不存在")
            network = conn.execute("SELECT * FROM mesh_networks WHERE id = ?", (invite["network_id"],)).fetchone()
            if not network:
                raise HTTPException(status_code=404, detail="组网不存在")
            existing = conn.execute(
                "SELECT * FROM mesh_members WHERE network_id = ? AND device_id = ?",
                (network["id"], device_id),
            ).fetchone()
            if existing:
                if int(existing["user_id"]) != int(user["id"]):
                    raise HTTPException(status_code=409, detail="该设备标识已被其他成员使用")
                if not existing["enabled"]:
                    raise HTTPException(status_code=403, detail="该设备已被停用，请联系网络所有者")
                return {"network": _network_payload(dict(network), int(user["id"])), "member": _member_payload(dict(existing)), "already_member": True}
            if invite["revoked"]:
                raise HTTPException(status_code=410, detail="邀请已被撤销")
            try:
                expired = datetime.fromisoformat(invite["expires_at"]) <= now
            except ValueError:
                expired = True
            if expired:
                raise HTTPException(status_code=410, detail="邀请已过期")
            if int(invite["used_count"]) >= int(invite["max_uses"]):
                raise HTTPException(status_code=410, detail="邀请次数已用完")
            virtual_ip = _allocate_ip(conn, int(network["id"]), network["cidr"])
            conn.execute(
                "INSERT INTO mesh_members(network_id, user_id, device_id, device_name, virtual_ip, role, enabled, created_at) "
                "VALUES(?, ?, ?, ?, ?, 'member', 1, ?)",
                (network["id"], user["id"], device_id, device_name, virtual_ip, now_text),
            )
            conn.execute("UPDATE mesh_invites SET used_count = used_count + 1 WHERE id = ?", (invite["id"],))
    except sqlite3.IntegrityError as exc:
        raise HTTPException(status_code=409, detail="加入失败：设备或 IP 冲突，请重试") from exc
    network = _network_or_404(int(invite["network_id"]))
    member = db.query_one(
        "SELECT * FROM mesh_members WHERE network_id = ? AND user_id = ? AND device_id = ?",
        (network["id"], user["id"], device_id),
    )
    db.log_event("info", "mesh", f"通过邀请加入组网：{network['name']}", user_id=user["id"], ip=client_ip(request))
    joined = db.query_one(
        "SELECT m.*, u.username, u.display_name FROM mesh_members m JOIN users u ON u.id = m.user_id WHERE m.id = ?",
        (member["id"],),
    )
    return {"network": _network_payload(network, int(user["id"])), "member": _member_payload(joined or member), "already_member": False}


@router.post("/networks/{network_id}/rotate-secret")
def rotate_secret(network_id: int, request: Request, user: dict = Depends(get_current_user)):
    _require_enabled()
    network = _network_or_404(network_id)
    _require_owner(network, int(user["id"]))
    secret = secrets.token_urlsafe(32)
    version = int(network["secret_version"]) + 1
    db.execute(
        "UPDATE mesh_networks SET secret_enc = ?, secret_version = ?, updated_at = ? WHERE id = ?",
        (_encrypt_secret(secret), version, db.utcnow(), network_id),
    )
    db.log_event("warning", "mesh", f"轮换组网密钥：网络 {network_id} v{version}", user_id=user["id"], ip=client_ip(request))
    return {"ok": True, "secret_version": version, "note": "所有成员需刷新并在客户端重新连接后生效"}


@router.post("/networks/{network_id}/heartbeat")
def mesh_heartbeat(network_id: int, payload: MeshDeviceIn, user: dict = Depends(get_current_user)):
    """客户端在线心跳；只更新成员最近活跃时间。"""
    _require_enabled()
    _network_or_404(network_id)
    member = db.query_one(
        "SELECT * FROM mesh_members WHERE network_id = ? AND user_id = ? AND device_id = ?",
        (network_id, user["id"], payload.device_id.strip()),
    )
    if not member:
        raise HTTPException(status_code=404, detail="当前设备不是该网络成员")
    if not member["enabled"]:
        raise HTTPException(status_code=403, detail="当前设备已被停用")
    db.execute("UPDATE mesh_members SET last_seen_at = ? WHERE id = ?", (db.utcnow(), member["id"]))
    return {"ok": True}


@router.patch("/networks/{network_id}/members/{member_id}")
def update_member(network_id: int, member_id: int, payload: MeshMemberUpdateIn, request: Request, user: dict = Depends(get_current_user)):
    _require_enabled()
    network = _network_or_404(network_id)
    _require_owner(network, int(user["id"]))
    member = db.query_one("SELECT * FROM mesh_members WHERE id = ? AND network_id = ?", (member_id, network_id))
    if not member:
        raise HTTPException(status_code=404, detail="成员不存在")
    if payload.enabled is False and member["role"] == "owner":
        raise HTTPException(status_code=400, detail="不能停用网络所有者设备")
    updates: list[str] = []
    params: list[object] = []
    if payload.device_name is not None:
        name = payload.device_name.strip()
        if not name:
            raise HTTPException(status_code=400, detail="设备名称不能为空")
        updates.append("device_name = ?")
        params.append(name)
    if payload.enabled is not None:
        updates.append("enabled = ?")
        params.append(1 if payload.enabled else 0)
    if updates:
        params.extend([member_id, network_id])
        db.execute(f"UPDATE mesh_members SET {', '.join(updates)} WHERE id = ? AND network_id = ?", params)
        db.log_event("info", "mesh", f"更新组网成员：{member_id}", user_id=user["id"], ip=client_ip(request))
    updated = db.query_one(
        "SELECT m.*, u.username, u.display_name FROM mesh_members m JOIN users u ON u.id = m.user_id WHERE m.id = ?",
        (member_id,),
    )
    return {"member": _member_payload(updated)}


@router.delete("/networks/{network_id}/members/{member_id}")
def remove_member(network_id: int, member_id: int, request: Request, user: dict = Depends(get_current_user)):
    _require_enabled()
    network = _network_or_404(network_id)
    _require_owner(network, int(user["id"]))
    member = db.query_one("SELECT * FROM mesh_members WHERE id = ? AND network_id = ?", (member_id, network_id))
    if not member:
        raise HTTPException(status_code=404, detail="成员不存在")
    if member["role"] == "owner":
        raise HTTPException(status_code=400, detail="不能移除网络所有者，请删除整个网络")
    db.execute("DELETE FROM mesh_members WHERE id = ?", (member_id,))
    db.log_event("warning", "mesh", f"移除组网成员：{member_id}", user_id=user["id"], ip=client_ip(request))
    return {"ok": True, "note": "已移除成员；如需立即吊销其网络密钥，请轮换网络密钥"}


@router.post("/networks/{network_id}/leave")
def leave_network(network_id: int, payload: MeshDeviceIn, request: Request, user: dict = Depends(get_current_user)):
    _require_enabled()
    network = _network_or_404(network_id)
    member = db.query_one(
        "SELECT * FROM mesh_members WHERE network_id = ? AND user_id = ? AND device_id = ?",
        (network_id, user["id"], payload.device_id.strip()),
    )
    if not member:
        raise HTTPException(status_code=404, detail="当前设备不是该网络成员")
    if member["role"] == "owner":
        raise HTTPException(status_code=409, detail="网络所有者不能退出，请删除网络")
    db.execute("DELETE FROM mesh_members WHERE id = ?", (member["id"],))
    db.log_event("info", "mesh", f"退出组网：{network['name']}", user_id=user["id"], ip=client_ip(request))
    return {"ok": True}


@router.delete("/networks/{network_id}")
def delete_network(network_id: int, request: Request, user: dict = Depends(get_current_user)):
    _require_enabled()
    network = _network_or_404(network_id)
    _require_owner(network, int(user["id"]))
    db.execute("DELETE FROM mesh_networks WHERE id = ?", (network_id,))
    db.log_event("warning", "mesh", f"删除组网：{network['name']}", user_id=user["id"], ip=client_ip(request))
    return {"ok": True}
