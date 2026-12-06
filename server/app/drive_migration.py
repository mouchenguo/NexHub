"""把现有 OSS 共享文件复制到发布者网盘的一次性迁移。"""
from __future__ import annotations

import threading

from . import db
from .common import (
    global_oss_used,
    human_size,
    normalize_rel_path,
    quota_bytes,
    user_oss_used,
)
from .drive_service import drive_prefix
from .oss_service import oss_service

MIGRATION_SETTING = "drive_oss_share_copy_v1_done"
MIGRATION_FAILED_SETTING = "drive_oss_share_copy_v1_failures"
_MIGRATION_LOCK = threading.Lock()


def _target_drive_path(owner_id: int, share_id: int, relative_path: str) -> str:
    relative = normalize_rel_path(relative_path)
    base = f"shared/{int(share_id)}/{relative}"
    candidate = base
    suffix = 2
    while True:
        expected_key = oss_service.object_key(
            drive_prefix(owner_id),
            candidate,
        )
        existing = db.query_one(
            "SELECT object_key FROM drive_files WHERE owner_id = ? AND rel_path = ?",
            (int(owner_id), candidate),
        )
        if not existing or existing["object_key"] == expected_key:
            return candidate
        candidate = f"shared/{int(share_id)}-{suffix}/{relative}"
        suffix += 1


def _register_drive_copy(
    owner_id: int,
    relative_path: str,
    object_key: str,
    size: int,
    created_at: str,
) -> None:
    name = relative_path.rsplit("/", 1)[-1]
    db.execute(
        "INSERT INTO drive_files(owner_id, name, rel_path, object_key, size, created_at) "
        "VALUES(?, ?, ?, ?, ?, ?) "
        "ON CONFLICT(owner_id, rel_path) DO UPDATE SET "
        "name = excluded.name, object_key = excluded.object_key, size = excluded.size",
        (
            int(owner_id),
            name,
            relative_path,
            object_key,
            int(size),
            created_at,
        ),
    )


def migrate_oss_shares_to_drive(*, force: bool = False) -> dict[str, int | bool]:
    """将现有有效 OSS 共享的每个文件实际复制到发布者网盘。

    ``mirror_to_drive=1`` 的共享已经直接使用网盘对象，无需复制。迁移按
    ``shared/<共享ID>/<原路径>`` 分组，目标对象已存在时只补登记数据库。
    """
    if not force and db.get_setting(MIGRATION_SETTING) == "1":
        return {
            "skipped": True,
            "shares_seen": 0,
            "objects_seen": 0,
            "copied_files": 0,
            "already_present": 0,
            "failed_files": 0,
        }

    with _MIGRATION_LOCK:
        if not force and db.get_setting(MIGRATION_SETTING) == "1":
            return {
                "skipped": True,
                "shares_seen": 0,
                "objects_seen": 0,
                "copied_files": 0,
                "already_present": 0,
                "failed_files": 0,
            }

        rows = db.query_all(
            "SELECT s.id AS share_id, s.owner_id, s.created_at AS share_created_at, "
            "o.object_key, o.relative_path "
            "FROM shares s JOIN oss_objects o ON o.share_id = s.id "
            "WHERE s.storage_type = 'oss' AND s.status = 'active' "
            "AND COALESCE(s.mirror_to_drive, 0) = 0 "
            "ORDER BY s.id, o.relative_path"
        )
        db.log_event(
            "info",
            "oss",
            f"开始将现有 OSS 共享复制到用户网盘：{len(rows)} 个文件",
        )

        copied_files = 0
        already_present = 0
        failed_files = 0
        copied_bytes = 0
        share_ids: set[int] = set()
        for row in rows:
            owner_id = int(row["owner_id"])
            share_id = int(row["share_id"])
            share_ids.add(share_id)
            source_key = str(row["object_key"])
            try:
                relative_path = _target_drive_path(
                    owner_id,
                    share_id,
                    str(row["relative_path"]),
                )
                target_key = oss_service.object_key(
                    drive_prefix(owner_id),
                    relative_path,
                )
                source_size = oss_service.object_size(source_key)
                if source_size is None:
                    raise FileNotFoundError("OSS 共享源文件不存在")
                existed = oss_service.object_size(target_key) == source_size
                if not existed:
                    user_remaining = max(
                        0, quota_bytes(owner_id) - user_oss_used(owner_id)
                    )
                    global_remaining = max(
                        0, quota_bytes() - global_oss_used(active_only=True)
                    )
                    if source_size > min(user_remaining, global_remaining):
                        raise OSError(
                            "网盘配额不足，未复制："
                            f"需要 {human_size(source_size)}，"
                            f"用户剩余 {human_size(user_remaining)}，"
                            f"全站剩余 {human_size(global_remaining)}"
                        )
                size = oss_service.copy_object(source_key, target_key)
                _register_drive_copy(
                    owner_id,
                    relative_path,
                    target_key,
                    size,
                    str(row["share_created_at"]),
                )
                if existed:
                    already_present += 1
                else:
                    copied_files += 1
                    copied_bytes += size
            except Exception as exc:  # noqa: BLE001
                failed_files += 1
                db.log_event(
                    "error",
                    "oss",
                    f"OSS 共享复制到网盘失败（share={share_id}，"
                    f"{row['relative_path']}）：{exc}",
                    user_id=owner_id,
                )

        result: dict[str, int | bool] = {
            "skipped": False,
            "shares_seen": len(share_ids),
            "objects_seen": len(rows),
            "copied_files": copied_files,
            "already_present": already_present,
            "failed_files": failed_files,
        }
        if failed_files:
            db.set_setting(MIGRATION_SETTING, "1")
            db.set_setting(MIGRATION_FAILED_SETTING, str(failed_files))
            db.log_event(
                "warning",
                "oss",
                f"OSS 共享复制到网盘未全部完成：成功 {copied_files} 个，"
                f"已存在 {already_present} 个，失败 {failed_files} 个；"
                "本次迁移已记录，不会在每次重启时无限重试，可手动强制重试",
            )
        else:
            db.set_setting(MIGRATION_SETTING, "1")
            db.set_setting(MIGRATION_FAILED_SETTING, "0")
            db.log_event(
                "info",
                "oss",
                f"OSS 共享复制到网盘完成：{len(share_ids)} 个共享，"
                f"{copied_files} 个文件（{human_size(copied_bytes)}），"
                f"{already_present} 个已存在",
            )
        return result
