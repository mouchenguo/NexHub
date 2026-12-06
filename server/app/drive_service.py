"""个人网盘（OSS）业务：登记文件、删除、从网盘直接创建共享。"""
from __future__ import annotations

import json

from . import db
from .common import drive_used, human_size, normalize_rel_path, share_payload
from .oss_service import oss_service
from .security import generate_token
from .share_ops import cancel_share, fetch_share


def drive_prefix(owner_id: int) -> str:
    """网盘对象的 OSS 前缀，与共享 token 前缀分开，取消共享时不会删掉网盘副本。"""
    return f"drive-{int(owner_id)}"


def drive_file(owner_id: int, file_id: int) -> dict | None:
    return db.query_one(
        "SELECT * FROM drive_files WHERE id = ? AND owner_id = ?",
        (int(file_id), int(owner_id)),
    )


def resolve_drive_share_rows(
    owner_id: int,
    file_ids: list[int],
    folder_paths: list[str],
) -> list[dict]:
    """Resolve selected files and folders into unique drive rows."""
    rows: list[dict] = []
    seen: set[int] = set()
    used_paths: set[str] = set()

    def add_row(raw_row: dict, preferred_path: str) -> None:
        row = dict(raw_row)
        fallback = str(row.get("rel_path") or row.get("name") or "file")
        candidates = [preferred_path, fallback]
        base = fallback
        for suffix in range(2, 10000):
            candidates.append(f"{base} ({suffix})")
        for candidate in candidates:
            try:
                path = normalize_rel_path(candidate)
            except ValueError:
                continue
            if path in used_paths:
                continue
            row["share_path"] = path
            used_paths.add(path)
            rows.append(row)
            return
        raise ValueError("无法为所选文件生成唯一的共享路径")

    for file_id in file_ids:
        row = drive_file(owner_id, int(file_id))
        if row and int(row["id"]) not in seen:
            add_row(row, str(row["name"]))
            seen.add(int(row["id"]))

    all_rows: list[dict] | None = None
    multi_folder = len(folder_paths) > 1
    for raw_folder in folder_paths:
        try:
            folder = normalize_rel_path(raw_folder)
        except ValueError:
            continue
        if all_rows is None:
            all_rows = db.query_all(
                "SELECT * FROM drive_files WHERE owner_id = ? ORDER BY rel_path",
                (int(owner_id),),
            )
        for raw_row in all_rows:
            row = dict(raw_row)
            path = str(row["rel_path"])
            if path != folder and not path.startswith(folder + "/"):
                continue
            if int(row["id"]) in seen:
                continue
            folder_name = folder.rsplit("/", 1)[-1]
            inside = path[len(folder) + 1 :] if path.startswith(folder + "/") else ""
            preferred = (
                f"{folder_name}/{inside}" if multi_folder and inside else
                inside or folder_name
            )
            add_row(row, preferred)
            seen.add(int(row["id"]))
    return rows


def drive_items(owner_id: int) -> list[dict]:
    rows = db.query_all(
        "SELECT * FROM drive_files WHERE owner_id = ? ORDER BY created_at DESC, id DESC",
        (int(owner_id),),
    )
    return [
        {
            "id": int(row["id"]),
            "name": row["name"],
            "path": row["rel_path"],
            "size": int(row["size"] or 0),
            "created_at": row["created_at"],
        }
        for row in rows
    ]


