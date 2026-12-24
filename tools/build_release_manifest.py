"""Create a signed download manifest with independent client/server versions."""
from __future__ import annotations

import argparse
import hashlib
import json
from datetime import date
from pathlib import Path

from release_signing import DEFAULT_KEY, sign_latest

ROOT = Path(__file__).resolve().parents[1]
RELEASE = ROOT / "release"
CLIENT_DIST = ROOT / "client" / "dist"


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest().upper()


def artifact(path: Path) -> dict:
    return {
        "name": path.name,
        "size": path.stat().st_size,
        "sha256": sha256(path),
    }


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--client-version", required=True)
    parser.add_argument("--server-version", required=True)
    parser.add_argument("--published-at", default=date.today().isoformat())
    args = parser.parse_args()
    client_version = args.client_version.strip().lstrip("v")
    server_version = args.server_version.strip().lstrip("v")
    legacy = RELEASE / f"NexHub-v{client_version}.exe"
    portable = RELEASE / f"NexHub-v{client_version}-win64.zip"
    installer = RELEASE / f"NexHub-Setup-{client_version}.exe"
    server = RELEASE / "NexHub-Server-Deploy.zip"
    bundle = RELEASE / "NexHub-Server-Bundle.zip"
    for path in (legacy, portable, installer, server, bundle):
        if not path.is_file():
            raise SystemExit(f"缺少发布产物：{path}")
    legacy_meta = artifact(legacy)
    portable_meta = artifact(portable)
    installer_meta = artifact(installer)
    server_meta = artifact(server)
    payload = {
        "version": client_version,
        "client_version": client_version,
        "server_version": server_version,
        "download_url": legacy.name,
        "page_url": "./",
        "server_download_url": server.name,
        "server_bundle_url": bundle.name,
        "published_at": args.published_at,
        "notes": [
            f"NexHub v{client_version} 修复官方 HTTP 服务器地址：登录、注册和设置里手动填写也会立即规范为 HTTPS，组网页可直接连接",
            "新增「组网」页面：内置 EasyTier 虚拟局域网，支持创建/加入网络、邀请成员、虚拟 IP、局域网共享与远程桌面入口",
            "新增 EasyTier 组网控制面与自建 ECS 中继回退；Windows 组网组件随安装包内置，首次启用时注册独立服务",
            "修复 HTTP 直连与 HTTPS 反向代理下的登录 Cookie、来源校验问题，优化 Nginx 代理头兼容",
        ],
        "sha256": legacy_meta["sha256"],
        "size": legacy_meta["size"],
        "server_sha256": server_meta["sha256"],
        "server_size": server_meta["size"],
        "installer_url": installer.name,
        "installer_sha256": installer_meta["sha256"],
        "installer_size": installer_meta["size"],
        "installer": True,
        "portable_url": portable.name,
        "portable_sha256": portable_meta["sha256"],
        "portable_size": portable_meta["size"],
    }
    target = RELEASE / "latest.json"
    target.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    sign_latest(target, DEFAULT_KEY)
    print(target)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
