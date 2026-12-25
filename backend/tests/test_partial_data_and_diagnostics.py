"""Tests for partial-data durability, liveness resilience, lifecycle deferral and log download."""

from __future__ import annotations

import io
import json
import logging
import os
import sys
import threading
import zipfile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import pytest
from fastapi.testclient import TestClient
from openpyxl import load_workbook

REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from backend.app.browser.exceptions import BrowserClosedError
from backend.app.browser.manager import BrowserConfig, BrowserManager
from backend.app.core.config import Settings
from backend.app.core.paths import resolve_app_paths
from backend.app.core.timezone import format_cst_iso, now_cst
from backend.app.db.database import DatabaseManager, ExecutionRecord
from backend.app.main import create_app
from backend.app.plugins.base import BasePlugin, PluginContext, PluginMeta
from backend.app.tasks.runner import TaskRunner, recover_pending_checkpoints


def _make_env(tmp_path: Path):
    paths = resolve_app_paths(runtime_dir=tmp_path / "rt")
    paths.ensure_runtime_dirs()
    db = DatabaseManager(paths.db_path)
    db.init_db("0.1.0")
    now = format_cst_iso(now_cst())
    with db.session_factory() as session:
        record = ExecutionRecord(
            plugin_name="测试插件",
            target_url="file:///x",
            status="running",
            collected_rows=0,
            duration_seconds=0.0,
            started_at=now,
            created_at=now,
        )
        session.add(record)
        session.commit()
        session.refresh(record)
        record_id = int(record.id)
    return paths, db, record_id


class _FakeBrowserManager:
    profile_mode = "shared"

    def start(self, config):
        return object()

    def close(self) -> None:
        pass

    def is_alive(self) -> bool:
        return True

    def ensure_alive(self) -> None:
        pass


def _make_plugin(run_fn):
    class FakePlugin(BasePlugin):
        meta = PluginMeta(
            id="fake_plugin",
            name="测试插件",
            platform="taobao",
            description="test plugin",
            export_columns=(("a", "A列"), ("b", "B列")),
        )

        def run(self, ctx: PluginContext):
            return run_fn(ctx)

    return FakePlugin()


def test_unexpected_exception_still_exports_collected_rows(tmp_path: Path) -> None:
    paths, db, record_id = _make_env(tmp_path)
    runner = TaskRunner(db=db, paths=paths, browser_manager=_FakeBrowserManager())

    def run_fn(ctx: PluginContext):
        ctx.emit_rows([{"a": 1, "b": "第一行"}])
        ctx.emit_rows([{"a": 2, "b": "第二行"}])
        ctx.report_rows(2)
        raise RuntimeError("boom: unexpected plugin failure")

    runner._run_worker(record_id, _make_plugin(run_fn), ["file:///x"], "20261218_120000")

    with db.session_factory() as session:
        entity = session.scalar(select_one(ExecutionRecord, record_id))
        assert entity is not None
        assert entity.status == "failed"
        assert entity.collected_rows == 2
        assert entity.export_file, "中断前采集的数据必须已导出"
        xlsx = paths.runtime_dir / entity.export_file
        assert xlsx.is_file()

    wb = load_workbook(xlsx)
    ws = wb.active
    assert ws is not None
    assert ws.cell(1, 1).value == "A列"
    assert ws.cell(2, 1).value == 1
    assert ws.cell(3, 2).value == "第二行"
    wb.close()

    # checkpoint cleaned after successful export
    recovery_dir = paths.data_dir / "recovery"
    assert not list(recovery_dir.glob("task_*.jsonl"))
    db.dispose()


def test_abort_keeps_partial_rows_and_marks_cancelled(tmp_path: Path) -> None:
    paths, db, record_id = _make_env(tmp_path)
    runner = TaskRunner(db=db, paths=paths, browser_manager=_FakeBrowserManager())

    def run_fn(ctx: PluginContext):
        rows = [{"a": 10, "b": "中断前的数据"}]
        ctx.emit_rows(rows)
        ctx.abort("browser closed for test")
        return rows

    runner._run_worker(record_id, _make_plugin(run_fn), ["file:///x"], "20261218_120100")

    with db.session_factory() as session:
        entity = session.scalar(select_one(ExecutionRecord, record_id))
        assert entity is not None
        assert entity.status == "cancelled"
        assert entity.collected_rows == 1
        assert entity.export_file
        assert "browser closed for test" in (entity.error_message or "")
        xlsx = paths.runtime_dir / entity.export_file
        assert xlsx.is_file()
    wb = load_workbook(xlsx)
    assert wb.active is not None and wb.active.max_row == 2
    wb.close()
    db.dispose()


