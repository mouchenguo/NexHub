"""个人网盘：API（客户端）+ 网页端（登录、文件管理、分享）。"""
from __future__ import annotations

import asyncio
import os
import tempfile
from pathlib import Path
from urllib.parse import urlencode

from fastapi import APIRouter, Depends, File, Form, HTTPException, Query, Request, UploadFile
from fastapi.responses import RedirectResponse, StreamingResponse
from starlette.concurrency import run_in_threadpool

from .. import db
from ..common import (
    client_ip,
    drive_used,
    global_oss_used,
    human_size,
    normalize_rel_path,
    quota_bytes,
    user_oss_used,
    web_base,
)
from ..config import settings
from ..deps import (
    ADMIN_COOKIE,
    _user_from_token,
    get_current_user,
    issue_token,
    use_secure_cookie,
)
from ..drive_service import (
    delete_drive_file,
    drive_browser,
    drive_file,
    drive_items,
    open_drive_file_share,
    drive_prefix,
    register_drive_file,
    resolve_drive_share_rows,
    share_drive_files,
)
from ..oss_service import oss_service
from ..rate_limit import enforce_rate_limit
from ..registration import status_error
from ..schemas import DriveBulkShareIn, DriveShareIn
from ..security import verify_password
from ..templating import render

router = APIRouter(tags=["drive"])
_DRIVE_UPLOAD_LOCK = asyncio.Lock()
MAX_WEB_FILES = 50


def _redirect(url: str, message: str = "", message_type: str = "success") -> RedirectResponse:
    if message:
        separator = "&" if "?" in url else "?"
        url = f"{url}{separator}{urlencode({'msg': message, 'type': message_type})}"
    return RedirectResponse(url, status_code=303)


def _folder_redirect(
    folder: str, message: str = "", message_type: str = "success"
) -> RedirectResponse:
    url = "/drive"
    if folder:
        try:
            folder = normalize_rel_path(folder)
        except ValueError:
            folder = ""
        if folder:
            url += "?" + urlencode({"folder": folder})
    return _redirect(url, message, message_type)


def _page_user(request: Request) -> dict | None:
    return _user_from_token(request.cookies.get(ADMIN_COOKIE, ""))


def _require_page_user(request: Request) -> dict:
    user = _page_user(request)
    if not user:
        raise HTTPException(
            status_code=303, headers={"Location": "/drive/login"}, detail="redirect"
        )
    return user


def _store_upload(owner_id: int, relative_path: str, temp_name: str) -> tuple[str, int]:
    key, size = oss_service.put_file(
        drive_prefix(owner_id), relative_path, Path(temp_name)
    )
    register_drive_file(owner_id, relative_path, key, size)
    return key, size


def _upload_allowance(owner_id: int, relative_path: str) -> int:
    """Available bytes after accounting for overwrite and both quota scopes."""
    existing = db.query_one(
        "SELECT size FROM drive_files WHERE owner_id = ? AND rel_path = ?",
        (int(owner_id), relative_path),
    )
    replaced = int(existing["size"] or 0) if existing else 0
    user_remaining = max(
        0, quota_bytes(int(owner_id)) - max(0, user_oss_used(int(owner_id)) - replaced)
    )
    global_remaining = max(
        0, quota_bytes() - max(0, global_oss_used(active_only=True) - replaced)
    )
    return max(0, min(settings.max_oss_bytes, user_remaining, global_remaining))


# --------------------------------------------------------------------- 客户端 API
@router.get("/api/drive")
def api_list(user: dict = Depends(get_current_user)):
    uid = int(user["id"])
    return {
        "items": drive_items(uid),
        "used": user_oss_used(uid),
        "drive_used": drive_used(uid),
        "quota": quota_bytes(uid),
    }


@router.post("/api/drive/files")
async def api_upload(
    request: Request,
    relative_path: str = Query(alias="path", min_length=1, max_length=1024),
    user: dict = Depends(get_current_user),
):
    try:
        relative = normalize_rel_path(relative_path)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    async with _DRIVE_UPLOAD_LOCK:
        allowance = _upload_allowance(int(user["id"]), relative)
        content_length = request.headers.get("content-length", "").strip()
        if content_length:
            try:
                if int(content_length) > allowance:
                    raise HTTPException(
                        status_code=507, detail="文件超过当前网盘可用配额"
                    )
            except ValueError as exc:
                raise HTTPException(
                    status_code=400, detail="Content-Length 不合法"
                ) from exc

        settings.upload_temp_dir.mkdir(parents=True, exist_ok=True)
        fd, temp_name = tempfile.mkstemp(
            dir=settings.upload_temp_dir, prefix="nexhub-drive-"
        )
        total = 0
        try:
            with os.fdopen(fd, "wb") as handle:
                async for chunk in request.stream():
                    total += len(chunk)
                    if total > allowance:
                        raise HTTPException(
                            status_code=507, detail="文件超过当前网盘可用配额"
                        )
                    handle.write(chunk)
            _, size = await run_in_threadpool(
                _store_upload, int(user["id"]), relative, temp_name
            )
            db.log_event(
                "info",
                "oss",
                f"上传网盘：{relative}（{size} bytes）",
                user_id=user["id"],
                ip=client_ip(request),
            )
            return {"ok": True, "path": relative, "size": size}
        finally:
            try:
                os.unlink(temp_name)
            except OSError:
                pass


