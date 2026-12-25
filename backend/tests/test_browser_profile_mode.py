"""Unit tests for the browser identity modes (shared / isolated)."""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path
from unittest import mock

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from backend.app.browser import everyday
from backend.app.browser.cookie_store import restore_cookies_to_driver
from backend.app.browser.exceptions import BrowserError
from backend.app.browser.manager import (
    PROFILE_MODE_ISOLATED,
    PROFILE_MODE_SHARED,
    BrowserConfig,
    BrowserManager,
    default_profile_mode,
)
from backend.app.browser.stealth import apply_stealth, reset_prepared_targets
from backend.app.core.paths import resolve_app_paths


# ----------------------------------------------------------------------
# Configuration
# ----------------------------------------------------------------------
def test_default_profile_mode_is_shared_and_env_driven(monkeypatch):
    monkeypatch.delenv("MEDIA_SPIDER_BROWSER_PROFILE", raising=False)
    assert default_profile_mode() == PROFILE_MODE_SHARED
    monkeypatch.setenv("MEDIA_SPIDER_BROWSER_PROFILE", "isolated")
    assert default_profile_mode() == PROFILE_MODE_ISOLATED
    monkeypatch.setenv("MEDIA_SPIDER_BROWSER_PROFILE", "bogus")
    assert default_profile_mode() == PROFILE_MODE_SHARED


def test_config_reads_env_at_instantiation(monkeypatch):
    monkeypatch.setenv("MEDIA_SPIDER_BROWSER_PROFILE", "isolated")
    config = BrowserConfig()
    assert config.profile_mode == PROFILE_MODE_ISOLATED
    assert config.is_shared is False


def test_invalid_profile_mode_is_rejected():
    with pytest.raises(BrowserError):
        BrowserConfig(profile_mode="banana").validate()


# ----------------------------------------------------------------------
# Everyday profile resolution
# ----------------------------------------------------------------------
def test_resolve_everyday_user_data_dir_uses_env_override(tmp_path, monkeypatch):
    profile = tmp_path / "User Data"
    (profile / "Default").mkdir(parents=True)
    monkeypatch.setenv("MEDIA_SPIDER_CHROME_USER_DATA_DIR", str(profile))
    assert everyday.resolve_everyday_user_data_dir() == profile


def test_resolve_everyday_user_data_dir_ignores_missing_override(tmp_path, monkeypatch):
    monkeypatch.setenv("MEDIA_SPIDER_CHROME_USER_DATA_DIR", str(tmp_path / "nope"))
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "no-such-local-app-data"))
    assert everyday.resolve_everyday_user_data_dir() is None


def test_resolve_everyday_user_data_dir_finds_product_folder(tmp_path, monkeypatch):
    profile = tmp_path / "Google" / "Chrome for Testing" / "User Data"
    (profile / "Default").mkdir(parents=True)
    monkeypatch.delenv("MEDIA_SPIDER_CHROME_USER_DATA_DIR", raising=False)
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    assert everyday.resolve_everyday_user_data_dir() == profile


# ----------------------------------------------------------------------
# Running instance detection
# ----------------------------------------------------------------------
def _fake_processes(*cmdlines: list[str]):
    return iter(enumerate(cmdlines, start=100))


def test_find_everyday_chrome_pid_matches_double_clicked_chrome(monkeypatch):
    cmdline = [r"C:\chrome\chrome.exe"]
    monkeypatch.setattr(
        everyday, "iter_chrome_browser_processes", lambda chrome_exe=None: _fake_processes(cmdline)
    )
    assert everyday.find_everyday_chrome_pid(Path(r"C:\chrome\chrome.exe")) == 100


def test_find_everyday_chrome_pid_matches_explicit_dir(tmp_path):
    profile = tmp_path / "User Data"
    cmdline = [r"C:\chrome\chrome.exe", f"--user-data-dir={profile}"]
    with mock.patch.object(
        everyday, "iter_chrome_browser_processes", return_value=_fake_processes(cmdline)
    ):
        assert everyday.find_everyday_chrome_pid(Path(r"C:\chrome\chrome.exe"), profile) == 100


def test_find_everyday_chrome_pid_ignores_other_profile(tmp_path):
    profile = tmp_path / "User Data"
    other = tmp_path / "other"
    cmdline = [r"C:\chrome\chrome.exe", f"--user-data-dir={other}"]
    with mock.patch.object(
        everyday, "iter_chrome_browser_processes", return_value=_fake_processes(cmdline)
    ):
        assert everyday.find_everyday_chrome_pid(Path(r"C:\chrome\chrome.exe"), profile) is None


