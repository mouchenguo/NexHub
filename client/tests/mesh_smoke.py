"""EasyTier 组网客户端纯逻辑冒烟测试（不会修改真实服务/网络配置）。

运行：python client/tests/mesh_smoke.py
"""
from __future__ import annotations

import os
import sys
import tempfile
import tomllib
from pathlib import Path
from types import SimpleNamespace

CLIENT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(CLIENT_ROOT))

passed = 0


def check(name: str, condition: bool) -> None:
    global passed
    if not condition:
        raise AssertionError(name)
    passed += 1
    print(f"PASS {name}")


def bootstrap(**overrides):
    data = {
        "network_name": "nh-test-1234",
        "network_secret": "secret-v1",
        "virtual_ip": "10.126.1.2",
        "cidr": "10.126.1.0/24",
        "listen_port": 11020,
        "rpc_port": 15889,
        "peers": [
            "udp://47.108.130.177:11010",
            "tcp://47.108.130.177:11010",
            "bad-peer",
            "udp://47.108.130.177:11010",
        ],
        "instance_name": "Alice's Laptop",
        "hostname": "Alice-PC",
    }
    data.update(overrides)
    return data


def main() -> int:
    with tempfile.TemporaryDirectory(prefix="nexhub-mesh-test-") as temp:
        os.environ["NEXHUB_EASYTIER_STATE"] = str(Path(temp) / "easytier.json")
        from nexhub.services import easytier_service as et

        check("lan cidr normalized", et.validate_lan_cidr("192.168.1.7/24") == "192.168.1.0/24")
        check("lan cidr empty", et.validate_lan_cidr("") == "")
        for bad in ("8.8.8.0/24", "192.168.1.0/31", "not-a-cidr"):
            try:
                et.validate_lan_cidr(bad)
            except ValueError:
                check(f"reject lan cidr {bad}", True)
            else:
                raise AssertionError(f"accepted invalid lan cidr: {bad}")
        check("peer valid", et.validate_peer("udp://47.108.130.177:11010").startswith("udp://"))
        for bad in ("https://47.108.130.177:11010", "udp://host", "udp://host:70000"):
            try:
                et.validate_peer(bad)
            except ValueError:
                check(f"reject peer {bad}", True)
            else:
                raise AssertionError(f"accepted invalid peer: {bad}")

        content = et.generate_config(bootstrap(), "192.168.1.0/24")
        parsed = tomllib.loads(content)
        check("config network name", parsed["network_identity"]["network_name"] == "nh-test-1234")
        check("config network secret", parsed["network_identity"]["network_secret"] == "secret-v1")
        check("config ipv4 cidr", parsed["ipv4"] == "10.126.1.2/24")
        check("config safe instance name", parsed["instance_name"] == "Alice-s-Laptop")
        check(
            "config listeners",
            parsed["listeners"] == ["udp://0.0.0.0:11020", "tcp://0.0.0.0:11020"],
        )
        check(
            "config peers deduped/filtered",
            [item["uri"] for item in parsed["peer"]]
            == ["udp://47.108.130.177:11010", "tcp://47.108.130.177:11010"],
        )
        check("config lan proxy", parsed["proxy_network"] == [{"cidr": "192.168.1.0/24"}])
        check("no local lan omits proxy", "proxy_network" not in tomllib.loads(et.generate_config(bootstrap())))
        for bad in (
            bootstrap(virtual_ip="8.8.8.8"),
            bootstrap(virtual_ip="10.126.2.2"),
            bootstrap(network_secret="a\nb"),
        ):
            try:
                et.generate_config(bad)
            except ValueError:
                check("reject invalid bootstrap", True)
            else:
                raise AssertionError("accepted invalid bootstrap")

        check(
            "configs accepted",
            et.validate_configs([{"name": "mesh-1.toml", "content": "x=1"}])[0][0] == "mesh-1.toml",
        )
        for bad in (
            [{"name": "../x.toml", "content": ""}],
            [{"name": "mesh-1.toml", "content": "a"}, {"name": "mesh-1.toml", "content": "b"}],
            [{"name": "mesh-1.toml", "content": "x" * (64 * 1024 + 1)}],
        ):
            try:
                et.validate_configs(bad)
            except ValueError:
                check("reject invalid configs", True)
            else:
                raise AssertionError("accepted invalid configs")

        class FakeApi:
            def __init__(self):
                self.secret = "secret-v1"
                self.heartbeats: list[tuple[int, str]] = []

            def mesh_bootstrap(self, network_id: int, device_id: str):
                return {
                    "network": {"id": network_id, "name": "测试网络"},
                    "bootstrap": bootstrap(
                        network_secret=self.secret,
                        secret_version=2 if self.secret == "secret-v2" else 1,
                    ),
                }

            def mesh_heartbeat(self, network_id: int, device_id: str):
                self.heartbeats.append((network_id, device_id))

        fake_api = FakeApi()
        config = SimpleNamespace(
            demo_mode=False, device_id="device-a", device_name="Alice-PC", save=lambda: None
        )
        manager = et.MeshManager(config, fake_api)
        synced: list[tuple[list[dict[str, str]], int]] = []
        manager._sync = lambda configs, rpc_port: synced.append((configs, rpc_port)) or {"ok": True}
        manager.connect(1, "192.168.1.0/24")
        state = et.load_state()
        check("connect persists membership", state["connected"]["1"]["virtual_ip"] == "10.126.1.2")
        check("connect persists lan", state["lan_cidrs"]["1"] == "192.168.1.0/24")
        check("connect syncs one config", len(synced[-1][0]) == 1)
        check("connect sync uses rpc port", synced[-1][1] == 15889)
        first = tomllib.loads(synced[-1][0][0]["content"])
        check("first secret used", first["network_identity"]["network_secret"] == "secret-v1")

        fake_api.secret = "secret-v2"
        manager.resync()
        second = tomllib.loads(synced[-1][0][0]["content"])
        check("resync refreshes rotated secret", second["network_identity"]["network_secret"] == "secret-v2")
        check("resync updates secret version", et.load_state()["connected"]["1"]["secret_version"] == 2)

        manager.heartbeat()
        check("heartbeat reports connected network", fake_api.heartbeats == [(1, "device-a")])

        manager.disconnect(1)
        check("disconnect syncs empty configs", synced[-1][0] == [])
        check("disconnect clears membership", et.load_state()["connected"] == {})
        check("disconnect keeps local share preference", et.load_state()["lan_cidrs"].get("1") == "192.168.1.0/24")

        # 回归测试：sync_configs 必须先停服务再部署二进制，且内容一致的文件跳过覆盖（防 WinError 32）
        src_file = Path(temp) / "src.bin"
        dst_file = Path(temp) / "dst.bin"
        src_file.write_bytes(b"easytier-binary-payload")
        et._copy_file_with_retry(src_file, dst_file)
        check("identical file detected", et._files_identical(src_file, dst_file))

        events: list[str] = []
        orig_stop, orig_copy, orig_restrict, orig_install, orig_write, orig_start = (
            et._stop_service,
            et._copy_bundle,
            et._restrict_directory,
            et._install_service,
            et._write_configs,
            et._start_service,
        )
        os.environ["NEXHUB_EASYTIER_DATA"] = str(Path(temp) / "et_data")
        try:
            et._stop_service = lambda: events.append("stop") or "STOPPED"
            et._copy_bundle = lambda: events.append("copy")
            et._restrict_directory = lambda _p: events.append("restrict")
            et._install_service = lambda _p, reinstall=False: events.append("install")
            et._write_configs = lambda _c: events.append("write")
            et._start_service = lambda: events.append("start") or "RUNNING"
            et.sync_configs([{"name": "mesh-1.toml", "content": "x = 1"}])
            check("sync_configs stops before copy", events.index("stop") < events.index("copy"))
            check("sync_configs starts after write", events.index("write") < events.index("start"))
        finally:
            et._stop_service = orig_stop
            et._copy_bundle = orig_copy
            et._restrict_directory = orig_restrict
            et._install_service = orig_install
            et._write_configs = orig_write
            et._start_service = orig_start

        # 自动探测本机局域网段（不返回回环/链路本地/组网池）
        detected = et.detect_local_lan_cidrs()
        check("detect_local_lan_cidrs returns list", isinstance(detected, list))
        for item in detected:
            check("detected cidr valid", et.validate_lan_cidr(item["cidr"]) == item["cidr"])
            check("detected excludes mesh pool", not item["cidr"].startswith("10.126."))

        # 流量字节字符串解析校验
        check("parse_byte_size B", et.parse_byte_size("0 B") == 0)
        check("parse_byte_size kB", et.parse_byte_size("6.54 kB") == int(6.54 * 1024))
        check("parse_byte_size MB", et.parse_byte_size("1.5 MB") == int(1.5 * 1024 * 1024))
        check("parse_byte_size dash", et.parse_byte_size("-") == 0)

    print(f"ALL CLIENT MESH CHECKS PASSED: {passed}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
