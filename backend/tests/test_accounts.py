"""Unit tests for Taobao login management card API (uses mocked BrowserManager; never visits real sites)."""

from __future__ import annotations

import logging
from pathlib import Path
from unittest.mock import MagicMock

from fastapi.testclient import TestClient

from backend.app.core.config import Settings
from backend.app.core.paths import resolve_app_paths
from backend.app.main import create_app


class _FakeBrowserManager:
    """In-memory fake BrowserManager for testing login/view workflows offline."""

    def __init__(self) -> None:
        self.alive = False
        self.start_count = 0
        self.close_count = 0
        self.force_cleanup_count = 0
        self.visited_urls: list[str] = []
        self.start_configs: list[object] = []

    def start(self, config=None):
        self.alive = True
        self.start_count += 1
        self.start_configs.append(config)
        driver = MagicMock()
        driver.get.side_effect = lambda url: self.visited_urls.append(url)
        return driver

    def is_alive(self) -> bool:
        return self.alive

    def close(self) -> None:
        self.alive = False
        self.close_count += 1

    def force_cleanup_dead(self) -> None:
        self.alive = False
        self.force_cleanup_count += 1


def _cleanup_log_handlers() -> None:
    root_logger = logging.getLogger()
    for handler in list(root_logger.handlers):
        root_logger.removeHandler(handler)
        handler.close()


def test_taobao_login_confirm_persists_last_login_time_and_view_flow(tmp_path: Path) -> None:
    paths = resolve_app_paths(runtime_dir=tmp_path)
    fake_mgr = _FakeBrowserManager()
    app = create_app(paths=paths, settings=Settings())
    app.state.browser_manager = fake_mgr

    try:
        with TestClient(app) as client:
            # 1. Default seeded Taobao & JD cards
            res = client.get("/api/accounts")
            assert res.status_code == 200
            body = res.json()
            assert body["browser_busy"] is False
            by_key = {item["platform_key"]: item for item in body["accounts"]}
            assert set(by_key.keys()) == {"taobao", "jd", "xhs"}
            taobao = by_key["taobao"]
            jd = by_key["jd"]
            assert taobao["site_url"] == "https://www.taobao.com"
            assert taobao["status"] == "not_logged_in"
            assert taobao["last_login_at"] is None
            assert jd["site_url"] == "https://www.jd.com"
            assert jd["status"] == "not_logged_in"
            assert jd["last_login_at"] is None

            # 2. Confirm before starting login -> 400
            bad_confirm = client.post("/api/accounts/taobao/login/confirm")
            assert bad_confirm.status_code == 400

            # 3. Start login -> launches browser to www.taobao.com
            start_res = client.post("/api/accounts/taobao/login/start")
            assert start_res.status_code == 200
            assert fake_mgr.start_count == 1
            assert fake_mgr.visited_urls[-1] == "https://www.taobao.com"
            assert start_res.json()["account"]["active_mode"] == "login"
            assert start_res.json()["account"]["browser_open"] is True

            # 4. Concurrent view/login on another platform while browser open -> 409 single-browser guard
            assert client.post("/api/accounts/taobao/view").status_code == 409
            assert client.post("/api/accounts/jd/login/start").status_code == 409

            # 5. Confirm login -> closes browser to flush cookies & saves UTC+8 last_login_at
            confirm_res = client.post("/api/accounts/taobao/login/confirm")
            assert confirm_res.status_code == 200
            assert fake_mgr.close_count == 1
            confirmed = confirm_res.json()["account"]
            assert confirmed["status"] == "logged_in"
            assert confirmed["active_mode"] is None
            assert confirmed["browser_open"] is False
            assert confirmed["last_login_at"].endswith("+08:00")
            assert confirmed["last_login_display"] is not None
            saved_login_time = confirmed["last_login_at"]

            # 6. JD login + confirm works independently on the same shared profile
            jd_start = client.post("/api/accounts/jd/login/start")
            assert jd_start.status_code == 200
            assert fake_mgr.visited_urls[-1] == "https://www.jd.com"
            jd_confirm = client.post("/api/accounts/jd/login/confirm")
            assert jd_confirm.status_code == 200
            assert jd_confirm.json()["account"]["status"] == "logged_in"
            assert jd_confirm.json()["account"]["last_login_at"].endswith("+08:00")

            # 7. View flow -> opens www.taobao.com; manual browser close resets active_mode
            view_res = client.post("/api/accounts/taobao/view")
            assert view_res.status_code == 200
            assert fake_mgr.start_count == 3
            assert view_res.json()["account"]["active_mode"] == "view"

            # Simulate user manually closing the Chrome window
            fake_mgr.alive = False
            synced = client.get("/api/accounts").json()
            assert synced["browser_busy"] is False
            synced_by_key = {item["platform_key"]: item for item in synced["accounts"]}
            assert synced_by_key["taobao"]["active_mode"] is None
            assert fake_mgr.force_cleanup_count >= 1

        # 8. Restart app against same SQLite DB -> last_login_at persists cleanly
        app2 = create_app(paths=paths, settings=Settings())
        app2.state.browser_manager = _FakeBrowserManager()
        with TestClient(app2) as client2:
            persisted_map = {
                item["platform_key"]: item for item in client2.get("/api/accounts").json()["accounts"]
            }
            assert persisted_map["taobao"]["status"] == "logged_in"
            assert persisted_map["taobao"]["last_login_at"] == saved_login_time
            assert persisted_map["jd"]["status"] == "logged_in"
    finally:
        _cleanup_log_handlers()


def test_cancel_login_does_not_overwrite_last_login_time(tmp_path: Path) -> None:
    paths = resolve_app_paths(runtime_dir=tmp_path)
    fake_mgr = _FakeBrowserManager()
    app = create_app(paths=paths, settings=Settings())
    app.state.browser_manager = fake_mgr

    try:
        with TestClient(app) as client:
            assert client.post("/api/accounts/taobao/login/start").status_code == 200
            close_res = client.post("/api/accounts/taobao/session/close")
            assert close_res.status_code == 200
            assert fake_mgr.close_count == 1
            acc = close_res.json()["account"]
            assert acc["status"] == "not_logged_in"
            assert acc["last_login_at"] is None
            assert acc["active_mode"] is None
    finally:
        _cleanup_log_handlers()