@router.get("/api/drive/files/{file_id}/download")
def api_download(
    file_id: int,
    request: Request,
    user: dict = Depends(get_current_user),
):
    row = drive_file(int(user["id"]), file_id)
    if not row:
        raise HTTPException(status_code=404, detail="网盘文件不存在")
    if not oss_service.exists(row["object_key"]):
        raise HTTPException(status_code=404, detail="文件已丢失")
    headers = {
        "Content-Disposition": f"attachment; filename*=UTF-8''{row['name']}",
        "Content-Length": str(int(row["size"] or 0)),
    }
    return StreamingResponse(
        oss_service.open_iter(row["object_key"]),
        media_type="application/octet-stream",
        headers=headers,
    )


@router.delete("/api/drive/files/{file_id}")
def api_delete(file_id: int, request: Request, user: dict = Depends(get_current_user)):
    try:
        delete_drive_file(user, file_id, client_ip(request))
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    return {"ok": True}


@router.post("/api/drive/files/{file_id}/share")
def api_share(
    file_id: int,
    payload: DriveShareIn,
    request: Request,
    user: dict = Depends(get_current_user),
):
    row = drive_file(int(user["id"]), file_id)
    if not row:
        raise HTTPException(status_code=404, detail="网盘文件不存在")
    return open_drive_file_share(
        user, row, payload.name, payload.description, web_base(request)
    )


@router.post("/api/drive/share")
def api_share_selection(
    payload: DriveBulkShareIn,
    request: Request,
    user: dict = Depends(get_current_user),
):
    rows = resolve_drive_share_rows(
        int(user["id"]),
        payload.file_ids,
        payload.folder_paths,
    )
    if not rows:
        raise HTTPException(status_code=400, detail="请选择要共享的文件或文件夹")
    return share_drive_files(
        user,
        rows,
        payload.name,
        payload.description,
        web_base(request),
    )


# --------------------------------------------------------------------- 网页端
@router.get("/drive/login", include_in_schema=False)
def drive_login_page(request: Request):
    if _page_user(request):
        return RedirectResponse("/drive", status_code=303)
    return render(
        request,
        "drive/login.html",
        {"error": "", "username": "", "next": request.query_params.get("next", "")},
    )


@router.post("/drive/login", include_in_schema=False)
def drive_login(
    request: Request,
    username: str = Form(...),
    password: str = Form(...),
):
    ip = client_ip(request)
    enforce_rate_limit(
        f"drive-login:{ip}",
        limit=10,
        window_seconds=300,
        message="登录尝试过于频繁",
    )
    identifier = (username or "").strip()
    user = db.query_one("SELECT * FROM users WHERE username = ?", (identifier,))
    if not user:
        matches = db.query_all(
            "SELECT * FROM users WHERE display_name = ? LIMIT 2", (identifier,)
        )
        user = matches[0] if len(matches) == 1 else None
    if not user or not verify_password(
        password, user["password_hash"], user["password_salt"]
    ):
        db.log_event("warning", "auth", f"网页网盘登录失败：{identifier}", ip=ip)
        return render(
            request,
            "drive/login.html",
            {"error": "用户名/昵称或密码错误", "username": identifier, "next": ""},
            status_code=401,
        )
    status = str(user.get("status") or "approved")
    if status != "approved":
        return render(
            request,
            "drive/login.html",
            {"error": status_error(status), "username": identifier, "next": ""},
            status_code=403,
        )
    if not user.get("enabled"):
        return render(
            request,
            "drive/login.html",
            {"error": "账号已被管理员禁用", "username": identifier, "next": ""},
            status_code=403,
        )
    db.execute("UPDATE users SET last_login = ? WHERE id = ?", (db.utcnow(), user["id"]))
    db.log_event("info", "auth", "网页网盘登录", user_id=user["id"], ip=ip)
    response = RedirectResponse("/drive", status_code=303)
    response.set_cookie(
        ADMIN_COOKIE,
        issue_token(user),
        max_age=settings.token_ttl_hours * 3600,
        httponly=True,
        samesite="strict",
        secure=use_secure_cookie(request),
        path="/",
    )
    return response


@router.get("/drive/logout", include_in_schema=False)
def drive_logout():
    response = RedirectResponse("/drive/login", status_code=303)
    response.delete_cookie(ADMIN_COOKIE, path="/")
    return response


