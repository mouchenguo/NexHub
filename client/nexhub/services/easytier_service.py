"""EasyTier 内置组件、组网配置生成与提权服务管理。

纯逻辑部分不依赖 Qt，方便测试。程序目录只读，运行配置放在
``C:\\ProgramData\\NexHub\\EasyTier``，敏感配置文件仅允许 SYSTEM/管理员读取。
"""
from __future__ import annotations

import ctypes
from ctypes import wintypes
import hashlib
import ipaddress
import json
import logging
import os
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
import uuid
from pathlib import Path
from typing import Any

from ..api_client import ApiClient, ApiError
from ..paths import CLIENT_ROOT, app_data_dir, resource_path
from .windows_service import is_admin

log = logging.getLogger(__name__)

EASYTIER_VERSION = "2.6.4"
SERVICE_NAME = "NexHubEasyTier"
DEFAULT_RPC_PORT = 15889
DEFAULT_LISTEN_PORT = 11020
CREATE_NO_WINDOW = 0x08000000
SEE_MASK_NOCLOSEPROCESS = 0x00000040
SEE_MASK_FLAG_NO_UI = 0x00000400
ERROR_CANCELLED = 1223

_SAFE_NAME = re.compile(r"^[A-Za-z0-9_.-]+$")
_PRIVATE_NETS = tuple(
    ipaddress.ip_network(value)
    for value in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16")
)


class _SHELLEXECUTEINFOW(ctypes.Structure):
    _fields_ = [
        ("cbSize", wintypes.DWORD), ("fMask", wintypes.ULONG),
        ("hwnd", wintypes.HWND), ("lpVerb", wintypes.LPCWSTR),
        ("lpFile", wintypes.LPCWSTR), ("lpParameters", wintypes.LPCWSTR),
        ("lpDirectory", wintypes.LPCWSTR), ("nShow", ctypes.c_int),
        ("hInstApp", ctypes.c_void_p), ("lpIDList", ctypes.c_void_p),
        ("lpClass", wintypes.LPCWSTR), ("hkeyClass", ctypes.c_void_p),
        ("dwHotKey", wintypes.DWORD), ("hIcon", ctypes.c_void_p),
        ("hProcess", wintypes.HANDLE),
    ]


# ---------------------------------------------------------------------- 路径
def install_dir() -> Path:
    override = os.environ.get("NEXHUB_EASYTIER_DIR")
    if override:
        return Path(override).expanduser()
    base = Path(os.environ.get("ProgramFiles", r"C:\Program Files"))
    return base / "NexHub" / "EasyTier"


def component_data_dir() -> Path:
    override = os.environ.get("NEXHUB_EASYTIER_DATA")
    if override:
        return Path(override).expanduser()
    base = Path(os.environ.get("ProgramData", r"C:\ProgramData"))
    return base / "NexHub" / "EasyTier"


def config_dir() -> Path:
    return component_data_dir() / "configs"


def log_dir() -> Path:
    return component_data_dir() / "logs"


def bundle_dir() -> Path:
    override = os.environ.get("NEXHUB_EASYTIER_BUNDLE")
    if override:
        return Path(override).expanduser()
    return resource_path("easytier")


def core_exe() -> Path:
    return install_dir() / "easytier-core.exe"


def cli_exe() -> Path:
    return install_dir() / "easytier-cli.exe"


def bundled_core_exe() -> Path:
    return bundle_dir() / "easytier-core.exe"


def has_bundle() -> bool:
    root = bundle_dir()
    return all((root / name).is_file() for name in ("easytier-core.exe", "easytier-cli.exe"))


def state_path() -> Path:
    override = os.environ.get("NEXHUB_EASYTIER_STATE")
    return Path(override) if override else app_data_dir() / "easytier.json"


def load_state() -> dict[str, Any]:
    target = state_path()
    try:
        raw = json.loads(target.read_text(encoding="utf-8")) if target.is_file() else {}
    except (OSError, ValueError):
        raw = {}
    if not isinstance(raw, dict):
        raw = {}
    connected = raw.get("connected") if isinstance(raw.get("connected"), dict) else {}
    lan = raw.get("lan_cidrs") if isinstance(raw.get("lan_cidrs"), dict) else {}
    rpc_port = raw.get("rpc_port")
    return {"connected": connected, "lan_cidrs": lan, "rpc_port": rpc_port if isinstance(rpc_port, int) else DEFAULT_RPC_PORT}


def save_state(state: dict[str, Any]) -> None:
    target = state_path()
    target.parent.mkdir(parents=True, exist_ok=True)
    temp = target.with_suffix(".json.tmp")
    temp.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(temp, target)


# ---------------------------------------------------------------------- 纯逻辑
_VIRTUAL_IFACE_KEYWORDS = (
    "vmware", "vmnet", "virtualbox", "vbox", "vethernet", "hyper-v",
    "wsl", "docker", "wintun", "easytier", "tailscale", "zerotier",
    "clash", "mihomo", "sing-box", "wireguard", "openvpn", "tap", "tun",
    "loopback", "bluetooth", "蓝牙", "npcap", "teredo", "isatap",
)
_PREFERRED_IFACE_KEYWORDS = ("wlan", "wi-fi", "wifi", "以太网", "ethernet", "本地连接")
_MESH_POOL = ipaddress.ip_network("10.126.0.0/16")