def test_find_chrome_pid_by_debug_port():
    cmdline = [r"C:\chrome\chrome.exe", "--remote-debugging-port=51234"]
    with mock.patch.object(
        everyday, "iter_chrome_browser_processes", return_value=_fake_processes(cmdline)
    ):
        assert everyday.find_chrome_pid_by_debug_port(51234) == 100
        assert everyday.find_chrome_pid_by_debug_port(51235) is None


def test_is_browser_process_ignores_children():
    assert everyday.is_browser_process([r"C:\chrome\chrome.exe"]) is True
    assert everyday.is_browser_process([r"C:\chrome\chrome.exe", "--type=renderer"]) is False


# ----------------------------------------------------------------------
# Launch command line
# ----------------------------------------------------------------------
def test_isolated_launch_uses_platform_profile(tmp_path):
    manager = BrowserManager(paths=resolve_app_paths(runtime_dir=tmp_path / "rt"))
    args = manager.build_launch_args(
        Path(r"C:\chrome\chrome.exe"), tmp_path / "udd", 51234, BrowserConfig()
    )
    assert any(a.startswith("--user-data-dir=") for a in args)
    assert any(a.startswith("--profile-directory=") for a in args)


def test_shared_launch_has_no_user_data_dir(tmp_path):
    manager = BrowserManager(paths=resolve_app_paths(runtime_dir=tmp_path / "rt"))
    args = manager.build_launch_args(
        Path(r"C:\chrome\chrome.exe"), None, 51234, BrowserConfig()
    )
    assert not any(a.startswith("--user-data-dir=") for a in args)
    assert not any(a.startswith("--profile-directory=") for a in args)
    assert "--remote-debugging-port=51234" in args
    # No automation switches and no forced window size.
    assert not any("enable-automation" in a for a in args)
    assert not any(a.startswith("--window-size") for a in args)


def test_shared_launch_with_explicit_dir_keeps_single_profile_flag(tmp_path):
    manager = BrowserManager(paths=resolve_app_paths(runtime_dir=tmp_path / "rt"))
    args = manager.build_launch_args(
        Path(r"C:\chrome\chrome.exe"),
        tmp_path / "udd",
        51234,
        BrowserConfig(),
        include_profile_directory=False,
    )
    assert any(a.startswith("--user-data-dir=") for a in args)
    assert not any(a.startswith("--profile-directory=") for a in args)


# ----------------------------------------------------------------------
# Port bookkeeping and cookie snapshots
# ----------------------------------------------------------------------
def test_port_file_location_per_mode(tmp_path):
    paths = resolve_app_paths(runtime_dir=tmp_path / "rt")
    manager = BrowserManager(paths=paths)
    profile_dir = tmp_path / "udd"
    assert manager._port_file_for(profile_dir, False) == profile_dir / "devtools_port"
    assert manager._port_file_for(profile_dir, True) == paths.profiles_dir / "devtools_port"


def test_shared_cookie_snapshot_is_separate_from_isolated(tmp_path):
    paths = resolve_app_paths(runtime_dir=tmp_path / "rt")
    isolated = paths.platform_session_cookies_path("jd")
    shared = paths.platform_shared_session_cookies_path("jd")
    assert isolated != shared
    assert shared.name.endswith(".shared.json")


class _FakeDriver:
    """Minimal CDP stub for the cookie restore logic."""

    def __init__(self, existing: list[dict]) -> None:
        self._existing = existing
        self.set_calls: list[dict] = []

    def execute_cdp_cmd(self, cmd: str, params: dict):
        if cmd == "Network.getAllCookies":
            return {"cookies": self._existing}
        if cmd == "Network.setCookie":
            self.set_calls.append(params)
            return {"success": True}
        raise AssertionError(cmd)


def test_restore_does_not_overwrite_live_session_cookie_in_shared_mode(tmp_path):
    store = tmp_path / "cookies.json"
    store.write_text(
        json.dumps(
            {
                "cookies": [
                    {
                        "name": "thor",
                        "value": "old",
                        "domain": ".jd.com",
                        "path": "/",
                        "session": True,
                    }
                ]
            }
        ),
        encoding="utf-8",
    )
    driver = _FakeDriver([{"name": "thor", "value": "new", "domain": ".jd.com", "path": "/"}])
    restore_cookies_to_driver(driver, store, ("jd.com",), overwrite_existing_session=False)
    assert driver.set_calls == []


def test_restore_overwrites_session_cookie_in_isolated_mode(tmp_path):
    store = tmp_path / "cookies.json"
    store.write_text(
        json.dumps(
            {
                "cookies": [
                    {
                        "name": "thor",
                        "value": "old",
                        "domain": ".jd.com",
                        "path": "/",
                        "session": True,
                    }
                ]
            }
        ),
        encoding="utf-8",
    )
    driver = _FakeDriver([{"name": "thor", "value": "new", "domain": ".jd.com", "path": "/"}])
    restore_cookies_to_driver(driver, store, ("jd.com",), overwrite_existing_session=True)
    assert len(driver.set_calls) == 1
    assert driver.set_calls[0]["value"] == "old"


