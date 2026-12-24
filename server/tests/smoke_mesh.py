"""EasyTier 组网控制面冒烟测试（开发用）。

运行：
    python tests/smoke_mesh.py
"""
from __future__ import annotations

import os
import re
import shutil
import sys
from pathlib import Path

SERVER_ROOT = Path(__file__).resolve().parents[1]
PROJECT_ROOT = SERVER_ROOT.parent
DATA_DIR = PROJECT_ROOT / ".tmp" / "mesh_test_data"
if DATA_DIR.exists():
    shutil.rmtree(DATA_DIR)
DATA_DIR.mkdir(parents=True, exist_ok=True)
os.environ["NEXHUB_DATA_DIR"] = str(DATA_DIR)
os.environ["NEXHUB_DB_PATH"] = str(DATA_DIR / "test.db")
os.environ["NEXHUB_WEB_BASE"] = ""
os.environ["NEXHUB_ADMIN_PASSWORD"] = "Admin@12345"
os.environ["NEXHUB_DEMO_PASSWORD"] = "demo1234"
os.environ["NEXHUB_REGISTRATION_AUTO_APPROVE"] = "1"
os.environ["NEXHUB_MESH_RELAY_PEERS"] = "tcp://relay.example:11010,udp://relay.example:11010"
sys.path.insert(0, str(SERVER_ROOT))

from fastapi.testclient import TestClient  # noqa: E402

from app import db  # noqa: E402
from app.main import app  # noqa: E402

CLIENT_HEADERS = {"X-NexHub-Client-Version": "0.1.8"}
RELAY_PEERS = ["tcp://relay.example:11010", "udp://relay.example:11010"]


def check(condition: bool, message: str) -> None:
    if not condition:
        raise AssertionError(message)
    print("PASS:", message)


def auth(token: str) -> dict:
    return {"Authorization": f"Bearer {token}", **CLIENT_HEADERS}


