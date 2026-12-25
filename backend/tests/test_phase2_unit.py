"""Phase 2 unit tests: BrowserManager, session cleanup, stealth, AntiRisk, SpiderFramework."""

from __future__ import annotations

import json
import time
from pathlib import Path
from unittest.mock import MagicMock

import pytest
from selenium.common.exceptions import (
    ElementClickInterceptedException,
    ElementNotInteractableException,
    TimeoutException,
)

from backend.app.browser.cookie_store import (
    restore_cookies_to_driver,
    save_cookies_from_driver,
)
from backend.app.browser.exceptions import (
    BrowserBinaryNotFoundError,
    BrowserClosedError,
    HeadlessNotSupportedError,
)
from backend.app.browser.manager import (
    LAUNCH_HYGIENE_ARGS,
    KEEP_ALIVE_ARGS,
    BrowserConfig,
    BrowserManager,
)
from backend.app.browser.session_cleaner import cleanup_session_restore_files
from backend.app.browser.stealth import STEALTH_INIT_SCRIPT
from backend.app.core.paths import resolve_app_paths
from backend.app.spider.anti_risk import AntiRiskConfig, AntiRiskController
from backend.app.spider.context import SpiderContextError, spider_runtime
from backend.app.spider.framework import SpiderFramework


def test_headless_mode_is_strictly_rejected(tmp_path: Path) -> None:
    paths = resolve_app_paths(runtime_dir=tmp_path)
    with pytest.raises(HeadlessNotSupportedError):
        BrowserManager(paths=paths, config=BrowserConfig(headless=True))

    with pytest.raises(HeadlessNotSupportedError):
        BrowserManager(paths=paths, config=BrowserConfig(extra_args=("--headless=new",)))


