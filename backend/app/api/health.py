"""Health check and version endpoints."""

from __future__ import annotations

import platform

from fastapi import APIRouter, Request
from pydantic import BaseModel

from backend.app.core.paths import is_frozen
from backend.app.core.timezone import (
    TIMEZONE_LABEL,
    format_cst_display,
    format_cst_iso,
    now_cst,
)

router = APIRouter(tags=["system"])


class DatabaseStatus(BaseModel):
    status: str
    engine: str
    path: str


class RuntimeInfo(BaseModel):
    mode: str
    python_version: str
    log_file: str
    portable_dirs: dict[str, str]


class HealthResponse(BaseModel):
    status: str
    app_name: str
    version: str
    timezone: str
    server_time: str
    server_time_display: str
    started_at: str
    uptime_seconds: int
    database: DatabaseStatus
    runtime: RuntimeInfo


class VersionResponse(BaseModel):
    app_name: str
    version: str
    timezone: str
    server_time: str
    server_time_display: str


@router.get("/health", response_model=HealthResponse, summary="服务健康检查")
def get_health(request: Request) -> HealthResponse:
    """Return service health, version, UTC+8 server time, DB state, and portable dirs."""
    settings = request.app.state.settings
    paths = request.app.state.paths
    db = request.app.state.db
    started_at = request.app.state.started_at

    current = now_cst()
    db_ok = db.check_health()
    uptime_seconds = max(0, int((current - started_at).total_seconds()))

    return HealthResponse(
        status="ok" if db_ok else "degraded",
        app_name=settings.app_name,
        version=settings.version,
        timezone=TIMEZONE_LABEL,
        server_time=format_cst_iso(current),
        server_time_display=format_cst_display(current),
        started_at=format_cst_iso(started_at),
        uptime_seconds=uptime_seconds,
        database=DatabaseStatus(
            status="ok" if db_ok else "error",
            engine="sqlite",
            path=paths.relative_label(paths.db_path),
        ),
        runtime=RuntimeInfo(
            mode="frozen" if is_frozen() else "development",
            python_version=platform.python_version(),
            log_file=paths.relative_label(paths.log_file_path),
            portable_dirs={
                "data": paths.relative_label(paths.data_dir),
                "logs": paths.relative_label(paths.logs_dir),
                "exports": paths.relative_label(paths.exports_dir),
                "profiles": paths.relative_label(paths.profiles_dir),
                "plugins": paths.relative_label(paths.plugins_dir),
            },
        ),
    )


@router.get("/version", response_model=VersionResponse, summary="获取版本号与东八区时间")
def get_version(request: Request) -> VersionResponse:
    """Return lightweight application version and UTC+8 timestamp."""
    settings = request.app.state.settings
    current = now_cst()
    return VersionResponse(
        app_name=settings.app_name,
        version=settings.version,
        timezone=TIMEZONE_LABEL,
        server_time=format_cst_iso(current),
        server_time_display=format_cst_display(current),
    )
