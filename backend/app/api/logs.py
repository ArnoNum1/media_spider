"""Log access & download endpoints - the diagnostics a user can send back to support."""

from __future__ import annotations

import io
import zipfile
from pathlib import Path

from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.responses import Response
from pydantic import BaseModel

from backend.app.core.timezone import now_cst

router = APIRouter(prefix="/logs", tags=["logs"])


class LogFileInfo(BaseModel):
    name: str
    size_bytes: int
    modified_at: str


class LogListResponse(BaseModel):
    log_dir: str
    files: list[LogFileInfo]
    total_bytes: int


def _iter_log_files(logs_dir: Path) -> list[Path]:
    if not logs_dir.is_dir():
        return []
    return [
        p
        for p in sorted(logs_dir.rglob("*"))
        if p.is_file() and p.suffix.lower() in {".log", ".txt"}
    ]


def _safe_log_path(paths, raw_path: str) -> Path:
    """Resolve a log path strictly inside the runtime directory."""
    target = (paths.runtime_dir / raw_path).resolve()
    try:
        target.relative_to(paths.runtime_dir.resolve())
    except ValueError as exc:
        raise HTTPException(status_code=403, detail="非法日志路径") from exc
    return target


@router.get("", response_model=LogListResponse, summary="列出全部日志文件")
def list_log_files(request: Request) -> LogListResponse:
    paths = request.app.state.paths
    files = _iter_log_files(paths.logs_dir)
    items: list[LogFileInfo] = []
    total = 0
    for path in files:
        try:
            stat = path.stat()
        except OSError:
            continue
        total += stat.st_size
        items.append(
            LogFileInfo(
                name=path.relative_to(paths.logs_dir).as_posix(),
                size_bytes=stat.st_size,
                modified_at=now_cst().isoformat(timespec="seconds"),
            )
        )
    return LogListResponse(
        log_dir=paths.relative_label(paths.logs_dir),
        files=items,
        total_bytes=total,
    )


@router.get("/export", summary="打包下载全部日志（app.log + 每日归档 + 任务日志）")
def export_all_logs(
    request: Request,
    tail_lines: int = Query(default=0, ge=0, le=200000, description="只取每个文件最后 N 行（0=完整）"),
) -> Response:
    paths = request.app.state.paths
    files = _iter_log_files(paths.logs_dir)
    if not files:
        raise HTTPException(status_code=404, detail="当前没有任何日志文件")

    buffer = io.BytesIO()
    included = 0
    with zipfile.ZipFile(buffer, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for path in files:
            try:
                text = path.read_text(encoding="utf-8", errors="replace")
            except OSError:
                continue
            if tail_lines > 0:
                lines = text.splitlines()
                if len(lines) > tail_lines:
                    text = "\n".join(lines[-tail_lines:]) + "\n"
            zf.writestr(path.relative_to(paths.logs_dir).as_posix(), text)
            included += 1
    if included == 0:
        raise HTTPException(status_code=404, detail="日志文件都无法读取")

    stamp = now_cst().strftime("%Y%m%d_%H%M%S")
    filename = f"media_spider_logs_{stamp}.zip"
    return Response(
        content=buffer.getvalue(),
        media_type="application/zip",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )
