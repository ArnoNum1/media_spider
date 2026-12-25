"""Execution records list, task log viewer, and Excel download endpoints."""

from __future__ import annotations

import json
import re

from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.responses import FileResponse
from pydantic import BaseModel
from sqlalchemy import desc, select

from backend.app.db.database import ExecutionRecord

router = APIRouter(prefix="/records", tags=["records"])

# Plugin logs write one line per visited target: "[1/2] 正在访问商品页面: <url>" /
# "[2/2] 正在访问笔记页面: <url>". Used to recover the URL list of old records.
_VISITED_URL_RE = re.compile(r"正在访问\S*页面:\s*(\S+)")


def _resolve_target_urls(entity: ExecutionRecord, log_text: str | None = None) -> list[str]:
    """Full URL list of a record: stored JSON first, then the task log, then the summary."""
    raw = (entity.target_urls or "").strip()
    if raw:
        try:
            data = json.loads(raw)
        except ValueError:
            data = None
        if isinstance(data, list):
            urls = [str(u).strip() for u in data if str(u).strip()]
            if urls:
                return urls

    if log_text:
        recovered: list[str] = []
        for match in _VISITED_URL_RE.finditer(log_text):
            url = match.group(1).strip()
            if url and url not in recovered:
                recovered.append(url)
        if recovered:
            return recovered

    summary = (entity.target_url or "").strip()
    return [summary] if summary else []


def _resolve_log_path(paths, relative_path: str):
    """Resolve a stored log path strictly inside the runtime directory."""
    target = (paths.runtime_dir / relative_path).resolve()
    try:
        target.relative_to(paths.runtime_dir.resolve())
    except ValueError as exc:
        raise HTTPException(status_code=403, detail="非法日志路径") from exc
    return target


class ExecutionRecordResponse(BaseModel):
    id: int
    plugin_name: str
    target_url: str
    target_urls: list[str] = []
    status: str
    collected_rows: int
    duration_seconds: float
    has_log: bool
    has_export: bool
    error_message: str | None
    started_at: str
    finished_at: str | None


class ExecutionRecordListResponse(BaseModel):
    records: list[ExecutionRecordResponse]
    total: int


class RecordLogResponse(BaseModel):
    record_id: int
    log_file: str | None
    content: str


@router.get("", response_model=ExecutionRecordListResponse, summary="获取执行记录列表")
def list_records(
    request: Request,
    keyword: str = Query(default=""),
    status: str = Query(default=""),
    limit: int = Query(default=100, ge=1, le=500),
) -> ExecutionRecordListResponse:
    db = request.app.state.db
    paths = request.app.state.paths

    with db.session_factory() as session:
        stmt = select(ExecutionRecord).order_by(desc(ExecutionRecord.id)).limit(limit)
        if status.strip():
            stmt = stmt.where(ExecutionRecord.status == status.strip())
        entities = session.scalars(stmt).all()

    kw = keyword.strip().lower()
    items: list[ExecutionRecordResponse] = []
    for entity in entities:
        if kw and kw not in entity.target_url.lower() and kw not in entity.plugin_name.lower() and kw != str(entity.id):
            continue
        has_log = bool(entity.log_file and (paths.runtime_dir / entity.log_file).is_file())
        has_export = bool(entity.export_file and (paths.runtime_dir / entity.export_file).is_file())
        log_text: str | None = None
        if not entity.target_urls and has_log:
            # Old records only kept a summary: recover the visited URLs from the task log.
            try:
                log_text = (paths.runtime_dir / entity.log_file).read_text(
                    encoding="utf-8", errors="replace"
                )
            except OSError:
                log_text = None
        items.append(
            ExecutionRecordResponse(
                id=entity.id,
                plugin_name=entity.plugin_name,
                target_url=entity.target_url,
                target_urls=_resolve_target_urls(entity, log_text),
                status=entity.status,
                collected_rows=entity.collected_rows,
                duration_seconds=round(entity.duration_seconds, 2),
                has_log=has_log,
                has_export=has_export,
                error_message=entity.error_message,
                started_at=entity.started_at,
                finished_at=entity.finished_at,
            )
        )

    return ExecutionRecordListResponse(records=items, total=len(items))


@router.get("/{record_id}/logs", response_model=RecordLogResponse, summary="查看单次任务日志")
def get_record_logs(record_id: int, request: Request) -> RecordLogResponse:
    db = request.app.state.db
    paths = request.app.state.paths

    with db.session_factory() as session:
        entity = session.scalar(select(ExecutionRecord).where(ExecutionRecord.id == record_id))

    if entity is None:
        raise HTTPException(status_code=404, detail=f"未找到执行记录 #{record_id}")

    if not entity.log_file:
        return RecordLogResponse(record_id=record_id, log_file=None, content="暂无任务日志")

    log_path = (paths.runtime_dir / entity.log_file).resolve()
    try:
        log_path.relative_to(paths.runtime_dir.resolve())
    except ValueError as exc:
        raise HTTPException(status_code=403, detail="非法日志路径") from exc

    if not log_path.is_file():
        return RecordLogResponse(record_id=record_id, log_file=entity.log_file, content="日志文件不存在或已被清理")

    return RecordLogResponse(
        record_id=record_id,
        log_file=entity.log_file,
        content=log_path.read_text(encoding="utf-8", errors="replace"),
    )


@router.get("/{record_id}/logs/download", summary="下载单次任务日志文件")
def download_record_logs(record_id: int, request: Request):
    db = request.app.state.db
    paths = request.app.state.paths

    with db.session_factory() as session:
        entity = session.scalar(select(ExecutionRecord).where(ExecutionRecord.id == record_id))

    if entity is None:
        raise HTTPException(status_code=404, detail=f"未找到执行记录 #{record_id}")
    if not entity.log_file:
        raise HTTPException(status_code=404, detail="该记录没有任务日志文件")

    log_path = _resolve_log_path(paths, entity.log_file)
    if not log_path.is_file():
        raise HTTPException(status_code=404, detail="日志文件不存在或已被清理")

    return FileResponse(
        path=str(log_path),
        media_type="text/plain; charset=utf-8",
        filename=f"task_{record_id}.log",
    )


@router.get("/{record_id}/export", summary="下载单次任务导出的 Excel 文件")
def download_record_export(record_id: int, request: Request):
    db = request.app.state.db
    paths = request.app.state.paths

    with db.session_factory() as session:
        entity = session.scalar(select(ExecutionRecord).where(ExecutionRecord.id == record_id))

    if entity is None:
        raise HTTPException(status_code=404, detail=f"未找到执行记录 #{record_id}")
    if not entity.export_file:
        raise HTTPException(status_code=404, detail="该任务暂无可导出的 Excel 文件")

    export_path = (paths.runtime_dir / entity.export_file).resolve()
    try:
        export_path.relative_to(paths.runtime_dir.resolve())
    except ValueError as exc:
        raise HTTPException(status_code=403, detail="非法导出路径") from exc

    if not export_path.is_file():
        raise HTTPException(status_code=404, detail="导出文件不存在或已被移动")

    return FileResponse(
        path=export_path,
        filename=export_path.name,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    )
