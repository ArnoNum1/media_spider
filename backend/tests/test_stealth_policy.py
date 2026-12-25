"""Regression tests for the stealth fingerprint policy.

Policy (2026-12-10): the injected script must hide the automation flag but
must NOT fabricate values that a real Chrome already provides natively -
fabricated fingerprints are objectively different from the real ones and are
the fastest way to get flagged by a risk engine.
"""

from __future__ import annotations

from pathlib import Path

from backend.app.browser.manager import LAUNCH_HYGIENE_ARGS, BrowserConfig, BrowserManager
from backend.app.browser.stealth import STEALTH_INIT_SCRIPT, STEALTH_SCRIPT_VERSION
from backend.app.core.paths import resolve_app_paths


def test_stealth_version_is_exposed() -> None:
    """The version must be visible so field logs tell which policy is running."""
    assert isinstance(STEALTH_SCRIPT_VERSION, str)
    assert STEALTH_SCRIPT_VERSION.strip()


def test_stealth_script_does_not_touch_native_values() -> None:
    """Guard against re-introducing fabricated fingerprints later on."""
    for forbidden in (
        "internal-pdf-viewer",
        "application/pdf",
        "text/pdf",
        "defineGetter(Navigator.prototype, 'plugins'",
        "defineGetter(Navigator.prototype, 'mimeTypes'",
        "defineGetter(Navigator.prototype, 'languages'",
        "defineGetter(Navigator.prototype, 'language'",
    ):
        assert forbidden not in STEALTH_INIT_SCRIPT, f"stealth 脚本不应再伪造 {forbidden}"


def test_stealth_does_not_fabricate_native_fingerprints() -> None:
    # Real Chrome already exposes these; forging them is what got us flagged.
    assert "internal-pdf-viewer" not in STEALTH_INIT_SCRIPT
    assert "defineGetter(Navigator.prototype, 'plugins'" not in STEALTH_INIT_SCRIPT
    assert "defineGetter(Navigator.prototype, 'mimeTypes'" not in STEALTH_INIT_SCRIPT
    assert "defineGetter(Navigator.prototype, 'languages'" not in STEALTH_INIT_SCRIPT
    assert "defineGetter(Navigator.prototype, 'language'" not in STEALTH_INIT_SCRIPT
    # The old hard-coded mixed locale list must be gone.
    assert "en-US" not in STEALTH_INIT_SCRIPT


def test_stealth_patches_webdriver_only_when_needed_and_with_native_shape() -> None:
    # Conditional: nothing is touched when the launch flag already worked.
    assert "navigator.webdriver === true" in STEALTH_INIT_SCRIPT
    # A real Chrome exposes Navigator.prototype.webdriver as an ACCESSOR whose
    # value is false (measured against a hand launched Chrome), so the fallback
    # must use the same shape - not a data property, not undefined.
    assert "defineGetter(Navigator.prototype, 'webdriver'" not in STEALTH_INIT_SCRIPT
    assert "get: () => false" in STEALTH_INIT_SCRIPT
    assert "value: false" not in STEALTH_INIT_SCRIPT


def test_manager_keeps_native_webdriver_flag() -> None:
    """The launch must keep the zero-footprint webdriver path."""
    assert "--disable-blink-features=AutomationControlled" in LAUNCH_HYGIENE_ARGS

    manager = BrowserManager(paths=resolve_app_paths(), config=BrowserConfig())
    launch_args = manager.build_launch_args(
        Path("chrome.exe"), manager.paths.chrome_user_data_dir, 9333, manager.config
    )
    assert "--disable-blink-features=AutomationControlled" in launch_args
    # A hand-launched browser carries no automation switches at all.
    assert all("--enable-automation" not in arg for arg in launch_args)

    options = manager.build_options(BrowserConfig(), "127.0.0.1:9333")
    # Attach mode carries no launch-only experimental options.
    assert "excludeSwitches" not in options.experimental_options
    assert "useAutomationExtension" not in options.experimental_options