def select_one(model, record_id: int):
    from sqlalchemy import select

    return select(model).where(model.id == record_id)


def test_recover_pending_checkpoints_exports_leftover_data(tmp_path: Path) -> None:
    paths, db, record_id = _make_env(tmp_path)
    with db.session_factory() as session:
        entity = session.scalar(select_one(ExecutionRecord, record_id))
        assert entity is not None
        entity.plugin_name = "淘宝商品评论采集"
        entity.status = "running"
        session.commit()

    recovery_dir = paths.data_dir / "recovery"
    recovery_dir.mkdir(parents=True, exist_ok=True)
    ckpt = recovery_dir / f"task_{record_id}_20261218_130000.jsonl"
    ckpt.write_text(
        "\n".join(
            [
                json.dumps({"product_title": "商品A", "username": "用户1", "content": "评论1"}, ensure_ascii=False),
                json.dumps({"product_title": "商品A", "username": "用户2", "content": "评论2"}, ensure_ascii=False),
            ]
        )
        + "\n",
        encoding="utf-8",
    )

    recovered = recover_pending_checkpoints(paths, db)
    assert recovered == 1
    assert not ckpt.exists()

    with db.session_factory() as session:
        entity = session.scalar(select_one(ExecutionRecord, record_id))
        assert entity is not None
        assert entity.export_file, "恢复后应把导出文件挂到执行记录上"
        assert entity.collected_rows == 2
        assert "断点恢复" in (entity.error_message or "")
        xlsx = paths.runtime_dir / entity.export_file
        assert xlsx.is_file()
        assert xlsx.name.startswith("recovered_task")

    wb = load_workbook(xlsx)
    ws = wb.active
    assert ws is not None
    assert ws.cell(1, 1).value == "商品标题"
    assert ws.cell(2, 3).value == "用户1"
    wb.close()
    db.dispose()


# ---------------------------------------------------------------------------
# Browser liveness probe
# ---------------------------------------------------------------------------
def _bare_manager(tmp_path: Path) -> BrowserManager:
    manager = BrowserManager(
        paths=resolve_app_paths(runtime_dir=tmp_path / "rt"),
        config=BrowserConfig(cdp_probe_retries=1, cdp_probe_retry_interval=0.01, cdp_probe_timeout=0.5),
    )
    manager._driver = mock.MagicMock()
    manager._debugger_address = "127.0.0.1:1"
    manager._chromedriver_pid = None
    manager._chrome_pid = os.getpid()  # alive
    return manager


def test_is_alive_tolerates_transient_probe_failure_when_chrome_alive(tmp_path: Path) -> None:
    manager = _bare_manager(tmp_path)
    with mock.patch.object(manager, "_probe_cdp", return_value=(None, "TimeoutError: timed out (retried 3x)")):
        assert manager.is_alive() is True


def test_is_alive_detects_closed_window_when_endpoint_has_no_page(tmp_path: Path) -> None:
    manager = _bare_manager(tmp_path)
    with mock.patch.object(manager, "_probe_cdp", return_value=(False, "endpoint reachable but no page target")):
        assert manager.is_alive() is False
        with pytest.raises(BrowserClosedError) as excinfo:
            manager.ensure_alive()
    assert "原因" in str(excinfo.value)
    assert "no page target" in str(excinfo.value)


def test_is_alive_declares_dead_when_probe_fails_and_chrome_process_gone(tmp_path: Path) -> None:
    manager = _bare_manager(tmp_path)
    with mock.patch.object(manager, "_probe_cdp", return_value=(None, "ConnectionRefusedError")), mock.patch.object(
        manager, "_is_pid_alive", return_value=False
    ):
        assert manager.is_alive() is False
        with pytest.raises(BrowserClosedError) as excinfo:
            manager.ensure_alive()
    assert "Chrome 进程已退出" in str(excinfo.value) or "ConnectionRefusedError" in str(excinfo.value)


class _JsonListHandler(BaseHTTPRequestHandler):
    targets: list = []
    calls: int = 0

    def do_GET(self):  # noqa: N802
        type(self).calls += 1
        payload = json.dumps(type(self).targets).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    def log_message(self, *args):  # silence test server
        pass