# ----------------------------------------------------------------------
# Stealth application per target
# ----------------------------------------------------------------------
def test_apply_stealth_registers_once_per_target() -> None:
    """Each page target needs its own document-start registration.

    ChromeDriver injects its cdc_* markers per target, so a tab opened later
    must be prepared again - but the same target must not be registered twice
    (that would wrap the fetch/WebSocket proxies twice).
    """
    reset_prepared_targets()
    driver = mock.MagicMock()
    driver.current_window_handle = "tab-1"

    assert apply_stealth(driver) is True
    assert driver.execute_cdp_cmd.call_count == 1
    command, params = driver.execute_cdp_cmd.call_args[0]
    assert command == "Page.addScriptToEvaluateOnNewDocument"
    assert "cdc_" in params["source"]
    # the currently loaded document is scrubbed as well
    assert driver.execute_script.call_count == 1

    apply_stealth(driver)
    assert driver.execute_cdp_cmd.call_count == 1

    driver.current_window_handle = "tab-2"
    apply_stealth(driver)
    assert driver.execute_cdp_cmd.call_count == 2

    reset_prepared_targets()


# ----------------------------------------------------------------------
# Shutdown behaviour
# ----------------------------------------------------------------------
def test_close_skips_webdriver_quit_when_the_browser_is_already_gone(tmp_path) -> None:
    """In shared mode Chrome closes itself; ChromeDriver must not retry a dead endpoint."""
    manager = BrowserManager(paths=resolve_app_paths(runtime_dir=tmp_path / "rt"))
    driver = mock.MagicMock()
    manager._driver = driver
    manager._chrome_pid = 999999  # not alive
    manager._owns_chrome_process = True
    manager._shared_mode = True
    manager._active_cookie_path = tmp_path / "cookies.json"

    with mock.patch.object(manager, "_probe_cdp_pages_open", return_value=True), mock.patch.object(
        manager, "_terminate_process_tree"
    ):
        manager.close()

    driver.quit.assert_not_called()
    assert manager._driver is None
    assert any(
        call.args and call.args[0] == "Browser.close"
        for call in driver.execute_cdp_cmd.call_args_list
    )


def test_close_quits_webdriver_in_isolated_mode(tmp_path) -> None:
    """Outside shared mode the normal driver.quit() path stays in place."""
    manager = BrowserManager(paths=resolve_app_paths(runtime_dir=tmp_path / "rt"))
    driver = mock.MagicMock()
    manager._driver = driver
    manager._chrome_pid = None
    manager._owns_chrome_process = False
    manager._shared_mode = False
    manager._active_cookie_path = tmp_path / "cookies.json"

    with mock.patch.object(manager, "_probe_cdp_pages_open", return_value=True), mock.patch.object(
        manager, "_terminate_process_tree"
    ):
        manager.close()

    assert driver.quit.called
    assert manager._driver is None


# ----------------------------------------------------------------------
# Conflict detection
# ----------------------------------------------------------------------
def test_shared_mode_refuses_to_start_while_everyday_chrome_runs(tmp_path):
    manager = BrowserManager(paths=resolve_app_paths(runtime_dir=tmp_path / "rt"))
    with mock.patch.object(
        manager, "_devtools_version", return_value=None
    ), mock.patch(
        "backend.app.browser.manager.resolve_everyday_user_data_dir",
        return_value=tmp_path / "udd",
    ), mock.patch(
        "backend.app.browser.manager.find_everyday_chrome_pid", return_value=4242
    ):
        with pytest.raises(BrowserError) as excinfo:
            manager._ensure_chrome_running(
                Path(r"C:\chrome\chrome.exe"), None, 51234, BrowserConfig(), True
            )
    assert "日常" in str(excinfo.value)
    assert "isolated" in str(excinfo.value)


def test_isolated_mode_refuses_to_start_while_profile_is_occupied(tmp_path):
    manager = BrowserManager(paths=resolve_app_paths(runtime_dir=tmp_path / "rt"))
    with mock.patch.object(
        manager, "_devtools_version", return_value=None
    ), mock.patch.object(
        manager, "_find_chrome_pid_by_profile", return_value=1234
    ):
        with pytest.raises(BrowserError):
            manager._ensure_chrome_running(
                Path(r"C:\chrome\chrome.exe"), tmp_path / "udd", 51234, BrowserConfig(), False
            )
