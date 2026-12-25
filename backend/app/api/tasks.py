"""Task execution control and live log streaming endpoints."""

from __future__ import annotations

from fastapi import APIRouter, HTTPException, Query, Request
from pydantic import BaseModel, Field

from backend.app.browser.exceptions import BrowserAlreadyRunningError
from backend.app.browser.manager import get_browser_manager
from backend.app.plugins.registry import get_plugin
from backend.app.tasks.runner import TaskBusyError, TaskRunner

router = APIRouter(prefix="/tasks", tags=["tasks"])


class StartTaskRequest(BaseModel):
    plugin_id: str = Field(..., min_length=1)
    urls: list[str] = Field(..., min_length=1)


def _get_runner(request: Request) -> TaskRunner:
    runner = getattr(request.app.state, "task_runner", None)
    if runner is None:
        paths = request.app.state.paths
        manager = getattr(request.app.state, "browser_manager", None) or get_browser_manager(paths)
        runner = TaskRunner(
            db=request.app.state.db,
            paths=paths,
            browser_manager=manager,
        )
        request.app.state.task_runner = runner
    return runner


@router.post("/start", summary="启动采集任务")
def start_task(payload: StartTaskRequest, request: Request):
    plugin = get_plugin(payload.plugin_id)
    if plugin is None:
        raise HTTPException(status_code=404, detail=f"未找到指定插件: {payload.plugin_id}")

    runner = _get_runner(request)
    try:
        return runner.start_task(plugin, payload.urls)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except (TaskBusyError, BrowserAlreadyRunningError) as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


@router.post("/stop", summary="停止当前采集任务")
def stop_task(request: Request):
    return _get_runner(request).stop_task()


@router.get("/current", summary="获取当前采集任务状态与增量日志")
def get_current_task(
    request: Request,
    after_seq: int = Query(default=0, ge=0),
):
    return _get_runner(request).get_snapshot(after_seq=after_seq)