@router.get("/drive", include_in_schema=False)
def drive_page(
    request: Request,
    folder: str = Query(default="", max_length=1024),
    user: dict = Depends(_require_page_user),
):
    uid = int(user["id"])
    browser = drive_browser(uid, folder)
    return render(
        request,
        "drive/index.html",
        {
            "user": user,
            **browser,
            "used": used_bytes(uid),
            "quota": quota_bytes(uid),
            "message": request.query_params.get("msg", ""),
            "message_type": request.query_params.get("type", "success"),
        },
    )


@router.post("/drive/upload", include_in_schema=False)
async def drive_upload_page(
    request: Request,
    files: list[UploadFile] = File(default=[]),
    target_path: str = Form(default=""),
    current_folder: str = Form(default=""),
    user: dict = Depends(_require_page_user),
):
    uid = int(user["id"])
    if not files:
        return _folder_redirect(current_folder, "请选择要上传的文件", "error")
    if len(files) > MAX_WEB_FILES:
        for upload in files:
            await upload.close()
        return _folder_redirect(
            current_folder, f"单次最多上传 {MAX_WEB_FILES} 个文件", "error"
        )

    os.makedirs(settings.upload_temp_dir, exist_ok=True)
    stored = 0
    async with _DRIVE_UPLOAD_LOCK:
        for upload in files:
            raw_name = Path(upload.filename or "file.bin").name
            target_folder = (target_path or current_folder).strip().strip("/")
            relative = normalize_rel_path(
                f"{target_folder}/{raw_name}" if target_folder else raw_name
            )
            allowance = _upload_allowance(uid, relative)
            fd, temp_name = tempfile.mkstemp(
                dir=settings.upload_temp_dir, prefix="nexhub-drive-web-"
            )
            try:
                total = 0
                with os.fdopen(fd, "wb") as handle:
                    while True:
                        chunk = await upload.read(1024 * 1024)
                        if not chunk:
                            break
                        total += len(chunk)
                        if total > allowance:
                            raise ValueError("文件超过当前网盘可用配额")
                        handle.write(chunk)
                await run_in_threadpool(_store_upload, uid, relative, temp_name)
                stored += 1
            except Exception as exc:  # noqa: BLE001
                db.log_event(
                    "error",
                    "oss",
                    f"网页上传网盘失败：{raw_name}（{exc}）",
                    user_id=uid,
                )
            finally:
                try:
                    os.unlink(temp_name)
                except OSError:
                    pass
                await upload.close()
    if not stored:
        return _folder_redirect(current_folder, "上传失败，请稍后重试", "error")
    return _folder_redirect(
        current_folder, f"已上传 {stored} 个文件到网盘"
    )


@router.post("/drive/share", include_in_schema=False)
def drive_share_page(
    request: Request,
    file_ids: list[int] = Form(default=[]),
    folder_paths: list[str] = Form(default=[]),
    name: str = Form(default=""),
    description: str = Form(default=""),
    folder: str = Form(default=""),
    user: dict = Depends(_require_page_user),
):
    rows = resolve_drive_share_rows(
        int(user["id"]),
        file_ids,
        folder_paths,
    )
    if not rows:
        return _folder_redirect(folder, "请先勾选要共享的文件", "error")
    try:
        payload = share_drive_files(
            user, rows, name, description, web_base(request)
        )
    except ValueError as exc:
        return _folder_redirect(folder, str(exc), "error")
    return _folder_redirect(folder, f"共享已创建：{payload['public_url']}")


@router.post("/drive/share/open", include_in_schema=False)
def drive_open_share_page(
    request: Request,
    file_id: int = Form(...),
    folder: str = Form(default=""),
    name: str = Form(default=""),
    description: str = Form(default=""),
    user: dict = Depends(_require_page_user),
):
    """Confirmed double-click action: save share details, then open the page."""
    row = drive_file(int(user["id"]), int(file_id))
    if not row:
        return _folder_redirect(folder, "网盘文件不存在", "error")
    try:
        share = open_drive_file_share(
            user,
            row,
            name or str(row["name"]),
            description,
            web_base(request),
        )
    except ValueError as exc:
        return _folder_redirect(folder, str(exc), "error")
    return RedirectResponse(str(share["public_url"]), status_code=303)


@router.post("/drive/delete", include_in_schema=False)
def drive_delete_page(
    request: Request,
    file_id: int = Form(...),
    folder: str = Form(default=""),
    user: dict = Depends(_require_page_user),
):
    try:
        delete_drive_file(user, file_id, client_ip(request))
    except KeyError as exc:
        return _folder_redirect(folder, str(exc), "error")
    return _folder_redirect(folder, "文件已从网盘删除（相关共享已取消）")


def used_bytes(user_id: int) -> int:
    return user_oss_used(user_id)