def test_bundled_chrome_lookup_uses_portable_chrome_dir(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr("backend.app.core.paths.get_bundle_dir", lambda: tmp_path)
    paths = resolve_app_paths(runtime_dir=tmp_path)
    paths.ensure_runtime_dirs()

    manager = BrowserManager(paths=paths)
    with pytest.raises(BrowserBinaryNotFoundError):
        manager.resolve_binaries()

    chrome_exe = paths.chrome_dir / "chrome-win64" / "chrome.exe"
    driver_exe = paths.chrome_dir / "chromedriver-win64" / "chromedriver.exe"
    chrome_exe.parent.mkdir(parents=True, exist_ok=True)
    driver_exe.parent.mkdir(parents=True, exist_ok=True)
    chrome_exe.write_bytes(b"fake-chrome")
    driver_exe.write_bytes(b"fake-driver")

    found_chrome, found_driver = manager.resolve_binaries()
    assert found_chrome == chrome_exe.resolve()
    assert found_driver == driver_exe.resolve()

    # The browser is launched by us (manual style), chromedriver only attaches.
    launch_args = manager.build_launch_args(
        found_chrome, paths.chrome_user_data_dir, 9333, BrowserConfig()
    )
    assert launch_args[0] == str(found_chrome)
    assert f"--user-data-dir={paths.chrome_user_data_dir}" in launch_args
    assert "--remote-debugging-port=9333" in launch_args
    for flag in LAUNCH_HYGIENE_ARGS:
        assert flag in launch_args
    for flag in KEEP_ALIVE_ARGS:
        assert flag in launch_args
    # No automation switches, no forced window size: the launch must look
    # like a hand-launched browser.
    assert all("--enable-automation" not in arg for arg in launch_args)
    assert all("--window-size" not in arg for arg in launch_args)
    assert all("--headless" not in arg.lower() for arg in launch_args)

    options = manager.build_options(BrowserConfig(), "127.0.0.1:9333")
    assert options.debugger_address == "127.0.0.1:9333"
    # Attach mode: ChromeDriver rejects the launch-only experimental options.
    assert "excludeSwitches" not in options.experimental_options
    assert "useAutomationExtension" not in options.experimental_options


def test_session_cleaner_removes_restore_files_and_preserves_cookies(tmp_path: Path) -> None:
    user_data = tmp_path / "chrome_user_data"
    profile = user_data / "Default"
    (profile / "Sessions").mkdir(parents=True)
    (profile / "Sessions" / "Session_12345").write_bytes(b"old-session")
    (profile / "Sessions" / "Tabs_12345").write_bytes(b"old-tabs")
    (profile / "Last Session").write_bytes(b"legacy-last-session")
    (profile / "Current Session").write_bytes(b"legacy-current-session")
    (profile / "Last Tabs").write_bytes(b"legacy-last-tabs")
    (profile / "Current Tabs").write_bytes(b"legacy-current-tabs")
    (user_data / "SingletonLock").write_text("stale", encoding="utf-8")

    # Cookies and Local Storage must remain completely untouched
    (profile / "Network").mkdir(parents=True)
    cookies_file = profile / "Network" / "Cookies"
    cookies_file.write_bytes(b"sqlite-cookies-data")
    local_storage = profile / "Local Storage" / "leveldb"
    local_storage.mkdir(parents=True)
    ls_file = local_storage / "000001.ldb"
    ls_file.write_bytes(b"login-token")

    prefs_file = profile / "Preferences"
    prefs_file.write_text(
        json.dumps({"profile": {"exit_type": "Crashed", "exited_cleanly": False}, "session": {"restore_on_startup": 1}}),
        encoding="utf-8",
    )

    cleaned = cleanup_session_restore_files(user_data, "Default")
    assert cleaned
    assert not (profile / "Sessions").exists()
    assert not (profile / "Last Session").exists()
    assert not (profile / "Current Session").exists()
    assert not (profile / "Last Tabs").exists()
    assert not (profile / "Current Tabs").exists()
    assert not (user_data / "SingletonLock").exists()

    # Cookies & Local Storage preserved!
    assert cookies_file.read_bytes() == b"sqlite-cookies-data"
    assert ls_file.read_bytes() == b"login-token"

    updated_prefs = json.loads(prefs_file.read_text(encoding="utf-8"))
    assert updated_prefs["profile"]["exit_type"] == "Normal"
    assert updated_prefs["profile"]["exited_cleanly"] is True
    assert updated_prefs["session"]["restore_on_startup"] == 5


def test_stealth_script_keeps_native_fingerprints_intact() -> None:
    """The stealth script must hide webdriver without fabricating native values."""
    assert "webdriver" in STEALTH_INIT_SCRIPT
    # Native values must NOT be faked any more: real Chrome already provides
    # them, and a hand-made replacement is objectively different (see
    # backend/app/browser/stealth.py for the full rationale).
    assert "defineGetter(Navigator.prototype, 'languages'" not in STEALTH_INIT_SCRIPT
    assert "defineGetter(Navigator.prototype, 'plugins'" not in STEALTH_INIT_SCRIPT
    assert "defineGetter(Navigator.prototype, 'mimeTypes'" not in STEALTH_INIT_SCRIPT
    # webdriver must be patched with the very shape a real Chrome uses:
    # an accessor on Navigator.prototype reporting false (measured against a
    # hand launched Chrome) - not undefined, not a data property.
    assert "defineGetter(Navigator.prototype, 'webdriver'" not in STEALTH_INIT_SCRIPT
    assert "get: () => false" in STEALTH_INIT_SCRIPT


def test_anti_risk_defaults_and_batch_cooldown_and_fast_interrupt() -> None:
    default_cfg = AntiRiskConfig()
    assert default_cfg.scroll_interval_range == (2.0, 5.0)
    assert default_cfg.scroll_batch_size == 20
    assert default_cfg.scroll_cooldown_range == (60.0, 120.0)

    # Verify batch cooldown fires after every N scrolls with fast test timings
    fast_cfg = AntiRiskConfig(
        action_delay_range=(0.0, 0.0),
        scroll_interval_range=(0.05, 0.06),
        scroll_post_pause_range=(0.01, 0.02),
        scroll_batch_size=2,
        scroll_cooldown_range=(0.08, 0.1),
        liveness_poll_interval=0.02,
    )
    ctrl = AntiRiskController(fast_cfg)
    noop = lambda: None

    # Scroll 1: no interval wait, no cooldown
    t1 = ctrl.before_scroll(noop)
    assert t1["cooldown_seconds"] == 0.0
    assert t1["interval_seconds"] == 0.0
    ctrl.after_scroll(noop)

    # Scroll 2: enforces inter-scroll interval
    t2 = ctrl.before_scroll(noop)
    assert t2["cooldown_seconds"] == 0.0
    assert t2["interval_seconds"] >= 0.0
    ctrl.after_scroll(noop)

    # Scroll 3 (after 2 scrolls == batch_size): triggers long cooldown
    t3 = ctrl.before_scroll(noop)
    assert t3["cooldown_seconds"] >= 0.08
    assert ctrl.cooldown_count == 1

    # Verify interruptible sleep aborts immediately when browser dies
    ticks = {"count": 0}

    def dying_check() -> None:
        ticks["count"] += 1
        if ticks["count"] >= 2:
            raise BrowserClosedError("closed")

    started = time.monotonic()
    with pytest.raises(BrowserClosedError):
        ctrl.interruptible_sleep(30.0, dying_check)
    assert (time.monotonic() - started) < 0.5


def test_spider_framework_requires_injected_context() -> None:
    with pytest.raises(SpiderContextError):
        SpiderFramework()


def test_spider_framework_goto_timeout_stops_without_raising() -> None:
    mock_driver = MagicMock()
    mock_driver.get.side_effect = TimeoutException("page load timed out")

    fast_risk = AntiRiskConfig(action_delay_range=(0.0, 0.0))
    with spider_runtime(mock_driver, anti_risk=fast_risk):
        spider = SpiderFramework()
        loaded = spider.goto("file:///dummy.html", timeout=30.0)

    assert loaded is False
    mock_driver.set_page_load_timeout.assert_called_with(30.0)
    mock_driver.execute_script.assert_called_with("window.stop();")


def test_spider_framework_click_and_input_js_fallbacks() -> None:
    mock_driver = MagicMock()
    mock_el = MagicMock()
    mock_el.click.side_effect = ElementClickInterceptedException("obscured")
    mock_el.clear.side_effect = ElementNotInteractableException("readonly")
    mock_driver.find_elements.return_value = [mock_el]

    fast_risk = AntiRiskConfig(action_delay_range=(0.0, 0.0), liveness_poll_interval=0.02)
    with spider_runtime(mock_driver, anti_risk=fast_risk):
        spider = SpiderFramework()
        assert spider.click("//button[@id='blocked']") is True
        # Should have scrolled into view center and fallen back to JS click
        scripts_called = [call.args[0] for call in mock_driver.execute_script.call_args_list]
        assert any("scrollIntoView" in s and "center" in s for s in scripts_called)
        assert any("arguments[0].click();" in s for s in scripts_called)

        assert spider.input("//input[@id='box']", "hello") is True
        scripts_called = [call.args[0] for call in mock_driver.execute_script.call_args_list]
        assert any("HTMLInputElement.prototype" in s for s in scripts_called)


def test_cdp_cookie_store_saves_and_restores_session_cookies(tmp_path: Path) -> None:
    store_path = tmp_path / "profiles" / "session_cookies.json"

    # Simulate Chrome exporting a mix of persistent + HttpOnly Session cookies (like Taobao cookie2)
    export_driver = MagicMock()
    export_driver.execute_cdp_cmd.return_value = {
        "cookies": [
            {
                "name": "cookie2",
                "value": "sess-token-xyz",
                "domain": ".taobao.com",
                "path": "/",
                "expires": -1,
                "httpOnly": True,
                "secure": True,
                "session": True,
                "sameSite": "None",
            },
            {
                "name": "tracknick",
                "value": "alice",
                "domain": ".taobao.com",
                "path": "/",
                "expires": 4102444800,
                "httpOnly": False,
                "secure": False,
                "session": False,
                "sameSite": "Lax",
            },
        ]
    }
    saved = save_cookies_from_driver(export_driver, store_path)
    assert saved == 2
    assert store_path.is_file()

    # On restart: Chrome kept persistent tracknick, but purged session cookie2
    restore_driver = MagicMock()
    set_calls: list[dict] = []

    def fake_cdp(cmd: str, params: dict):
        if cmd == "Network.getAllCookies":
            return {
                "cookies": [
                    {
                        "name": "tracknick",
                        "value": "alice",
                        "domain": ".taobao.com",
                        "path": "/",
                        "session": False,
                    }
                ]
            }
        if cmd == "Network.setCookie":
            set_calls.append(params)
            return {"success": True}
        return {}

    restore_driver.execute_cdp_cmd.side_effect = fake_cdp
    restored = restore_cookies_to_driver(restore_driver, store_path)
    assert restored == 1
    assert len(set_calls) == 1
    assert set_calls[0]["name"] == "cookie2"
    assert set_calls[0]["httpOnly"] is True
    assert "expires" not in set_calls[0]
