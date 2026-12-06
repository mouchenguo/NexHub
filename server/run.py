"""启动 ECS 后端。

    python run.py --host 127.0.0.1 --port 18000
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

SERVER_ROOT = Path(__file__).resolve().parent
if str(SERVER_ROOT) not in sys.path:
    sys.path.insert(0, str(SERVER_ROOT))

import uvicorn  # noqa: E402


def main() -> int:
    parser = argparse.ArgumentParser(description="NexHub ECS 服务端")
    parser.add_argument("--host", default=os.environ.get("NEXHUB_HOST", "127.0.0.1"))
    parser.add_argument("--port", type=int, default=int(os.environ.get("NEXHUB_PORT", "18000")))
    parser.add_argument("--reload", action="store_true", help="开发模式自动重载")
    parser.add_argument(
        "--migrate-oss-to-drive",
        action="store_true",
        help="把现有 OSS 共享文件复制到发布者网盘后退出",
    )
    args = parser.parse_args()
    if args.migrate_oss_to_drive:
        from app import db
        from app.drive_migration import migrate_oss_shares_to_drive
        from app.oss_service import oss_service

        db.init_db()
        oss_service.restore_network()
        result = migrate_oss_shares_to_drive(force=True)
        print(json.dumps(result, ensure_ascii=False))
        return 0 if not result["failed_files"] else 1
    uvicorn.run(
        "app.main:app",
        host=args.host,
        port=args.port,
        reload=args.reload,
        reload_dirs=[str(SERVER_ROOT / "app")] if args.reload else None,
        proxy_headers=True,
        forwarded_allow_ips=os.environ.get(
            "NEXHUB_TRUSTED_PROXY_IPS", "127.0.0.1,::1"
        ),
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