def detect_local_lan_cidrs() -> list[dict[str, str]]:
    """自动探测本机活跃物理网卡的局域网段（过滤虚拟网卡、回环、链路本地与组网段）。"""
    try:
        import psutil
    except Exception:  # noqa: BLE001
        return []
    try:
        stats = psutil.net_if_stats()
        addrs = psutil.net_if_addrs()
    except Exception:  # noqa: BLE001
        return []

    seen: set[str] = set()
    results: list[tuple[int, dict[str, str]]] = []
    for iface, items in addrs.items():
        st = stats.get(iface)
        if st is not None and not st.isup:
            continue
        low = iface.lower()
        if any(kw in low for kw in _VIRTUAL_IFACE_KEYWORDS):
            continue
        for addr in items:
            if addr.family != socket.AF_INET or not addr.address or not addr.netmask:
                continue
            try:
                iface_net = ipaddress.IPv4Interface(f"{addr.address}/{addr.netmask}")
                ip = iface_net.ip
                if not ip.is_private or ip.is_loopback or ip.is_link_local or ip in _MESH_POOL:
                    continue
                cidr = validate_lan_cidr(str(iface_net.network))
            except ValueError:
                continue
            if not cidr or cidr in seen:
                continue
            seen.add(cidr)
            priority = 0 if any(kw in low for kw in _PREFERRED_IFACE_KEYWORDS) else 1
            results.append((priority, {"iface": iface, "ip": str(ip), "cidr": cidr}))

    results.sort(key=lambda pair: (pair[0], pair[1]["iface"]))
    return [item for _, item in results]


def validate_lan_cidr(value: str) -> str:
    text = (value or "").strip()
    if not text:
        return ""
    try:
        network = ipaddress.ip_network(text, strict=False)
    except ValueError as exc:
        raise ValueError("共享网段格式示例：192.168.1.0/24") from exc
    if network.version != 4 or not any(network.subnet_of(item) for item in _PRIVATE_NETS):
        raise ValueError("只能共享 RFC1918 私有 IPv4 网段")
    if not 8 <= network.prefixlen <= 30:
        raise ValueError("共享网段前缀长度需在 /8 到 /30 之间")
    return str(network)


def validate_peer(value: str) -> str:
    text = value.strip()
    if not re.match(r"^(tcp|udp|wg|ws|wss)://[^\s\"']+:\d+$", text):
        raise ValueError(f"中继地址格式无效：{text}")
    port = int(text.rsplit(":", 1)[1])
    if not 1 <= port <= 65535:
        raise ValueError("中继端口无效")
    return text


def _toml_string(value: str) -> str:
    # JSON 字符串与 TOML basic string 的转义规则兼容
    return json.dumps(value, ensure_ascii=False)


def generate_config(bootstrap: dict[str, Any], local_cidr: str = "") -> str:
    """根据服务端 bootstrap 生成单个 EasyTier 实例 TOML。"""
    if not isinstance(bootstrap, dict):
        raise ValueError("组网配置无效")
    network_name = str(bootstrap.get("network_name") or "").strip()
    secret = str(bootstrap.get("network_secret") or "").strip()
    if not network_name or not secret or "\n" in secret or "\r" in secret:
        raise ValueError("服务端返回的组网密钥无效")
    try:
        ip = ipaddress.ip_address(str(bootstrap.get("virtual_ip") or ""))
        cidr = ipaddress.ip_network(str(bootstrap.get("cidr") or ""), strict=False)
    except ValueError as exc:
        raise ValueError("服务端返回的虚拟 IP 无效") from exc
    if ip not in cidr or not ip.is_private:
        raise ValueError("虚拟 IP 不在组网私有网段内")
    listen_port = int(bootstrap.get("listen_port") or DEFAULT_LISTEN_PORT)
    if not 1 <= listen_port <= 65535:
        raise ValueError("监听端口无效")
    instance_name = re.sub(r"[^A-Za-z0-9_.-]", "-", str(bootstrap.get("instance_name") or "nexhub"))[:32] or "nexhub"
    hostname = re.sub(r"[^A-Za-z0-9_.-]", "-", str(bootstrap.get("hostname") or socket.gethostname()))[:32] or "nexhub-pc"
    peers: list[str] = []
    for raw in bootstrap.get("peers") or []:
        try:
            peer = validate_peer(str(raw))
        except ValueError:
            continue
        if peer not in peers:
            peers.append(peer)
    lan = validate_lan_cidr(local_cidr)
    lines = [
        f"instance_name = {_toml_string(instance_name)}",
        f"hostname = {_toml_string(hostname)}",
        f"ipv4 = {_toml_string(f'{ip}/{cidr.prefixlen}')}",
        "listeners = ["
        + _toml_string(f"udp://0.0.0.0:{listen_port}") + ", "
        + _toml_string(f"tcp://0.0.0.0:{listen_port}") + "]",
        "",
        "[network_identity]",
        f"network_name = {_toml_string(network_name)}",
        f"network_secret = {_toml_string(secret)}",
        "",
    ]
    for peer in peers:
        lines.extend(["[[peer]]", f"uri = {_toml_string(peer)}", ""])
    if lan:
        lines.extend(["[[proxy_network]]", f"cidr = {_toml_string(lan)}", ""])
    return "\n".join(lines).rstrip() + "\n"