def drive_browser(owner_id: int, folder: str = "") -> dict:
    """按目录组织网页网盘；共享迁移目录在根目录直接显示为共享文件夹。"""
    try:
        current_folder = normalize_rel_path(folder) if folder else ""
    except ValueError:
        current_folder = ""

    share_names = {
        int(row["id"]): str(row["name"] or "")
        for row in db.query_all(
            "SELECT id, name FROM shares WHERE owner_id = ?",
            (int(owner_id),),
        )
    }

    def folder_label(path: str) -> str:
        parts = path.split("/")
        if len(parts) == 2 and parts[0] == "shared":
            try:
                share_id = int(parts[1].split("-", 1)[0])
            except ValueError:
                return f"共享 {parts[1]}"
            return share_names.get(share_id) or f"共享 {share_id}"
        return parts[-1]

    folders: dict[str, dict] = {}
    files: list[dict] = []
    for item in drive_items(owner_id):
        path = str(item["path"])
        if current_folder:
            prefix = current_folder + "/"
            if not path.startswith(prefix):
                continue
            relative = path[len(prefix) :]
        else:
            relative = path

        parts = relative.split("/")
        if current_folder:
            if len(parts) > 1:
                child_path = f"{current_folder}/{parts[0]}"
            else:
                child_path = ""
        elif parts[0] == "shared" and len(parts) > 2:
            child_path = f"shared/{parts[1]}"
            relative = "/".join(parts[2:])
        elif len(parts) > 1:
            child_path = parts[0]
        else:
            child_path = ""

        if child_path:
            summary = folders.setdefault(
                child_path,
                {
                    "path": child_path,
                    "name": folder_label(child_path),
                    "file_count": 0,
                    "size": 0,
                },
            )
            summary["file_count"] += 1
            summary["size"] += int(item["size"] or 0)
            continue

        display_path = relative if not current_folder else relative
        if not current_folder and not display_path:
            display_path = str(item["path"])
        files.append(
            {
                **item,
                "display_path": display_path,
            }
        )

    breadcrumbs = [{"name": "全部文件", "path": ""}]
    if current_folder:
        if current_folder.startswith("shared/"):
            share_parts = current_folder.split("/", 2)
            share_path = "/".join(share_parts[:2])
            breadcrumbs.append(
                {"name": folder_label(share_path), "path": share_path}
            )
            nested = share_parts[2] if len(share_parts) > 2 else ""
            if nested:
                accumulated = share_path
                for part in nested.split("/"):
                    accumulated = f"{accumulated}/{part}"
                    breadcrumbs.append({"name": part, "path": accumulated})
        else:
            accumulated = ""
            for part in current_folder.split("/"):
                accumulated = f"{accumulated}/{part}" if accumulated else part
                breadcrumbs.append({"name": part, "path": accumulated})

    folder_items = sorted(folders.values(), key=lambda item: item["name"].lower())
    file_items = sorted(files, key=lambda item: item["name"].lower())
    return {
        "current_folder": current_folder,
        "breadcrumbs": breadcrumbs,
        "folders": folder_items,
        "files": file_items,
        "item_count": len(folder_items) + len(file_items),
    }


def register_drive_file(owner_id: int, rel_path: str, object_key: str, size: int) -> int:
    """把已上传到 OSS 的对象登记到网盘（不会再次上传）。"""
    relative = normalize_rel_path(rel_path)
    name = relative.rsplit("/", 1)[-1]
    existing = db.query_one(
        "SELECT id, object_key FROM drive_files WHERE owner_id = ? AND rel_path = ?",
        (int(owner_id), relative),
    )
    now = db.utcnow()
    if existing:
        db.execute(
            "UPDATE drive_files SET object_key = ?, size = ?, name = ?, created_at = ? WHERE id = ?",
            (object_key, int(size), name, now, int(existing["id"])),
        )
        old_key = existing["object_key"]
        if old_key and old_key != object_key and not _key_referenced(old_key):
            oss_service.delete_object(old_key)
        return int(existing["id"])
    db.execute(
        "INSERT INTO drive_files(owner_id, name, rel_path, object_key, size, created_at) "
        "VALUES(?, ?, ?, ?, ?, ?)",
        (int(owner_id), name, relative, object_key, int(size), now),
    )
    return 0


def _key_referenced(object_key: str) -> bool:
    share_row = db.query_one(
        "SELECT 1 AS hit FROM oss_objects WHERE object_key = ? LIMIT 1", (object_key,)
    )
    drive_row = db.query_one(
        "SELECT 1 AS hit FROM drive_files WHERE object_key = ? LIMIT 1", (object_key,)
    )
    return bool(share_row or drive_row)


def delete_drive_file(user: dict, file_id: int, ip: str = "") -> None:
    row = drive_file(int(user["id"]), file_id)
    if not row:
        raise KeyError("网盘文件不存在")
    _purge_drive_row(row, actor_id=int(user["id"]), ip=ip, admin_action=False)


def delete_drive_file_by_id(file_id: int, actor_id: int, ip: str = "") -> dict:
    """管理员按文件 ID 删除任意用户的网盘文件。"""
    row = db.query_one("SELECT * FROM drive_files WHERE id = ?", (int(file_id),))
    if not row:
        raise KeyError("网盘文件不存在")
    _purge_drive_row(row, actor_id=int(actor_id), ip=ip, admin_action=True)
    return dict(row)


