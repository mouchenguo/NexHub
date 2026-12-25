"""NPS 隧道业务层：服务端自动创建 NPS 客户端，本机下发 NPC 配置。"""
from __future__ import annotations

import socket
import time
from typing import Any

from ..api_client import ApiClient, ApiError
from ..config import AppConfig, split_server_url
from .demo_store import DemoStore
from .npc_service import NpcManager, get_machine_id


class TunnelService:
    def __init__(
        self,
        config: AppConfig,
        api: ApiClient,
        demo: DemoStore,
        npc: NpcManager | None = None,
    ):
        self.config = config
        self.api = api
        self.demo = demo
        self.npc = npc or NpcManager()

    @property
    def online(self) -> bool:
        return not self.config.demo_mode

    def machine_identity(self) -> tuple[str, str]:
        machine_id = get_machine_id()
        hostname = (self.config.device_name or socket.gethostname() or "Windows-PC").strip()
        return machine_id, hostname

    def list_hosts(self) -> list[dict]:
        if self.online:
            mid, _ = self.machine_identity()
            return self.api.list_nps_hosts(machine_id=mid)
        return []

    def create_host(self, name: str) -> dict:
        if not self.online:
            raise RuntimeError("离线体验模式不能创建 NPS 主机")
        name = name.strip()
        if not name:
            raise ValueError("请填写主机名称")
        mid, hostname = self.machine_identity()
        return self.api.create_nps_host(
            {"name": name, "machine_id": mid, "hostname": hostname}
        )

    def list_tunnels(self) -> list[dict]:
        if self.online:
            mid, _ = self.machine_identity()
            return self.api.list_nps_tunnels(machine_id=mid)
        return self.demo.list_nps_tunnels()

    def create_tunnel(
        self,
        name: str,
        local_host: str,
        local_port: int,
        rdp_task: bool = False,
        host_id: int | None = None,
        public_port: int | None = None,
    ) -> dict:
        local_host = (local_host or "127.0.0.1").strip()
        name = (name or "").strip() or (
            f"穿透-{int(local_port)}-{int(public_port)}"
            if public_port
            else f"穿透-{int(local_port)}"
        )
        if not local_host:
            raise ValueError("请填写本地服务 IP 或主机名")
        if self.online:
            mid, hostname = self.machine_identity()
            local_vkey = self._local_vkey()
            payload: dict[str, Any] = {
                "name": name,
                "local_host": local_host,
                "local_port": int(local_port),
                "rdp_task": bool(rdp_task),
                "host_id": int(host_id) if host_id else None,
                "machine_id": mid,
                "hostname": hostname,
                "local_vkey": local_vkey,
                "client_managed": True,
            }
            if public_port is not None:
                payload["public_port"] = int(public_port)
            tunnel = self.api.create_nps_tunnel(payload)
            try:
                self.apply_tunnel(tunnel)
                if tunnel.get("public_address"):
                    self.config.nps.host_domain = str(tunnel["public_address"]).strip()
                    self.config.save()
            except Exception as exc:  # noqa: BLE001 - 下发给 UI 展示
                tunnel["local_error"] = str(exc)
            return tunnel
        return self.demo.create_nps_tunnel(
            name=name,
            local_host=local_host,
            local_port=int(local_port),
            public_port=public_port,
        )

    def _local_vkey(self) -> str:
        try:
            cfg = self.npc.read_config()
            vk = str(cfg.get("vkey") or "").strip()
            if vk:
                return vk
        except Exception:  # noqa: BLE001
            pass
        return str(self.config.nps.vkey or "").strip()

    def ensure_local_tunnel(self, local_port: int = 3389, force: bool = False) -> dict | None:
        """安装/启动后确保当前设备在 NPS 中有主机、隧道和可用 NPC 配置。"""
        if not self.online:
            return None
        return self.auto_configure_local(local_port, force=force)

    def auto_configure_local(self, local_port: int = 3389, force: bool = False) -> dict:
        """一键自动配置：按物理机 machine_id 幂等复用唯一主机，写入底部 [tcp_*] 并重启 NPC。"""
        if not self.online:
            raise RuntimeError("请先登录后再自动配置 NPC")
        mid, device_name = self.machine_identity()
        tunnel_name = f"RDP-{device_name}"[:64]
        try:
            response = self.api.auto_nps_tunnel(
                {
                    "name": tunnel_name,
                    "host_name": f"Host-{device_name}"[:80],
                    "local_host": "127.0.0.1",
                    "local_port": int(local_port),
                    "rdp_task": True,
                    "machine_id": mid,
                    "hostname": device_name,
                    "local_vkey": self._local_vkey(),
                    "client_managed": True,
                }
            )
        except ApiError as exc:
            if exc.status_code == 404:
                raise RuntimeError(
                    "当前服务端版本过低，不支持 NPC 一键自动配置。"
                    "请升级服务端，或手动填写 NPS 地址和 vkey。"
                ) from exc
            raise
        tunnel = response.get("tunnel") if isinstance(response, dict) else None
        if not isinstance(tunnel, dict) or not tunnel.get("vkey"):
            raise RuntimeError("服务端未返回可用的 NPS 主机配置")
        local = self.apply_tunnel(tunnel, force=force)
        result = dict(tunnel)
        result["created"] = bool(response.get("created"))
        result["local"] = local
        result["npc"] = local.get("status", {})
        return result

    def update_tunnel(
        self,
        tunnel: dict,
        name: str,
        local_host: str,
        local_port: int,
        public_port: int | None = None,
    ) -> dict:
        if self.online:
            payload: dict[str, Any] = {
                "name": name.strip(),
                "local_host": local_host.strip(),
                "local_port": int(local_port),
            }
            if public_port is not None:
                payload["public_port"] = int(public_port)
            return self.api.update_nps_tunnel(int(tunnel["id"]), payload)
        return self.demo.update_nps_tunnel(
            int(tunnel["id"]),
            name=name.strip(),
            local_host=local_host.strip(),
            local_port=int(local_port),
            public_port=public_port,
        )

    def probe_node(self) -> dict[str, Any]:
        """探测唯一穿透节点状态与客户端实时延迟。"""
        npc = self.npc.status()
        if not self.online:
            _, host, _ = split_server_url(self.config.server_url)
            return {
                "name": "官方穿透节点（离线演示）",
                "server_addr": self.config.nps.server_addr or host or "127.0.0.1",
                "server_port": int(self.config.nps.server_port or 8024),
                "online": False,
                "latency_ms": None,
                "npc": npc,
                "message": "登录后自动连接 ECS 穿透节点并每 60 秒测速",
            }
        started = time.perf_counter()
        node: dict[str, Any] = {}
        try:
            payload = self.api.nps_node_status()
            if isinstance(payload, dict) and isinstance(payload.get("node"), dict):
                node = dict(payload["node"])
        except Exception:
            node = {}
        http_ms = max(1, int(round((time.perf_counter() - started) * 1000)))
        _, fallback_host, _ = split_server_url(self.config.server_url)
        server_addr = str(node.get("server_addr") or self.config.nps.server_addr or fallback_host or "").strip()
        server_port = int(node.get("server_port") or self.config.nps.server_port or 8024)
        latency_ms = node.get("bridge_latency_ms")
        online = bool(node.get("online"))
        if server_addr:
            t0 = time.perf_counter()
            try:
                with socket.create_connection((server_addr, server_port), timeout=2.5):
                    latency_ms = max(1, int(round((time.perf_counter() - t0) * 1000)))
                    online = True
            except OSError:
                if latency_ms is None and online:
                    latency_ms = http_ms
        return {
            "name": str(node.get("name") or "官方主节点 · 阿里云 ECS"),
            "server_addr": server_addr,
            "server_port": server_port,
            "online": online,
            "latency_ms": latency_ms,
            "npc": npc,
            "message": str(node.get("message") or ("节点在线" if online else "节点暂不可达")),
        }

    def check_ports(
        self, local_port: int, public_port: int, exclude_id: int = 0
    ) -> dict[str, Any]:
        """同时检测本机服务端口是否监听、外部公网端口是否被占用。"""
        local_listening = False
        try:
            with socket.create_connection(("127.0.0.1", int(local_port)), timeout=0.18):
                local_listening = True
        except OSError:
            local_listening = False

        if self.online:
            res = self.api.check_nps_port(int(public_port), exclude_id=exclude_id)
            return {
                "local_port": int(local_port),
                "local_listening": local_listening,
                "public_port": int(public_port),
                "public_available": bool(res.get("available")),
                "public_occupied": bool(res.get("occupied")),
                "reason": str(res.get("reason") or ""),
                "suggested_port": res.get("suggested_port"),
            }

        reserved = {22, 53, 80, 443, 8000, 8001, 8024, 8025, 8026, 8027, 8080, 8081, 8090, 8443, 18000}
        pub = int(public_port)
        used = {
            int(item.get("public_port") or 0)
            for item in self.demo.list_nps_tunnels()
            if int(item.get("id") or 0) != int(exclude_id)
        }
        if pub < 1024 or pub > 65535:
            ok, reason = False, "1-1023 为系统保留端口，请使用 1024-65535"
        elif pub in reserved:
            ok, reason = False, f"端口 {pub} 为服务器核心服务保留端口"
        elif pub in used:
            ok, reason = False, "已被演示模式现有隧道占用"
        else:
            ok, reason = True, "外部端口空闲可用"
        suggested = next((p for p in range(30000, 30101) if p not in used and p not in reserved), 30010)
        return {
            "local_port": int(local_port),
            "local_listening": local_listening,
            "public_port": pub,
            "public_available": ok,
            "public_occupied": not ok,
            "reason": reason,
            "suggested_port": None if ok else suggested,
        }

    def set_enabled(self, tunnel: dict, enabled: bool) -> dict:
        if self.online:
            return self.api.set_nps_tunnel_enabled(int(tunnel["id"]), enabled)
        return self.demo.set_nps_tunnel_enabled(int(tunnel["id"]), enabled)

    def delete_tunnel(self, tunnel: dict) -> dict:
        if self.online:
            return self.api.delete_nps_tunnel(int(tunnel["id"]))
        return self.demo.delete_nps_tunnel(int(tunnel["id"]))

    # ------------------------------------------------------------------
    def _host_tunnels(self, tunnel: dict) -> list[dict]:
        """收集同一 NPS 主机下的全部隧道，供方案 A 整体写入底部 [tcp_*] 托管区。"""
        try:
            all_rows = self.list_tunnels()
        except Exception:  # noqa: BLE001
            return [tunnel]
        target_cid = int(tunnel.get("nps_client_id") or 0)
        target_hid = int(tunnel.get("host_id") or 0)
        matched = [
            row
            for row in all_rows
            if (target_hid and int(row.get("host_id") or 0) == target_hid)
            or (target_cid and int(row.get("nps_client_id") or 0) == target_cid)
        ]
        if not matched:
            return [tunnel]
        return matched

    def apply_tunnel(self, tunnel: dict, force: bool = True) -> dict[str, Any]:
        """方案 A：保留原 npc.conf（有原生密钥时启用双配置 nexhub.conf），底部追加 [tcp_*]。"""
        if not self.online:
            return {"demo": True, "message": "离线体验不会写入本机 npc.conf"}
        server_addr = str(tunnel.get("server_addr") or "").strip()
        server_port = int(tunnel.get("server_port") or 8024)
        vkey = str(tunnel.get("vkey") or "").strip()
        if not server_addr or not vkey:
            raise ValueError("隧道缺少 NPS 地址或 vkey")
        target_server = f"{server_addr}:{server_port}"

        status = self.npc.status()
        if not status.get("installed") or not status.get("service_installed"):
            status = self.npc.install()
        if not status.get("installed"):
            raise RuntimeError("NPC 安装失败，未找到 npc.exe")

        host_tunnels = self._host_tunnels(tunnel)
        sync_res = self.npc.sync_nexhub_config(
            target_server,
            vkey,
            tunnels=host_tunnels,
            known_vkey=str(self.config.nps.vkey or ""),
        )

        status = self.npc.status()
        if not status.get("running"):
            raise RuntimeError(
                "配置已写入，但 NPC 服务未运行。请检查管理员授权或 Npc 服务日志。"
            )
        if tunnel.get("public_address"):
            self.config.nps.host_domain = str(tunnel["public_address"]).strip()
        self._remember_local_config(server_addr, server_port, vkey)
        return {
            "changed": True,
            "mode": sync_res.get("mode", "single"),
            "path": sync_res.get("path") or status.get("config_path", ""),
            "status": status,
            "server_addr": target_server,
            "vkey": vkey,
        }

    def restart_npc(self) -> dict:
        if not self.online:
            return {"demo": True}
        if not self.npc.status().get("installed"):
            raise RuntimeError("NPC 尚未安装，请先在设置中安装 NPC")
        return self.npc.restart()

    def npc_status(self) -> dict:
        return self.npc.status()

    def _remember_local_config(self, server_addr: str, server_port: int, vkey: str) -> None:
        nps = self.config.nps
        nps.server_addr = server_addr
        nps.server_port = server_port
        nps.vkey = vkey
        self.config.save()
