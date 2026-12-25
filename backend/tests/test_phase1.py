"""Phase 1 skeleton tests: portable paths, UTC+8 timezone, daily logging, SQLite, health API."""

from __future__ import annotations

import logging
import sys
from datetime import datetime, timezone
from pathlib import Path

from fastapi.testclient import TestClient

from backend.app.api.lifecycle import LifecycleTracker
from backend.app.core.config import APP_VERSION, Settings
from backend.app.core.logging import DailyCSTFileHandler, setup_logging
from backend.app.core.paths import resolve_app_paths
from backend.app.core.timezone import SHANGHAI_TZ, format_cst_display, format_cst_iso, now_cst
from backend.app.db.database import ExecutionRecord
from backend.app.main import create_app
import run as launcher


def test_launcher_auto_opens_browser_by_default(monkeypatch) -> None:
    monkeypatch.delenv("MEDIA_SPIDER_NO_BROWSER", raising=False)
    monkeypatch.delenv("MEDIA_SPIDER_NO_AUTO_SHUTDOWN", raising=False)
    assert launcher._should_open_browser(launcher.parse_args([])) is True
    assert launcher._should_open_browser(launcher.parse_args(["--no-browser"])) is False
    assert launcher._should_auto_shutdown(launcher.parse_args([])) is True
    assert launcher._should_auto_shutdown(launcher.parse_args(["--no-auto-shutdown"])) is False
    assert launcher._build_browser_url("0.0.0.0", 8000) == "http://127.0.0.1:8000"
    assert launcher._build_browser_url("127.0.0.1", 18080) == "http://127.0.0.1:18080"


def test_lifecycle_tracker_refresh_grace_and_auto_shutdown() -> None:
    tracker = LifecycleTracker(
        enabled=True,
        leave_grace_seconds=5.0,
        heartbeat_timeout_seconds=120.0,
    )
    # Never connected yet -> do not shut down
    assert tracker.should_shutdown(now=100.0) is False

    # WebSocket stays open even across long background idle periods (no false timeout!)
    assert tracker.ws_connect("ws-tab-1") == 1
    assert tracker.should_shutdown(now=10000.0) is False

    # Refresh (WS disconnects, then new WS reconnects within 5s grace window)
    assert tracker.ws_disconnect("ws-tab-1", now=10000.0) == 0
    assert tracker.should_shutdown(now=10003.0) is False
    assert tracker.ws_connect("ws-tab-1-reloaded") == 1
    assert tracker.should_shutdown(now=10020.0) is False

    # Multi-tab: closing one of two WS tabs keeps server alive
    assert tracker.ws_connect("ws-tab-2") == 2
    assert tracker.ws_disconnect("ws-tab-1-reloaded", now=10025.0) == 1
    assert tracker.should_shutdown(now=10040.0) is False

    # Closing the last tab triggers shutdown after grace period
    assert tracker.ws_disconnect("ws-tab-2", now=10040.0) == 0
    assert tracker.should_shutdown(now=10044.5) is False
    assert tracker.should_shutdown(now=10045.1) is True


def test_logging_safe_when_stdout_is_none(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr(sys, "stdout", None)
    paths = resolve_app_paths(runtime_dir=tmp_path)
    logger = setup_logging(paths, Settings())
    try:
        logger.info("headless-console-log-check")
        assert paths.log_file_path.is_file()
        assert "headless-console-log-check" in paths.log_file_path.read_text(encoding="utf-8")
    finally:
        root_logger = logging.getLogger()
        for handler in list(root_logger.handlers):
            root_logger.removeHandler(handler)
            handler.close()


def test_timezone_helpers_use_utc_plus_8() -> None:
    utc_dt = datetime(2026, 11, 26, 8, 30, 0, tzinfo=timezone.utc)
    assert format_cst_iso(utc_dt) == "2026-11-26T16:30:00+08:00"
    assert format_cst_display(utc_dt) == "2026-11-26 16:30:00"


def test_portable_paths_respect_env_override_and_frozen_mode(
    tmp_path: Path,
    monkeypatch,
) -> None:
    custom_home = tmp_path / "portable_home"
    monkeypatch.setenv("MEDIA_SPIDER_HOME", str(custom_home))

    paths = resolve_app_paths()
    assert paths.runtime_dir == custom_home.resolve()
    assert paths.logs_dir == custom_home.resolve() / "logs"
    assert paths.db_path == custom_home.resolve() / "data" / "media_spider.db"

    # Simulate PyInstaller frozen exe mode without MEDIA_SPIDER_HOME
    monkeypatch.delenv("MEDIA_SPIDER_HOME", raising=False)
    fake_bundle = tmp_path / "_meipass"
    fake_exe_dir = tmp_path / "release_folder"
    fake_bundle.mkdir()
    fake_exe_dir.mkdir()

    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "_MEIPASS", str(fake_bundle), raising=False)
    monkeypatch.setattr(sys, "executable", str(fake_exe_dir / "media_spider.exe"))

    frozen_paths = resolve_app_paths()
    assert frozen_paths.bundle_dir == fake_bundle.resolve()
    assert frozen_paths.runtime_dir == fake_exe_dir.resolve()
    assert frozen_paths.logs_dir == fake_exe_dir.resolve() / "logs"