def config_filename(network_id: int) -> str:
    return f"mesh-{int(network_id)}.toml"


def validate_configs(configs: list[dict[str, str]]) -> list[tuple[str, str]]:
    result: list[tuple[str, str]] = []
    seen: set[str] = set()
    for item in configs:
        name = str(item.get("name") or "")
        content = str(item.get("content") or "")
        if not _SAFE_NAME.match(name) or not name.endswith(".toml") or name in seen:
            raise ValueError("配置文件名无效")
        if len(content.encode("utf-8")) > 64 * 1024:
            raise ValueError("配置文件过大")
        seen.add(name)
        result.append((name, content))
    return result


# ---------------------------------------------------------------------- Windows 服务
def _run(args: list[str], timeout: int = 30) -> subprocess.CompletedProcess:
    return subprocess.run(
        args, capture_output=True, text=True, encoding="utf-8", errors="replace",
        timeout=timeout, creationflags=CREATE_NO_WINDOW if os.name == "nt" else 0,
    )


def _sc(*args: str, timeout: int = 20) -> subprocess.CompletedProcess:
    return _run(["sc.exe", *args], timeout=timeout)


def service_state() -> str:
    if os.name != "nt":
        return "UNSUPPORTED"
    try:
        result = _sc("query", SERVICE_NAME)
    except (OSError, subprocess.SubprocessError):
        return "UNKNOWN"
    if result.returncode != 0:
        return "NOT_INSTALLED"
    text = result.stdout + "\n" + result.stderr
    match = re.search(r":\s*(\d+)\s+(STOPPED|START_PENDING|STOP_PENDING|RUNNING|CONTINUE_PENDING|PAUSE_PENDING|PAUSED)\b", text)
    if match:
        return match.group(2)
    return "UNKNOWN"


def _wait_state(targets: tuple[str, ...], timeout: float = 12.0) -> str:
    deadline = time.monotonic() + timeout
    state = service_state()
    while state not in targets and time.monotonic() < deadline:
        time.sleep(0.4)
        state = service_state()
    return state


def _stop_service() -> str:
    state = service_state()
    if state in ("NOT_INSTALLED", "UNSUPPORTED"):
        return state
    if state in ("RUNNING", "START_PENDING", "PAUSE_PENDING"):
        _sc("stop", SERVICE_NAME)
        state = _wait_state(("STOPPED", "NOT_INSTALLED"))
    elif state == "STOP_PENDING":
        state = _wait_state(("STOPPED", "NOT_INSTALLED"))
    return state


def _start_service() -> str:
    if service_state() in ("NOT_INSTALLED", "UNSUPPORTED"):
        return service_state()
    _sc("start", SERVICE_NAME)
    return _wait_state(("RUNNING",))


def _service_exists() -> bool:
    return service_state() != "NOT_INSTALLED"


