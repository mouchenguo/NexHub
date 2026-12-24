"""管理员权限下的 EasyTier 服务操作 helper。

NexHub 以 ``--et-admin --request <request_file>`` 启动本模块，完成组件部署、配置
同步或卸载后把结果写入 request 中指定的 response 文件。普通用户不需要手动
调用这个模块。请求文件里带有组网密钥，交换目录只授权给当前用户、管理员和
SYSTEM。
"""
from __future__ import annotations

import json
import logging
import os
from pathlib import Path
from typing import Any

log = logging.getLogger(__name__)


def _write_response(response: Path, result: dict[str, Any]) -> None:
    response.parent.mkdir(parents=True, exist_ok=True)
    temp = response.with_suffix(response.suffix + ".tmp")
    temp.write_text(json.dumps(result, ensure_ascii=False), encoding="utf-8")
    os.replace(temp, response)


def run_request(request_path: str | Path) -> int:
    """执行一个 elevated 请求并返回进程退出码。"""
    request_file = Path(request_path)
    response: Path | None = None
    result: dict[str, Any]
    try:
        payload = json.loads(request_file.read_text(encoding="utf-8"))
        response = Path(payload["response"])
        if payload.get("install_dir"):
            os.environ["NEXHUB_EASYTIER_DIR"] = str(payload["install_dir"])
        if payload.get("data_dir"):
            os.environ["NEXHUB_EASYTIER_DATA"] = str(payload["data_dir"])
        action = payload.get("action")
        rpc_port = int(payload.get("rpc_port") or 15889)
        if action == "install":
            from .services.easytier_service import install_component

            data = install_component(rpc_port=rpc_port, reinstall=bool(payload.get("repair")))
        elif action == "sync_configs":
            from .services.easytier_service import sync_configs

            data = sync_configs(list(payload.get("configs") or []), rpc_port=rpc_port)
        elif action == "uninstall":
            from .services.easytier_service import uninstall_component

            data = uninstall_component()
        else:
            raise RuntimeError(f"未知的 EasyTier 管理员操作：{action}")
        result = {"ok": True, "data": data}
        code = 0
    except Exception as exc:  # noqa: BLE001
        log.exception("EasyTier 管理员操作失败")
        result = {"ok": False, "error": str(exc)}
        code = 1
    finally:
        # 请求中包含网络密钥，无论成功与否都尽快清理。
        try:
            request_file.unlink(missing_ok=True)
        except OSError:
            pass

    if response is not None:
        try:
            _write_response(response, result)
        except OSError:
            log.exception("写入 EasyTier 管理员操作结果失败")
            return 1
    return code