def main() -> int:
    # HTTPS base URL：bootstrap 默认只在 HTTPS 下分发网络密钥
    with TestClient(app, base_url="https://testserver", follow_redirects=False) as client:
        health = client.get("/api/health").json()
        check("mesh" in health.get("features", []), "健康检查声明 mesh 能力")

        demo_login = client.post(
            "/api/auth/login", json={"username": "demo", "password": "demo1234"}
        )
        check(demo_login.status_code == 200, "演示账号登录")
        demo = auth(demo_login.json()["token"])

        empty = client.get("/api/mesh/networks", headers=demo)
        check(
            empty.status_code == 200
            and empty.json()["enabled"] is True
            and empty.json()["items"] == []
            and empty.json()["relay_peers"] == RELAY_PEERS,
            "空组网列表与中继节点配置",
        )

        created = client.post(
            "/api/mesh/networks",
            json={"name": "测试组网", "device_id": "device-demo-0001", "device_name": "演示电脑"},
            headers=demo,
        )
        check(created.status_code == 200, "创建组网")
        network = created.json()["network"]
        network_id = network["id"]
        network_name = network["network_name"]
        check(
            network["cidr"] == "10.126.1.0/24"
            and network["role"] == "owner"
            and re.fullmatch(r"nh-[0-9a-f]{10}", network_name) is not None
            and len(network["members"]) == 1
            and network["my_members"][0]["virtual_ip"] == "10.126.1.2"
            and network["members"][0]["role"] == "owner",
            "组网网段、网络标识与所有者首个虚拟 IP",
        )

        boot = client.get(
            f"/api/mesh/networks/{network_id}/bootstrap?device_id=device-demo-0001",
            headers=demo,
        )
        check(boot.status_code == 200 and boot.headers.get("cache-control") == "no-store", "HTTPS 设备引导且禁止缓存")
        bootstrap = boot.json()["bootstrap"]
        secret_v1 = bootstrap["network_secret"]
        check(
            bootstrap["virtual_ip"] == "10.126.1.2"
            and bootstrap["network_name"] == network_name
            and bootstrap["peers"] == RELAY_PEERS
            and bootstrap["listen_port"] == 11020
            and bootstrap["rpc_port"] == 15889
            and bootstrap["instance_name"] == f"nh-{network_id}"
            and bootstrap["hostname"].startswith("nexhub-")
            and len(secret_v1) >= 24
            and bootstrap["secret_version"] == 1,
            "引导配置包含密钥、虚拟 IP、中继与实例参数",
        )
        stored = db.query_one("SELECT secret_enc FROM mesh_networks WHERE id = ?", (network_id,))
        check(bool(stored) and secret_v1 not in stored["secret_enc"], "网络密钥在数据库中加密保存")
        wrong_device = client.get(
            f"/api/mesh/networks/{network_id}/bootstrap?device_id=device-other-9999",
            headers=demo,
        )
        check(wrong_device.status_code == 403, "非成员设备不能拉取组网密钥")

        invite = client.post(
            f"/api/mesh/networks/{network_id}/invites",
            json={"expires_hours": 1, "max_uses": 1},
            headers=demo,
        )
        check(invite.status_code == 200, "创建一次性组网邀请")
        invite_data = invite.json()["invite"]
        code = invite.json()["code"]
        check(
            re.fullmatch(r"NH-[0-9A-F]{4}-[0-9A-F]{4}-[0-9A-F]{4}", code) is not None,
            "邀请码格式",
        )
        invites = client.get(f"/api/mesh/networks/{network_id}/invites", headers=demo)
        check(
            invites.status_code == 200
            and len(invites.json()["items"]) == 1
            and invites.json()["items"][0]["active"] is True,
            "所有者查看有效邀请",
        )

        buddy_register = client.post(
            "/api/auth/register",
            json={"username": "mesh_buddy", "password": "buddy123456", "display_name": "同事"},
        )
        check(buddy_register.status_code == 200 and bool(buddy_register.json().get("token")), "注册第二个测试用户")
        buddy = auth(buddy_register.json()["token"])
        check(
            client.get("/api/mesh/networks", headers=buddy).json()["items"] == [],
            "新用户尚未加入任何组网",
        )
        check(
            client.post(
                f"/api/mesh/networks/{network_id}/invites",
                json={"expires_hours": 1, "max_uses": 1},
                headers=buddy,
            ).status_code == 403,
            "非所有者不能创建邀请",
        )

        accept = client.post(
            "/api/mesh/invites/accept",
            json={"code": code, "device_id": "device-buddy-0001", "device_name": "同事电脑"},
            headers=buddy,
        )
        check(accept.status_code == 200 and accept.json()["already_member"] is False, "第二用户通过邀请加入")
        buddy_member = accept.json()["member"]
        check(
            buddy_member["virtual_ip"] == "10.126.1.3"
            and buddy_member["role"] == "member"
            and buddy_member["username"] == "mesh_buddy"
            and len(accept.json()["network"]["members"]) == 2,
            "新成员分配下一个虚拟 IP 与普通成员角色",
        )
        again = client.post(
            "/api/mesh/invites/accept",
            json={"code": code, "device_id": "device-buddy-0001", "device_name": "同事电脑"},
            headers=buddy,
        )
        check(
            again.status_code == 200
            and again.json()["already_member"] is True
            and again.json()["member"]["virtual_ip"] == "10.126.1.3",
            "同一设备重复接受邀请返回已有成员",
        )
        second_device = client.post(
            "/api/mesh/invites/accept",
            json={"code": code, "device_id": "device-buddy-0002", "device_name": "第二台设备"},
            headers=buddy,
        )
        check(second_device.status_code == 410, "一次性邀请不能加入第二台设备")
        missing = client.post(
            "/api/mesh/invites/accept",
            json={"code": "NH-0000-0000-0000", "device_id": "device-buddy-0003", "device_name": "无效邀请"},
            headers=buddy,
        )
        check(missing.status_code == 404, "不存在的邀请码被拒绝")

        buddy_list = client.get("/api/mesh/networks", headers=buddy).json()["items"]
        check(
            len(buddy_list) == 1
            and buddy_list[0]["id"] == network_id
            and buddy_list[0]["role"] == "member"
            and buddy_list[0]["member_count"] == 2,
            "成员也能列出所属组网",
        )
        buddy_boot = client.get(
            f"/api/mesh/networks/{network_id}/bootstrap?device_id=device-buddy-0001",
            headers=buddy,
        )
        check(
            buddy_boot.status_code == 200
            and buddy_boot.json()["bootstrap"]["network_secret"] == secret_v1
            and buddy_boot.json()["bootstrap"]["virtual_ip"] == "10.126.1.3",
            "成员设备拉取同一网络密钥与自身虚拟 IP",
        )

        heartbeat = client.post(
            f"/api/mesh/networks/{network_id}/heartbeat",
            json={"device_id": "device-buddy-0001"},
            headers=buddy,
        )
        check(heartbeat.status_code == 200 and heartbeat.json()["ok"] is True, "成员在线心跳")
        members = client.get("/api/mesh/networks", headers=demo).json()["items"][0]["members"]
        buddy_row = next(item for item in members if item["device_id"] == "device-buddy-0001")
        check(buddy_row["online"] is True, "心跳后成员显示在线")
        check(
            client.post(
                f"/api/mesh/networks/{network_id}/heartbeat",
                json={"device_id": "device-demo-0001"},
                headers=buddy,
            ).status_code == 404,
            "不能替其他设备发送心跳",
        )

        for path, payload in (
            (f"/api/mesh/networks/{network_id}/rotate-secret", None),
            (f"/api/mesh/networks/{network_id}/members/{buddy_member['id']}", None),
        ):
            method = "post" if "rotate" in path else "delete"
            response = getattr(client, method)(path, headers=buddy, **({"json": payload} if payload else {}))
            check(response.status_code == 403, f"普通成员无权调用 {path.rsplit('/', 1)[-1]}")

        renamed = client.patch(
            f"/api/mesh/networks/{network_id}/members/{buddy_member['id']}",
            json={"device_name": "同事新电脑"},
            headers=demo,
        )
        check(renamed.status_code == 200 and renamed.json()["member"]["device_name"] == "同事新电脑", "所有者重命名成员设备")
        disabled = client.patch(
            f"/api/mesh/networks/{network_id}/members/{buddy_member['id']}",
            json={"enabled": False},
            headers=demo,
        )
        check(disabled.status_code == 200 and disabled.json()["member"]["enabled"] is False, "所有者停用成员设备")
        disabled_boot = client.get(
            f"/api/mesh/networks/{network_id}/bootstrap?device_id=device-buddy-0001",
            headers=buddy,
        )
        check(disabled_boot.status_code == 403, "停用设备不能拉取密钥")
        disabled_heartbeat = client.post(
            f"/api/mesh/networks/{network_id}/heartbeat",
            json={"device_id": "device-buddy-0001"},
            headers=buddy,
        )
        check(disabled_heartbeat.status_code == 403, "停用设备不能发送心跳")
        reenabled = client.patch(
            f"/api/mesh/networks/{network_id}/members/{buddy_member['id']}",
            json={"enabled": True},
            headers=demo,
        )
        check(reenabled.status_code == 200 and reenabled.json()["member"]["enabled"] is True, "所有者重新启用成员设备")
        owner_member = client.get("/api/mesh/networks", headers=demo).json()["items"][0]["members"][0]
        check(owner_member["role"] == "owner", "定位所有者成员")
        check(
            client.patch(
                f"/api/mesh/networks/{network_id}/members/{owner_member['id']}",
                json={"enabled": False},
                headers=demo,
            ).status_code == 400,
            "不能停用所有者自己的设备",
        )
        check(
            client.post(
                f"/api/mesh/networks/{network_id}/leave",
                json={"device_id": "device-demo-0001"},
                headers=demo,
            ).status_code == 409,
            "所有者不能退出组网",
        )

        rotated = client.post(f"/api/mesh/networks/{network_id}/rotate-secret", headers=demo)
        check(
            rotated.status_code == 200 and rotated.json()["secret_version"] == 2,
            "所有者轮换网络密钥",
        )
        boot_v2 = client.get(
            f"/api/mesh/networks/{network_id}/bootstrap?device_id=device-buddy-0001",
            headers=buddy,
        ).json()["bootstrap"]
        check(
            boot_v2["secret_version"] == 2
            and boot_v2["network_secret"] != secret_v1
            and len(boot_v2["network_secret"]) >= 24,
            "轮换后成员刷新获得新密钥",
        )

        removed = client.delete(
            f"/api/mesh/networks/{network_id}/members/{buddy_member['id']}", headers=demo
        )
        check(removed.status_code == 200 and removed.json()["ok"] is True, "所有者移除成员")
        check(
            client.get(f"/api/mesh/networks/{network_id}/bootstrap?device_id=device-buddy-0001", headers=buddy).status_code == 403,
            "被移除成员不能拉取密钥",
        )
        check(client.get("/api/mesh/networks", headers=buddy).json()["items"] == [], "被移除成员不再看到组网")

        invite2 = client.post(
            f"/api/mesh/networks/{network_id}/invites",
            json={"expires_hours": 1, "max_uses": 1},
            headers=demo,
        )
        check(invite2.status_code == 200, "移除后再次生成邀请")
        rejoin = client.post(
            "/api/mesh/invites/accept",
            json={"code": invite2.json()["code"], "device_id": "device-buddy-0002", "device_name": "第二台设备"},
            headers=buddy,
        )
        check(rejoin.status_code == 200 and rejoin.json()["already_member"] is False, "成员用第二台设备重新加入")
        # 第二台设备拿走 .2 之后的空闲地址：原 .3 已被移除，因此再次是 .3
        check(rejoin.json()["member"]["virtual_ip"] == "10.126.1.3", "移除后虚拟 IP 可被复用")
        leave = client.post(
            f"/api/mesh/networks/{network_id}/leave",
            json={"device_id": "device-buddy-0002"},
            headers=buddy,
        )
        check(leave.status_code == 200 and leave.json()["ok"] is True, "普通成员主动退出组网")
        check(client.get("/api/mesh/networks", headers=buddy).json()["items"] == [], "退出后组网列表为空")

        deleted = client.delete(f"/api/mesh/networks/{network_id}", headers=demo)
        check(deleted.status_code == 200 and deleted.json()["ok"] is True, "所有者删除组网")
        check(client.get("/api/mesh/networks", headers=demo).json()["items"] == [], "删除后组网列表为空")
        check(
            client.get(
                f"/api/mesh/networks/{network_id}/bootstrap?device_id=device-demo-0001",
                headers=demo,
            ).status_code == 404,
            "删除后引导接口不再可用",
        )

        print("\nALL MESH CHECKS PASSED")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