def test_probe_cdp_ignores_system_proxy_and_parses_states(tmp_path: Path, monkeypatch) -> None:
    """Loopback probes must bypass system/env proxies (a dead proxy must not fake 'browser closed')."""
    server = ThreadingHTTPServer(("127.0.0.1", 0), _JsonListHandler)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        # A dead proxy in the environment would break a plain urllib.request.urlopen request.
        monkeypatch.setenv("HTTP_PROXY", "http://127.0.0.1:1")
        monkeypatch.setenv("HTTPS_PROXY", "http://127.0.0.1:1")
        monkeypatch.delenv("NO_PROXY", raising=False)
        monkeypatch.delenv("no_proxy", raising=False)

        manager = _bare_manager(tmp_path)
        manager._debugger_address = f"127.0.0.1:{port}"

        _JsonListHandler.targets = [{"id": "1", "type": "page", "url": "about:blank"}]
        state, reason = manager._probe_cdp()
        assert state is True, reason
        assert manager._probe_cdp_pages_open() is True

        _JsonListHandler.targets = []
        state, reason = manager._probe_cdp()
        assert state is False, reason
        assert "no page target" in reason
    finally:
        server.shutdown()
        server.server_close()

    # endpoint unreachable -> ambiguous (None), not a definitive "closed"
    state, reason = manager._probe_cdp()
    assert state is None, reason


# ---------------------------------------------------------------------------
# Lifecycle auto-shutdown deferral
# ---------------------------------------------------------------------------
def test_should_shutdown_now_defers_while_a_task_is_running() -> None:
    import run as launcher

    class Tracker:
        def __init__(self, result: bool) -> None:
            self.result = result

        def should_shutdown(self) -> bool:
            return self.result

    app_running = SimpleNamespace(state=SimpleNamespace(task_runner=SimpleNamespace(is_running=True)))
    app_idle = SimpleNamespace(state=SimpleNamespace(task_runner=SimpleNamespace(is_running=False)))
    app_no_runner = SimpleNamespace(state=SimpleNamespace())

    assert launcher._should_shutdown_now(app_running, Tracker(True)) is False
    assert launcher._should_shutdown_now(app_idle, Tracker(True)) is True
    assert launcher._should_shutdown_now(app_no_runner, Tracker(True)) is True
    assert launcher._should_shutdown_now(app_running, Tracker(False)) is False


# ---------------------------------------------------------------------------
# Log download endpoints
# ---------------------------------------------------------------------------
def test_logs_list_export_and_task_log_download(tmp_path: Path) -> None:
    paths = resolve_app_paths(runtime_dir=tmp_path / "rt")
    app = create_app(paths=paths, settings=Settings())
    try:
        with TestClient(app) as client:
            task_log = paths.logs_dir / "tasks" / "task_7_20261218_140000.log"
            task_log.parent.mkdir(parents=True, exist_ok=True)
            task_log.write_text("line-1\nline-2\n", encoding="utf-8")

            db = app.state.db
            now = format_cst_iso(now_cst())
            with db.session_factory() as session:
                record = ExecutionRecord(
                    plugin_name="测试插件",
                    target_url="file:///x",
                    status="cancelled",
                    collected_rows=2,
                    duration_seconds=1.0,
                    log_file="logs/tasks/task_7_20261218_140000.log",
                    started_at=now,
                    created_at=now,
                )
                session.add(record)
                session.commit()
                session.refresh(record)
                rid = int(record.id)

            res = client.get("/api/logs")
            assert res.status_code == 200
            names = [f["name"] for f in res.json()["files"]]
            assert "tasks/task_7_20261218_140000.log" in names
            assert "app.log" in names

            res = client.get("/api/logs/export")
            assert res.status_code == 200
            assert res.headers["content-type"].startswith("application/zip")
            assert "attachment" in res.headers.get("content-disposition", "")
            with zipfile.ZipFile(io.BytesIO(res.content)) as zf:
                names = set(zf.namelist())
                assert "tasks/task_7_20261218_140000.log" in names
                assert "app.log" in names
                assert "line-1" in zf.read("tasks/task_7_20261218_140000.log").decode("utf-8")

            res = client.get(f"/api/records/{rid}/logs/download")
            assert res.status_code == 200
            assert "line-2" in res.text
            assert "attachment" in res.headers.get("content-disposition", "")

            res = client.get("/api/records/999999/logs/download")
            assert res.status_code == 404
    finally:
        root_logger = logging.getLogger()
        for handler in list(root_logger.handlers):
            root_logger.removeHandler(handler)
            handler.close()