def _file_sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(256 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _files_identical(src: Path, dst: Path) -> bool:
    try:
        if not dst.is_file() or src.stat().st_size != dst.stat().st_size:
            return False
        return _file_sha256(src) == _file_sha256(dst)
    except OSError:
        return False


def _copy_file_with_retry(src: Path, dst: Path, retries: int = 6, delay: float = 0.35) -> None:
    if _files_identical(src, dst):
        return
    last_exc: OSError | None = None
    for attempt in range(retries):
        try:
            shutil.copy2(src, dst)
            return
        except OSError as exc:
            last_exc = exc
            if getattr(exc, "winerror", None) not in (5, 32) or attempt + 1 >= retries:
                raise
            time.sleep(delay)
    if last_exc is not None:
        raise last_exc


def _copy_bundle() -> None:
    if not has_bundle():
        raise RuntimeError("当前客户端缺少内置 EasyTier 组件，请升级客户端")
    source = bundle_dir()
    target = install_dir()
    target.mkdir(parents=True, exist_ok=True)
    # 不复制官方 Web 控制台，只部署必要的内核/CLI/驱动与许可证；内容一致时跳过覆盖，避免触发 WinError 32
    for name in (
        "easytier-core.exe", "easytier-cli.exe", "wintun.dll",
        "WinDivert64.sys", "Packet.dll", "LICENSE-EasyTier.txt",
    ):
        item = source / name
        if item.is_file():
            _copy_file_with_retry(item, target / name)
    extra = source / "THIRD_PARTY_NOTICES.txt"
    if extra.is_file():
        _copy_file_with_retry(extra, target / extra.name)


def _restrict_directory(path: Path) -> None:
    """尽力收紧包含密钥的配置目录 ACL（SYSTEM/Administrators 完全控制）。"""
    if os.name != "nt":
        return
    try:
        _run([
            "icacls.exe", str(path), "/inheritance:r",
            "/grant:r", "*S-1-5-18:(OI)(CI)F", "*S-1-5-32-544:(OI)(CI)F",
        ])
    except (OSError, subprocess.SubprocessError) as exc:
        log.warning("收紧 EasyTier 目录 ACL 失败：%s", exc)


def _install_service(rpc_port: int, reinstall: bool = False) -> None:
    if not cli_exe().is_file() or not core_exe().is_file():
        raise RuntimeError("EasyTier 内核未部署")
    if reinstall and _service_exists():
        _stop_service()
        _run([str(cli_exe()), "service", "--name", SERVICE_NAME, "uninstall"])
    if _service_exists():
        return
    config_dir().mkdir(parents=True, exist_ok=True)
    log_dir().mkdir(parents=True, exist_ok=True)
    args = [
        str(cli_exe()), "service", "--name", SERVICE_NAME, "install",
        "--display-name", "NexHub EasyTier 组网",
        "--description", "NexHub 内置 EasyTier 组网服务",
        "--service-work-dir", str(install_dir()),
        "--core-path", str(core_exe()),
        "--",
        "--config-dir", str(config_dir()),
        "--rpc-portal", f"127.0.0.1:{rpc_port}",
        "--file-log-level", "info",
        "--file-log-dir", str(log_dir()),
    ]
    result = _run(args, timeout=45)
    if result.returncode != 0 or not _service_exists():
        detail = (result.stderr or result.stdout or "").strip()[:500]
        raise RuntimeError(f"注册 EasyTier 服务失败：{detail or '未知错误'}")


def _write_configs(configs: list[tuple[str, str]]) -> None:
    target = config_dir()
    target.mkdir(parents=True, exist_ok=True)
    wanted = {name for name, _ in configs}
    for name, content in configs:
        temp = target / f".{name}.tmp"
        temp.write_text(content, encoding="utf-8", newline="\n")
        os.replace(temp, target / name)
    for old in target.glob("mesh-*.toml"):
        if old.name not in wanted:
            try:
                old.unlink()
            except OSError:
                pass


def install_component(rpc_port: int = DEFAULT_RPC_PORT, reinstall: bool = False) -> dict[str, Any]:
    """管理员 helper 使用：部署二进制并注册服务（不改变现有配置）。"""
    _stop_service()
    _copy_bundle()
    config_dir().mkdir(parents=True, exist_ok=True)
    log_dir().mkdir(parents=True, exist_ok=True)
    _restrict_directory(component_data_dir())
    _install_service(rpc_port, reinstall=reinstall)
    state = service_state()
    configs = list(config_dir().glob("mesh-*.toml"))
    if configs and state == "STOPPED":
        state = _start_service()
    return {"installed": True, "service_state": state, "config_count": len(configs)}


def sync_configs(configs: list[dict[str, str]], rpc_port: int = DEFAULT_RPC_PORT) -> dict[str, Any]:
    """管理员 helper 使用：先停服务再更新二进制与配置，避免覆盖运行中的 exe/dll 触发 WinError 32。"""
    validated = validate_configs(configs)
    _stop_service()
    _copy_bundle()
    config_dir().mkdir(parents=True, exist_ok=True)
    log_dir().mkdir(parents=True, exist_ok=True)
    _restrict_directory(component_data_dir())
    _install_service(rpc_port)
    _write_configs(validated)
    state = "STOPPED"
    if validated:
        state = _start_service()
        if state != "RUNNING":
            raise RuntimeError(f"EasyTier 服务未能启动（状态：{state}），请检查网卡/驱动是否被安全软件拦截")
    return {"service_state": state, "config_count": len(validated)}


def uninstall_component() -> dict[str, Any]:
    """管理员 helper 使用：停止并注销服务，删除安装与数据目录。"""
    error = ""
    try:
        if cli_exe().is_file() and _service_exists():
            _stop_service()
            result = _run([str(cli_exe()), "service", "--name", SERVICE_NAME, "uninstall"], timeout=30)
            if result.returncode != 0 and _service_exists():
                error = (result.stderr or result.stdout or "卸载服务失败").strip()[:400]
    except Exception as exc:  # noqa: BLE001
        error = str(exc)
    if _service_exists():
        raise RuntimeError(error or "EasyTier 服务仍在运行，无法卸载")
    shutil.rmtree(install_dir(), ignore_errors=True)
    shutil.rmtree(component_data_dir(), ignore_errors=True)
    return {"installed": False, "service_state": "NOT_INSTALLED"}


# ---------------------------------------------------------------------- 状态与 UAC
def component_status() -> dict[str, Any]:
    installed = core_exe().is_file() and cli_exe().is_file()
    state = service_state() if os.name == "nt" else "UNSUPPORTED"
    return {
        "bundle_available": has_bundle(),
        "installed": installed,
        "service_state": state,
        "running": state == "RUNNING",
        "version": EASYTIER_VERSION,
        "install_dir": str(install_dir()),
        "rpc_port": load_state().get("rpc_port", DEFAULT_RPC_PORT),
        "admin": bool(is_admin()),
        "is_windows": os.name == "nt",
    }


def parse_byte_size(value: Any) -> int:
    """将 EasyTier CLI 的字节字符串（如 '6.54 kB' / '1.2 MB' / '0 B'）转为字节整数。"""
    if isinstance(value, (int, float)):
        return max(0, int(value))
    text = str(value or "").strip()
    if not text or text == "-":
        return 0
    match = re.match(r"^([0-9]+(?:\.[0-9]+)?)\s*([a-zA-Z]*)$", text)
    if not match:
        return 0
    num = float(match.group(1))
    unit = match.group(2).lower()
    scale = {
        "": 1,
        "b": 1,
        "kb": 1024,
        "kib": 1024,
        "mb": 1024**2,
        "mib": 1024**2,
        "gb": 1024**3,
        "gib": 1024**3,
        "tb": 1024**4,
        "tib": 1024**4,
    }.get(unit, 1)
    return max(0, int(num * scale))


def virtual_nic_counters() -> tuple[int, int, str]:
    """读取 EasyTier 虚拟网卡（et_*）的实时收发字节数，无开销且精确到字节。"""
    try:
        import psutil
    except Exception:  # noqa: BLE001
        return 0, 0, ""
    try:
        counters = psutil.net_io_counters(pernic=True)
    except Exception:  # noqa: BLE001
        return 0, 0, ""
    tx_total = 0
    rx_total = 0
    names: list[str] = []
    for name, io in counters.items():
        low = name.lower()
        if low.startswith("et_") or "easytier" in low:
            tx_total += int(getattr(io, "bytes_sent", 0) or 0)
            rx_total += int(getattr(io, "bytes_recv", 0) or 0)
            names.append(name)
    return tx_total, rx_total, ", ".join(names)


def runtime_telemetry(rpc_port: int | None = None) -> dict[str, Any]:
    """聚合本机 EasyTier 实时链路状态与收发流量（供组网页顶部流量监控使用）。"""
    nic_tx, nic_rx, nic_name = virtual_nic_counters()
    info: dict[str, Any] = {
        "ok": False,
        "nic": nic_name,
        "local_ip": "",
        "nat_type": "",
        "tx_bytes": nic_tx,
        "rx_bytes": nic_rx,
        "p2p_count": 0,
        "relay_count": 0,
        "peer_count": 0,
        "min_lat_ms": None,
        "link_mode": "idle",
        "peers_by_ip": {},
    }
    target = cli_exe()
    if not target.is_file() or os.name != "nt":
        return info
    port = int(rpc_port or load_state().get("rpc_port") or DEFAULT_RPC_PORT)
    try:
        result = _run(
            [str(target), "--rpc-portal", f"127.0.0.1:{port}", "--output", "json", "peer"],
            timeout=4,
        )
    except (OSError, subprocess.SubprocessError):
        return info
    if result.returncode != 0:
        return info
    try:
        payload = json.loads(result.stdout)
    except ValueError:
        return info
    items = payload if isinstance(payload, list) else _find_peer_dicts(payload)
    cli_tx = 0
    cli_rx = 0
    lats: list[float] = []
    member_p2p = 0
    member_relay = 0
    for item in items:
        if not isinstance(item, dict):
            continue
        cost = str(item.get("cost") or "").strip().lower()
        ipv4 = str(item.get("ipv4") or "").strip()
        if cost == "local":
            if ipv4:
                info["local_ip"] = ipv4
            info["nat_type"] = str(item.get("nat_type") or "")
            continue
        cli_tx += parse_byte_size(item.get("tx_bytes"))
        cli_rx += parse_byte_size(item.get("rx_bytes"))
        peer_lat: float | None = None
        try:
            lat = float(str(item.get("lat_ms") or "").strip())
            if lat > 0:
                peer_lat = round(lat, 1)
                lats.append(lat)
        except ValueError:
            pass
        if not ipv4:
            # 公共/中继节点无业务虚拟 IP
            continue
        info["peer_count"] += 1
        peer_mode = "p2p" if "p2p" in cost else ("relay" if "relay" in cost else "online")
        if peer_mode == "p2p":
            member_p2p += 1
        elif peer_mode == "relay":
            member_relay += 1
        info["peers_by_ip"][ipv4.split("/")[0]] = {
            "mode": peer_mode,
            "lat_ms": peer_lat,
        }
    info["ok"] = True
    info["p2p_count"] = member_p2p
    info["relay_count"] = member_relay
    if nic_tx == 0 and nic_rx == 0:
        info["tx_bytes"] = cli_tx
        info["rx_bytes"] = cli_rx
    if lats:
        info["min_lat_ms"] = round(min(lats), 1)
    if member_p2p > 0:
        info["link_mode"] = "p2p"
    elif member_relay > 0:
        info["link_mode"] = "relay"
    elif lats:
        info["link_mode"] = "standby"
    return info


def runtime_peers(rpc_port: int | None = None) -> dict[str, Any]:
    """尽力读取 EasyTier RPC 中的节点信息；失败时返回空列表，不影响配置操作。"""
    target = cli_exe()
    if not target.is_file() or os.name != "nt":
        return {"ok": False, "peers": [], "error": "EasyTier CLI 未部署"}
    port = int(rpc_port or load_state().get("rpc_port") or DEFAULT_RPC_PORT)
    try:
        result = _run([str(target), "--rpc-portal", f"127.0.0.1:{port}", "--output", "json", "peer", "list"], timeout=5)
    except (OSError, subprocess.SubprocessError) as exc:
        return {"ok": False, "peers": [], "error": str(exc)}
    if result.returncode != 0:
        return {"ok": False, "peers": [], "error": "EasyTier 服务尚未就绪"}
    try:
        payload = json.loads(result.stdout)
    except ValueError:
        return {"ok": False, "peers": [], "error": "无法解析节点状态"}
    peers: list[dict[str, Any]] = []
    for item in _find_peer_dicts(payload):
        ip = str(item.get("ipv4") or item.get("ip") or "").strip()
        if ip:
            peers.append({
                "ip": ip,
                "hostname": str(item.get("hostname") or ""),
                "latency": item.get("lat_ms") or item.get("latency") or item.get("latency_ms") or "",
                "tunnel": item.get("tunnel_proto") or item.get("tunnel") or "",
                "cost": item.get("cost") or "",
            })
    return {"ok": True, "peers": peers, "error": ""}


def _find_peer_dicts(payload: Any) -> list[dict[str, Any]]:
    found: list[dict[str, Any]] = []

    def walk(value: Any) -> None:
        if isinstance(value, dict):
            if ("ipv4" in value or "ip" in value) and ("hostname" in value or "cost" in value or "tunnel_proto" in value):
                found.append(value)
            for child in value.values():
                walk(child)
        elif isinstance(value, list):
            for child in value:
                walk(child)

    walk(payload)
    return found


def _current_user_sid() -> str:
    try:
        result = _run(["whoami.exe", "/user", "/fo", "csv", "/nh"], timeout=10)
        if result.returncode == 0 and result.stdout.strip():
            import csv
            row = next(csv.reader([result.stdout.strip()]), [])
            if row and row[-1].strip().startswith("S-1-"):
                return row[-1].strip()
    except (OSError, ValueError, StopIteration):
        pass
    return ""


def _allow_exchange(path: Path) -> None:
    if os.name != "nt":
        return
    grants = ["*S-1-5-32-544:(OI)(CI)F", "*S-1-5-18:(OI)(CI)F"]
    sid = _current_user_sid()
    if sid:
        grants.insert(0, f"*{sid}:(OI)(CI)F")
    try:
        _run(["icacls.exe", str(path), "/inheritance:r", "/grant:r", *grants], timeout=15)
    except (OSError, subprocess.SubprocessError) as exc:
        log.warning("设置 EasyTier UAC 交换目录权限失败：%s", exc)


def _launch_elevated(request_path: Path, timeout: int = 240_000) -> None:
    if os.name != "nt":
        raise RuntimeError("EasyTier 服务管理仅支持 Windows")
    if getattr(sys, "frozen", False):
        parameters = f'--et-admin --request "{request_path}"'
    else:
        parameters = f'"{CLIENT_ROOT / "main.py"}" --et-admin --request "{request_path}"'
    shell32 = ctypes.WinDLL("shell32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    shell32.ShellExecuteExW.argtypes = [ctypes.POINTER(_SHELLEXECUTEINFOW)]
    shell32.ShellExecuteExW.restype = wintypes.BOOL
    kernel32.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
    kernel32.WaitForSingleObject.restype = wintypes.DWORD
    kernel32.GetExitCodeProcess.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
    kernel32.GetExitCodeProcess.restype = wintypes.BOOL
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    kernel32.CloseHandle.restype = wintypes.BOOL
    info = _SHELLEXECUTEINFOW()
    info.cbSize = ctypes.sizeof(info)
    info.fMask = SEE_MASK_NOCLOSEPROCESS | SEE_MASK_FLAG_NO_UI
    info.lpVerb = "runas"
    info.lpFile = str(sys.executable)
    info.lpParameters = parameters
    info.lpDirectory = str(CLIENT_ROOT)
    info.nShow = 0
    if not shell32.ShellExecuteExW(ctypes.byref(info)):
        code = ctypes.get_last_error()
        if code == ERROR_CANCELLED:
            raise PermissionError("已取消管理员授权，EasyTier 操作已终止")
        raise RuntimeError(f"无法启动管理员授权进程（错误 {code}）")
    if not info.hProcess:
        raise RuntimeError("管理员授权进程未启动")
    try:
        wait = kernel32.WaitForSingleObject(info.hProcess, timeout)
        if wait == 0x00000102:
            raise TimeoutError("EasyTier 管理员操作超时")
        exit_code = wintypes.DWORD()
        kernel32.GetExitCodeProcess(info.hProcess, ctypes.byref(exit_code))
        if exit_code.value != 0:
            log.warning("EasyTier 管理员 helper 退出码：%s", exit_code.value)
    finally:
        kernel32.CloseHandle(info.hProcess)


def _elevated(action: str, payload: dict[str, Any]) -> Any:
    temp_dir = Path(tempfile.mkdtemp(prefix="nexhub-easytier-elevated-"))
    _allow_exchange(temp_dir)
    request_path = temp_dir / "request.json"
    response_path = temp_dir / "response.json"
    request = dict(payload)
    request.update(action=action, response=str(response_path), rpc_port=int(payload.get("rpc_port") or DEFAULT_RPC_PORT))
    request_path.write_text(json.dumps(request, ensure_ascii=False), encoding="utf-8")
    try:
        _launch_elevated(request_path)
        if not response_path.is_file():
            raise RuntimeError("管理员进程未返回结果，操作可能被取消")
        result = json.loads(response_path.read_text(encoding="utf-8"))
        if not result.get("ok"):
            raise RuntimeError(result.get("error") or "EasyTier 管理员操作失败")
        return result.get("data")
    finally:
        shutil.rmtree(temp_dir, ignore_errors=True)


# ---------------------------------------------------------------------- 页面门面
class MeshManager:
    """供组网页面使用：服务端控制面 + 本机 EasyTier 服务。"""

    def __init__(self, config, api: ApiClient):
        self.config = config
        self.api = api
        self._stop_event = threading.Event()
        self._heartbeat_thread: threading.Thread | None = None

    # ------------------------------------------------------------------ 后台心跳
    def start(self) -> None:
        if self.config.demo_mode:
            return
        if self._heartbeat_thread is not None and self._heartbeat_thread.is_alive():
            return
        self._stop_event.clear()
        self._heartbeat_thread = threading.Thread(
            target=self._heartbeat_loop,
            name="nexhub-mesh-heartbeat",
            daemon=True,
        )
        self._heartbeat_thread.start()

    def stop(self) -> None:
        self._stop_event.set()
        thread = self._heartbeat_thread
        if thread is not None and thread.is_alive():
            thread.join(timeout=2)
        self._heartbeat_thread = None

    def _heartbeat_loop(self) -> None:
        while not self._stop_event.is_set():
            self.heartbeat()
            self._stop_event.wait(30)

    def status(self) -> dict[str, Any]:
        return component_status()

    def _ensure_identity(self) -> tuple[str, str]:
        changed = False
        if not self.config.device_id:
            self.config.device_id = uuid.uuid4().hex
            changed = True
        if not self.config.device_name:
            self.config.device_name = socket.gethostname() or "Windows PC"
            changed = True
        if changed:
            self.config.save()
        return self.config.device_id, self.config.device_name

    @property
    def device_id(self) -> str:
        return self._ensure_identity()[0]

    def feature_available(self) -> bool:
        if self.config.demo_mode:
            return False
        try:
            payload = self.api.health()
        except ApiError:
            return True
        features = payload.get("features") if isinstance(payload, dict) else None
        if not isinstance(features, list):
            return True
        return "mesh" in features

    def list_networks(self) -> dict[str, Any]:
        if self.config.demo_mode:
            return {"enabled": False, "relay_peers": [], "items": []}
        data = self.api.mesh_list_networks()
        state = load_state()
        for item in data.get("items", []):
            item["local_connected"] = str(item["id"]) in state.get("connected", {})
            item["lan_cidr"] = str(state.get("lan_cidrs", {}).get(str(item["id"]), ""))
        return data

    def create_network(self, name: str) -> dict[str, Any]:
        device_id, device_name = self._ensure_identity()
        return self.api.mesh_create_network(name, device_id, device_name)

    def accept_invite(self, code: str) -> dict[str, Any]:
        device_id, device_name = self._ensure_identity()
        return self.api.mesh_accept_invite(code, device_id, device_name)

    def create_invite(self, network_id: int, expires_hours: int = 24, max_uses: int = 1) -> dict[str, Any]:
        return self.api.mesh_create_invite(network_id, expires_hours, max_uses)

    def list_invites(self, network_id: int) -> dict[str, Any]:
        return self.api.mesh_list_invites(network_id)

    def revoke_invite(self, invite_id: int) -> dict[str, Any]:
        return self.api.mesh_revoke_invite(invite_id)

    def rename_member(self, network_id: int, member_id: int, name: str) -> dict[str, Any]:
        return self.api.mesh_update_member(network_id, member_id, {"device_name": name})

    def set_member_enabled(self, network_id: int, member_id: int, enabled: bool) -> dict[str, Any]:
        return self.api.mesh_update_member(network_id, member_id, {"enabled": bool(enabled)})

    def remove_member(self, network_id: int, member_id: int) -> dict[str, Any]:
        return self.api.mesh_remove_member(network_id, member_id)

    def rotate_secret(self, network_id: int) -> dict[str, Any]:
        result = self.api.mesh_rotate_secret(network_id)
        return result

    def delete_network(self, network_id: int) -> dict[str, Any]:
        result = self.api.mesh_delete_network(network_id)
        state = load_state()
        state["connected"].pop(str(network_id), None)
        state["lan_cidrs"].pop(str(network_id), None)
        save_state(state)
        try:
            self.resync()
        except Exception as exc:  # noqa: BLE001
            log.warning("删除组网后同步本机配置失败：%s", exc)
        return result

    def leave_network(self, network_id: int) -> dict[str, Any]:
        result = self.api.mesh_leave_network(network_id, self.device_id)
        state = load_state()
        state["connected"].pop(str(network_id), None)
        state["lan_cidrs"].pop(str(network_id), None)
        save_state(state)
        try:
            self.resync()
        except Exception as exc:  # noqa: BLE001
            log.warning("退出组网后同步本机配置失败：%s", exc)
        return result

    def heartbeat(self) -> None:
        if self.config.demo_mode:
            return
        state = load_state()
        for key in state.get("connected", {}):
            try:
                self.api.mesh_heartbeat(int(key), self.device_id)
            except (ApiError, ValueError):
                pass

    def _collect_configs(self, state: dict[str, Any]) -> tuple[list[dict[str, str]], dict[str, Any], int]:
        configs: list[dict[str, str]] = []
        rpc_port = int(state.get("rpc_port") or DEFAULT_RPC_PORT)
        connected = state.get("connected", {})
        for key in list(connected.keys()):
            try:
                network_id = int(key)
            except (TypeError, ValueError):
                connected.pop(key, None)
                continue
            try:
                data = self.api.mesh_bootstrap(network_id, self.device_id)
            except ApiError as exc:
                if exc.status_code in (403, 404):
                    connected.pop(key, None)
                    continue
                raise
            boot = data["bootstrap"]
            rpc_port = int(boot.get("rpc_port") or rpc_port)
            local_cidr = str(state.get("lan_cidrs", {}).get(key) or "")
            content = generate_config(boot, local_cidr)
            configs.append({"name": config_filename(network_id), "content": content})
            connected[key] = {
                "name": str(data["network"].get("name") or ""),
                "network_name": boot.get("network_name", ""),
                "virtual_ip": boot.get("virtual_ip", ""),
                "secret_version": boot.get("secret_version", 1),
            }
        state["rpc_port"] = rpc_port
        return configs, state, rpc_port

    def _sync(self, configs: list[dict[str, str]], rpc_port: int) -> dict[str, Any]:
        if not configs:
            # 没有活动组网时仅停止服务，避免 core 因空配置反复退出
            if is_admin():
                # 同时清掉旧配置，防止服务被系统重新拉起时使用过期组网配置
                _write_configs([])
                _stop_service()
                return {"service_state": service_state(), "config_count": 0}
        if is_admin():
            return sync_configs(configs, rpc_port)
        if os.name != "nt":
            raise RuntimeError("组网服务仅支持 Windows")
        return _elevated("sync_configs", {"configs": configs, "rpc_port": rpc_port})

    def connect(self, network_id: int, local_cidr: str = "") -> dict[str, Any]:
        """启用（或更新）一个组网的本地连接；多个已启用网络会同时运行。"""
        lan = validate_lan_cidr(local_cidr)
        key = str(int(network_id))
        state = load_state()
        state["connected"][key] = state["connected"].get(key) or {"name": ""}
        if lan:
            state["lan_cidrs"][key] = lan
        else:
            state["lan_cidrs"].pop(key, None)
        configs, state, rpc_port = self._collect_configs(state)
        result = self._sync(configs, rpc_port)
        save_state(state)
        return result

    def disconnect(self, network_id: int) -> dict[str, Any]:
        key = str(int(network_id))
        state = load_state()
        state["connected"].pop(key, None)
        configs, state, rpc_port = self._collect_configs(state)
        result = self._sync(configs, rpc_port)
        save_state(state)
        return result

    def resync(self) -> dict[str, Any]:
        """重新获取所有已启用组网的最新密钥并重启服务。"""
        state = load_state()
        configs, state, rpc_port = self._collect_configs(state)
        result = self._sync(configs, rpc_port)
        save_state(state)
        return result

    def install(self) -> dict[str, Any]:
        if is_admin():
            return install_component(load_state().get("rpc_port", DEFAULT_RPC_PORT))
        return _elevated("install", {"rpc_port": int(load_state().get("rpc_port") or DEFAULT_RPC_PORT)})

    def uninstall(self) -> dict[str, Any]:
        result = _elevated("uninstall", {}) if not is_admin() else uninstall_component()
        state = load_state()
        state["connected"] = {}
        save_state(state)
        return result
