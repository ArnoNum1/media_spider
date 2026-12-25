"""FastAPI application factory with unified logging, SQLite, and portable SPA serving."""

from __future__ import annotations

import time
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from backend.app.api.accounts import router as accounts_router
from backend.app.api.config import router as config_router
from backend.app.api.dashboard import router as dashboard_router
from backend.app.api.health import router as health_router
from backend.app.api.logs import router as logs_router
from backend.app.api.lifecycle import LifecycleTracker, router as lifecycle_router
from backend.app.api.plugins import router as plugins_router
from backend.app.api.records import router as records_router
from backend.app.api.tasks import router as tasks_router
from backend.app.core.config import API_PREFIX, Settings, load_settings
from backend.app.core.logging import get_logger, setup_logging
from backend.app.core.paths import AppPaths, is_frozen, resolve_app_paths
from backend.app.core.timezone import format_cst_display, now_cst
from backend.app.db.database import DatabaseManager
from backend.app.engine.config_loader import ConfigLoader
from backend.app.storage.config_sync import ensure_configs_complete


def _platform_seeds(paths: AppPaths) -> list[dict[str, str]]:
    """Build platform seed rows from the restored JSON configuration layer."""
    loader = ConfigLoader(paths.configs_dir)
    registry = loader.load_platform_registry()
    by_name = {str(entry.get("name")): entry for entry in registry.get("platforms", [])}
    seeds: list[dict[str, str]] = []
    for platform_id in loader.list_platform_ids():
        platform_config = loader.load_platform_config(platform_id)
        name = str(platform_config.get("name") or platform_id)
        entry = by_name.get(name, {})
        seeds.append(
            {
                "name": name,
                "login_url": str(
                    platform_config.get("login_url") or entry.get("login_url") or ""
                ),
                "description": str(
                    platform_config.get("description") or entry.get("description") or ""
                ),
            }
        )
    return seeds


def create_app(
    paths: AppPaths | None = None,
    settings: Settings | None = None,
) -> FastAPI:
    """Create and configure the FastAPI application instance."""
    resolved_settings = settings or load_settings()
    resolved_paths = paths or resolve_app_paths()
    resolved_paths.ensure_runtime_dirs()

    setup_logging(resolved_paths, resolved_settings)
    logger = get_logger("main")
    db_manager = DatabaseManager(resolved_paths.db_path)

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        app.state.started_at = now_cst()
        ensure_configs_complete(resolved_paths.bundled_configs_dir, resolved_paths.configs_dir)
        db_manager.init_db(
            resolved_settings.version,
            platform_seeds=_platform_seeds(resolved_paths),
        )
        # If the previous run died abruptly (killed / crashed) before exporting, recover
        # its persisted rows now so nothing collected is ever lost.
        try:
            from backend.app.tasks.runner import recover_pending_checkpoints

            recovered = recover_pending_checkpoints(resolved_paths, db_manager)
            if recovered:
                logger.warning(
                    "启动时从断点恢复并导出了 %d 个上次异常中断任务的数据（exports/recovered_task*.xlsx）",
                    recovered,
                )
        except Exception:
            logger.exception("启动时恢复断点数据失败（数据仍保留在 data/recovery/）")
        logger.info(
            "应用启动完成 | name=%s version=%s mode=%s runtime_dir=%s time=%s",
            resolved_settings.app_name,
            resolved_settings.version,
            "frozen" if is_frozen() else "development",
            resolved_paths.runtime_dir.name,
            format_cst_display(app.state.started_at),
        )
        try:
            yield
        finally:
            db_manager.dispose()
            logger.info("应用已优雅关闭")

    app = FastAPI(
        title=resolved_settings.app_name,
        version=resolved_settings.version,
        lifespan=lifespan,
    )

    app.state.settings = resolved_settings
    app.state.paths = resolved_paths
    app.state.db = db_manager
    app.state.started_at = now_cst()
    app.state.lifecycle = LifecycleTracker(enabled=False)

    # Local dev frontend (Vite) runs on 127.0.0.1:5173; packaged exe serves same-origin.
    app.add_middleware(
        CORSMiddleware,
        allow_origins=[
            "http://127.0.0.1:5173",
            "http://localhost:5173",
        ],
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    @app.middleware("http")
    async def log_requests(request: Request, call_next):
        start = time.perf_counter()
        response = await call_next(request)
        quiet_paths = {f"{API_PREFIX}/lifecycle/heartbeat", f"{API_PREFIX}/tasks/current"}
        if request.url.path.startswith(API_PREFIX) and request.url.path not in quiet_paths:
            elapsed_ms = (time.perf_counter() - start) * 1000
            logger.info(
                "%s %s -> %s (%.1fms)",
                request.method,
                request.url.path,
                response.status_code,
                elapsed_ms,
            )
        return response

    app.include_router(health_router, prefix=API_PREFIX)
    app.include_router(dashboard_router, prefix=API_PREFIX)
    app.include_router(plugins_router, prefix=API_PREFIX)
    app.include_router(tasks_router, prefix=API_PREFIX)
    app.include_router(records_router, prefix=API_PREFIX)
    app.include_router(accounts_router, prefix=API_PREFIX)
    app.include_router(config_router, prefix=API_PREFIX)
    app.include_router(lifecycle_router, prefix=API_PREFIX)
    app.include_router(logs_router, prefix=API_PREFIX)

    _mount_frontend(app, resolved_paths.frontend_dist_dir)
    return app


def _mount_frontend(app: FastAPI, dist_dir: Path) -> None:
    """Serve built Vue 3 static assets and SPA fallback when frontend/dist exists."""
    index_file = dist_dir / "index.html"
    assets_dir = dist_dir / "assets"

    if assets_dir.is_dir():
        app.mount("/assets", StaticFiles(directory=str(assets_dir)), name="frontend-assets")

    @app.get("/{full_path:path}", include_in_schema=False)
    def serve_spa(full_path: str):
        # Never swallow unknown /api routes into HTML fallback.
        if full_path == "api" or full_path.startswith("api/"):
            raise HTTPException(status_code=404, detail="API endpoint not found")

        if not index_file.is_file():
            return JSONResponse(
                status_code=200,
                content={
                    "message": "前端尚未构建。开发模式请运行 frontend dev server，或执行前端 build 后由后端直接托管。",
                    "health_url": "/api/health",
                },
            )

        # Serve existing root static files (e.g. favicon.svg) safely inside dist_dir.
        if full_path:
            candidate = (dist_dir / full_path).resolve()
            try:
                candidate.relative_to(dist_dir.resolve())
                if candidate.is_file():
                    return FileResponse(candidate)
            except ValueError:
                pass

        return FileResponse(
            index_file,
            headers={
                "Cache-Control": "no-cache, no-store, must-revalidate",
                "Pragma": "no-cache",
            },
        )


app = create_app()
