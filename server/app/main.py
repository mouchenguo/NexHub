"""NexHub ECS 服务端入口。"""
from __future__ import annotations

import asyncio
import logging
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from urllib.parse import urlsplit

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles

from . import db
from .common import client_ip
from .compat import API_VERSION, MIN_CLIENT_VERSION, server_info
from .config import settings
from .drive_migration import MIGRATION_SETTING, migrate_oss_shares_to_drive
from .oss_service import oss_service
from .routers import (
    account,
    admin,
    admin_api,
    auth,
    dashboard,
    devices,
    drive,
    mesh,
    nps_hosts_api,
    public,
    shares,
    site,
    tunnels,
)
from .update_apply import clear_pending

logger = logging.getLogger("nexhub.server")


def _origin_matches_host(candidate: str, host: str) -> bool:
    """Accept an http/https Origin whose host:port equals the request Host.

    TLS is terminated by the reverse proxy before the request reaches FastAPI,
    so ``request.url.scheme`` can be ``http`` while the browser submits an
    ``https://`` Origin. Comparing the full scheme would reject every
    cookie-authenticated POST behind the HTTPS proxy.
    """
    try:
        parsed = urlsplit(candidate)
    except ValueError:
        return False
    if parsed.scheme not in {"http", "https"}:
        return False
    return parsed.netloc.lower() == host.lower()


def _report_migration_result(task: asyncio.Task) -> None:
    try:
        task.result()
    except asyncio.CancelledError:
        logger.info("Drive migration task cancelled")
    except Exception:
        logger.exception("Drive migration task failed")


@asynccontextmanager
async def lifespan(app: FastAPI):
    db.init_db()
    oss_service.restore_network()
    migration_task = None
    if db.get_setting(MIGRATION_SETTING) != "1":
        migration_task = asyncio.create_task(
            asyncio.to_thread(migrate_oss_shares_to_drive)
        )
        migration_task.add_done_callback(_report_migration_result)
        app.state.drive_migration_task = migration_task
    clear_pending()
    app.state.started_at = datetime.now(timezone.utc)
    logger.info("NexHub server started, db=%s", settings.db_path)
    yield
    if migration_task is not None and not migration_task.done():
        migration_task.cancel()
    logger.info("NexHub server stopped")


app = FastAPI(
    title=settings.app_name,
    version=settings.version,
    docs_url="/api/docs",
    redoc_url=None,
    lifespan=lifespan,
)
app.mount("/static", StaticFiles(directory=str(settings.static_dir)), name="static")
downloads_dir = settings.base_dir / "downloads"
downloads_dir.mkdir(parents=True, exist_ok=True)

for router in (
    site.router,
    nps_hosts_api.router,
    auth.router,
    dashboard.router,
    shares.router,
    devices.router,
    tunnels.router,
    account.router,
    public.router,
    admin_api.router,
    admin.router,
    drive.router,
    mesh.router,
):
    app.include_router(router)


@app.middleware("http")
async def security_headers(request: Request, call_next):
    response = await call_next(request)
    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    response.headers.setdefault("X-Frame-Options", "SAMEORIGIN")
    response.headers.setdefault("Referrer-Policy", "same-origin")
    response.headers.setdefault("X-Permitted-Cross-Domain-Policies", "none")
    response.headers.setdefault("Cross-Origin-Opener-Policy", "same-origin")
    response.headers.setdefault("X-NexHub-Server-Version", settings.version)
    response.headers.setdefault("X-NexHub-Api-Version", str(API_VERSION))
    response.headers.setdefault("X-NexHub-Min-Client-Version", MIN_CLIENT_VERSION)
    if request.url.path.startswith("/admin"):
        response.headers.setdefault("Cache-Control", "no-store")
    if request.url.scheme == "https":
        response.headers.setdefault(
            "Strict-Transport-Security", "max-age=31536000; includeSubDomains"
        )
    return response


@app.middleware("http")
async def request_origin_guard(request: Request, call_next):
    host = request.headers.get("host", "")
    allowed_hosts = {
        item.strip().lower()
        for item in (settings.allowed_hosts or "").split(",")
        if item.strip()
    }
    if allowed_hosts:
        try:
            request_host = urlsplit(f"//{host}").hostname or ""
        except ValueError:
            request_host = ""
        if request_host.lower() not in allowed_hosts:
            return JSONResponse(status_code=400, content={"detail": "Host 不在允许范围内"})

    if (
        request.method in {"POST", "PUT", "PATCH", "DELETE"}
        and request.cookies.get("nexhub_admin")
    ):
        fetch_site = request.headers.get("sec-fetch-site", "").lower()
        origin = request.headers.get("origin", "")
        referer = request.headers.get("referer", "")
        if fetch_site and fetch_site not in {"same-origin", "none"}:
            return JSONResponse(status_code=403, content={"detail": "跨站请求已拒绝"})
        candidate = origin or referer
        if candidate and not _origin_matches_host(candidate, host):
            return JSONResponse(status_code=403, content={"detail": "请求来源不合法"})
    return await call_next(request)


@app.exception_handler(Exception)
async def unhandled_exception(request: Request, exc: Exception):
    logger.exception("Unhandled error: %s", exc)
    try:
        db.log_event(
            "error",
            "error",
            f"{request.method} {request.url.path} 失败：{exc}",
            ip=client_ip(request),
        )
    except Exception:
        pass
    if request.url.path.startswith("/api/"):
        return JSONResponse(status_code=500, content={"detail": "服务器内部错误"})
    return JSONResponse(status_code=500, content={"detail": "服务器内部错误"})


@app.get("/api/health")
def health():
    db_ok = True
    try:
        db.query_one("SELECT 1 AS ok")
    except Exception:
        db_ok = False
    return {
        "status": "ok" if db_ok else "degraded",
        **server_info(),
        "service": "nexhub-server",
        "database": "ok" if db_ok else "error",
        "time": db.utcnow(),
    }