def _purge_drive_row(
    row: dict, *, actor_id: int, ip: str = "", admin_action: bool = False
) -> None:
    referencing = db.query_all(
        "SELECT s.* FROM shares s JOIN oss_objects o ON o.share_id = s.id "
        "WHERE o.object_key = ?",
        (row["object_key"],),
    )
    for share in referencing:
        if share.get("status") == "active":
            cancel_share(
                share,
                actor_id,
                ip,
                reason="管理员删除网盘文件" if admin_action else "网盘文件已删除",
            )
    db.execute("DELETE FROM oss_objects WHERE object_key = ?", (row["object_key"],))
    oss_service.delete_object(row["object_key"])
    db.execute("DELETE FROM drive_files WHERE id = ?", (int(row["id"]),))
    db.log_event(
        "warning" if admin_action else "info",
        "admin" if admin_action else "oss",
        f"{'管理员删除用户网盘文件' if admin_action else '删除网盘文件'}：{row['name']}（{human_size(row['size'])}）",
        user_id=actor_id,
        ip=ip,
    )


def share_drive_files(
    user: dict,
    rows: list[dict],
    name: str = "",
    description: str = "",
    base: str = "",
) -> dict:
    """用网盘里已有的 OSS 对象创建共享，不再上传任何文件。"""
    if not rows:
        raise ValueError("请选择要共享的网盘文件")
    manifest: dict[str, int] = {}
    for row in rows:
        path = str(row.get("share_path") or row["name"])
        if path in manifest:
            path = str(row["rel_path"])
        manifest[path] = int(row["size"] or 0)
    items = [{"path": path, "size": size} for path, size in manifest.items()]
    total = sum(item["size"] for item in items)
    share_name = (name or "").strip() or (items[0]["path"] if len(items) == 1 else f"{user['username']} 的网盘共享")
    token = generate_token(18)
    share_id = db.execute(
        "INSERT INTO shares(token, owner_id, name, description, storage_type, total_size, "
        "file_count, status, local_url, manifest_json, downloads, created_at, mirror_to_drive) "
        "VALUES(?, ?, ?, ?, 'oss', ?, ?, 'active', '', ?, 0, ?, 1)",
        (
            token,
            user["id"],
            share_name,
            (description or "").strip(),
            total,
            len(items),
            json.dumps(items, ensure_ascii=False),
            db.utcnow(),
        ),
    )
    for row in rows:
        db.execute(
            "INSERT INTO oss_objects(share_id, object_key, relative_path, size, created_at) "
            "VALUES(?, ?, ?, ?, ?) "
            "ON CONFLICT(share_id, relative_path) DO UPDATE SET "
            "object_key = excluded.object_key, size = excluded.size",
            (share_id, row["object_key"], row["name"], int(row["size"] or 0), db.utcnow()),
        )
    share = fetch_share(share_id)
    db.log_event(
        "info",
        "share",
        f"从网盘创建共享：{share_name}（{len(items)} 个文件，{human_size(total)}）",
        user_id=user["id"],
    )
    payload = share_payload(share, int(user["id"]), base)
    payload["drive_used"] = drive_used(int(user["id"]))
    return payload


def open_drive_file_share(
    user: dict,
    row: dict,
    name: str = "",
    description: str = "",
    base: str = "",
) -> dict:
    """Return the active one-file share for a drive file, creating it if needed.

    Double-clicking a file is an idempotent "open share page" action. Reuse an
    existing exact one-file share so repeated double-clicks do not accumulate
    duplicate links in the workspace.
    """
    existing = db.query_one(
        "SELECT s.* FROM shares s "
        "JOIN oss_objects o ON o.share_id = s.id "
        "WHERE s.owner_id = ? AND s.status = 'active' "
        "AND s.storage_type = 'oss' AND o.object_key = ? "
        "AND (SELECT COUNT(*) FROM oss_objects item WHERE item.share_id = s.id) = 1 "
        "ORDER BY s.created_at DESC, s.id DESC LIMIT 1",
        (int(user["id"]), str(row["object_key"])),
    )
    if existing:
        share_name = (name or "").strip() or str(existing["name"])
        share_description = (description or "").strip()
        if (
            share_name != str(existing["name"])
            or share_description != str(existing.get("description") or "")
        ):
            db.execute(
                "UPDATE shares SET name = ?, description = ? WHERE id = ?",
                (share_name, share_description, int(existing["id"])),
            )
            existing = fetch_share(int(existing["id"]))
        payload = share_payload(existing, int(user["id"]), base)
        payload["drive_used"] = drive_used(int(user["id"]))
        return payload
    return share_drive_files(user, [row], name, description, base)
