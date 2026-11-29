"""Create the signed 0.1.8 client/server download manifest."""
from __future__ import annotations

import hashlib
import json
from datetime import date
from pathlib import Path

from release_signing import DEFAULT_KEY, sign_latest

ROOT = Path(__file__).resolve().parents[1]
RELEASE = ROOT / "release"
CLIENT_DIST = ROOT / "client" / "dist"
VERSION = "0.1.8"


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
    legacy = RELEASE / f"NexHub-v{VERSION}.exe"
    portable = RELEASE / f"NexHub-v{VERSION}-win64.zip"
    installer = RELEASE / f"NexHub-Setup-{VERSION}.exe"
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
        "version": VERSION,
        "download_url": legacy.name,
        "page_url": "./",
        "server_download_url": server.name,
        "server_bundle_url": bundle.name,
        "published_at": date(2026, 11, 29).isoformat(),
        "notes": [
            "安全更新：修复跨用户 OSS 清理、上传配额绕过和公开分享 token 写入风险",
            "管理后台与网盘上传新增限流、严格 Cookie、跨站请求检查和会话撤销",
            "更新清单与插件索引新增 Ed25519 签名，客户端安装包校验 SHA-256",
            "服务端升级至 0.1.8；旧版客户端需升级后继续连接",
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