def test_daily_log_handler_namer_and_cst_midnight_rollover(tmp_path: Path) -> None:
    log_path = tmp_path / "logs" / "app.log"
    log_path.parent.mkdir(parents=True, exist_ok=True)
    handler = DailyCSTFileHandler(log_path, backup_count=7)
    try:
        renamed = handler.namer(str(log_path) + ".2026-11-26")
        assert Path(renamed).name == "app-2026-11-26.log"

        # 2026-11-26 23:30:00 +08:00 -> next midnight is 2026-11-27 00:00:00 +08:00
        sample_ts = int(datetime(2026, 11, 26, 23, 30, 0, tzinfo=SHANGHAI_TZ).timestamp())
        expected_next = int(datetime(2026, 11, 27, 0, 0, 0, tzinfo=SHANGHAI_TZ).timestamp())
        assert handler.computeRollover(sample_ts) == expected_next
    finally:
        handler.close()


def test_health_and_version_endpoints_and_logging(tmp_path: Path) -> None:
    paths = resolve_app_paths(runtime_dir=tmp_path)
    app = create_app(paths=paths, settings=Settings())

    try:
        with TestClient(app) as client:
            health_res = client.get("/api/health")
            assert health_res.status_code == 200
            data = health_res.json()

            assert data["status"] == "ok"
            assert data["version"] == APP_VERSION
            assert data["timezone"] == "Asia/Shanghai (UTC+8)"
            assert data["server_time"].endswith("+08:00")
            assert data["started_at"].endswith("+08:00")
            assert data["database"]["status"] == "ok"
            assert data["database"]["path"] == "data/media_spider.db"
            assert data["runtime"]["log_file"] == "logs/app.log"

            version_res = client.get("/api/version")
            assert version_res.status_code == 200
            v_data = version_res.json()
            assert v_data["version"] == APP_VERSION
            assert v_data["server_time"].endswith("+08:00")

            missing_api = client.get("/api/does-not-exist")
            assert missing_api.status_code == 404

        assert paths.db_path.is_file()
        assert paths.log_file_path.is_file()

        log_text = paths.log_file_path.read_text(encoding="utf-8")
        assert "+0800" in log_text
        assert "应用启动完成" in log_text
        assert "GET /api/health -> 200" in log_text
    finally:
        # Clean up logging handlers so tmp_path can be deleted on Windows.
        root_logger = logging.getLogger()
        for handler in list(root_logger.handlers):
            root_logger.removeHandler(handler)
            handler.close()


def test_dashboard_stats_empty_and_aggregated_from_execution_records(tmp_path: Path) -> None:
    paths = resolve_app_paths(runtime_dir=tmp_path)
    app = create_app(paths=paths, settings=Settings())

    try:
        with TestClient(app) as client:
            # Empty execution_records table returns zeroed business stats
            empty_res = client.get("/api/dashboard/stats")
            assert empty_res.status_code == 200
            empty_data = empty_res.json()
            assert empty_data["total_executions"] == 0
            assert empty_data["total_collected_rows"] == 0
            assert empty_data["avg_duration_seconds"] == 0.0
            assert empty_data["success_rate"] == 0.0
            assert empty_data["estimated_saved_minutes"] == 0.0
            assert empty_data["plugin_breakdown"] == []
            assert empty_data["recent_records"] == []

            # Insert sample execution records to verify SQL aggregation
            today_iso = format_cst_iso(now_cst())
            with app.state.db.session_factory() as session:
                session.add_all(
                    [
                        ExecutionRecord(
                            plugin_name="weibo_comments",
                            target_url="https://example.com/post/1",
                            status="success",
                            collected_rows=120,
                            duration_seconds=30.0,
                            started_at=today_iso,
                            finished_at=today_iso,
                            created_at=today_iso,
                        ),
                        ExecutionRecord(
                            plugin_name="weibo_comments",
                            target_url="https://example.com/post/2",
                            status="success",
                            collected_rows=80,
                            duration_seconds=20.0,
                            started_at=today_iso,
                            finished_at=today_iso,
                            created_at=today_iso,
                        ),
                        ExecutionRecord(
                            plugin_name="xhs_comments",
                            target_url="https://example.com/note/3",
                            status="failed",
                            collected_rows=0,
                            duration_seconds=10.0,
                            started_at="2026-01-01T10:00:00+08:00",
                            finished_at="2026-01-01T10:00:10+08:00",
                            created_at="2026-01-01T10:00:00+08:00",
                        ),
                    ]
                )
                session.commit()

            agg_res = client.get("/api/dashboard/stats")
            assert agg_res.status_code == 200
            agg = agg_res.json()

            assert agg["total_executions"] == 3
            assert agg["success_executions"] == 2
            assert agg["failed_executions"] == 1
            assert agg["success_rate"] == 66.7
            assert agg["total_collected_rows"] == 200
            assert agg["total_duration_seconds"] == 60.0
            assert agg["avg_duration_seconds"] == 20.0
            assert agg["today_executions"] == 2
            assert agg["today_collected_rows"] == 200
            # 200 rows * 15s = 3000s manual - 60s tool = 2940s = 49.0 min
            assert agg["estimated_saved_minutes"] == 49.0
            assert len(agg["plugin_breakdown"]) == 2
            assert agg["plugin_breakdown"][0]["plugin_name"] == "weibo_comments"
            assert agg["plugin_breakdown"][0]["collected_rows"] == 200
            assert len(agg["recent_records"]) == 3
    finally:
        root_logger = logging.getLogger()
        for handler in list(root_logger.handlers):
            root_logger.removeHandler(handler)
            handler.close()
