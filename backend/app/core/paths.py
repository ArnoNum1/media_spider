"""Portable path resolution for both dev mode and PyInstaller .exe bundles.

Design rules:
- Never hardcode drive letters, usernames, or absolute paths.
- Separate read-only bundled assets (bundle_dir) from writable runtime data
  (runtime_dir) so both PyInstaller onefile and onedir builds work cleanly.
- Allow overriding runtime_dir via MEDIA_SPIDER_HOME for portable deployments
  and isolated automated tests.
"""

from __future__ import annotations

import os
import re
import sys
from dataclasses import dataclass
from pathlib import Path

ENV_HOME_KEY = "MEDIA_SPIDER_HOME"


def sanitize_platform_key(platform_key: str | None) -> str:
    """Normalize a platform key into a safe directory / file name."""
    cleaned = re.sub(r"[^a-z0-9_-]+", "_", str(platform_key or "").strip().lower())
    return cleaned.strip("_") or "default"


def is_frozen() -> bool:
    """Return True when running inside a PyInstaller frozen executable."""
    return bool(getattr(sys, "frozen", False))


def get_bundle_dir() -> Path:
    """Return the root directory containing read-only bundled assets."""
    if is_frozen():
        meipass = getattr(sys, "_MEIPASS", None)
        if meipass:
            return Path(meipass).resolve()
        return Path(sys.executable).resolve().parent
    # backend/app/core/paths.py -> project root is 3 levels up from core/
    return Path(__file__).resolve().parents[3]


def get_runtime_dir() -> Path:
    """Return the writable root directory for data, logs, exports, and profiles."""
    override = os.environ.get(ENV_HOME_KEY, "").strip()
    if override:
        return Path(override).expanduser().resolve()
    if is_frozen():
        return Path(sys.executable).resolve().parent
    return get_bundle_dir()


@dataclass(frozen=True)
class AppPaths:
    """Resolved portable paths for the application."""

    bundle_dir: Path
    runtime_dir: Path
    data_dir: Path
    db_path: Path
    logs_dir: Path
    exports_dir: Path
    profiles_dir: Path
    plugins_dir: Path
    chrome_dir: Path
    chrome_user_data_dir: Path
    session_cookies_path: Path
    frontend_dist_dir: Path

    @property
    def log_file_path(self) -> Path:
        return self.logs_dir / "app.log"

    @property
    def configs_dir(self) -> Path:
        """Writable configs directory of the restored configuration-driven layer."""
        return self.runtime_dir / "configs"

    @property
    def bundled_configs_dir(self) -> Path:
        """Read-only configs directory shipped with the application."""
        return self.bundle_dir / "configs"

    @property
    def browser_lock_path(self) -> Path:
        """Global single-instance lock file (shared by all platform profiles)."""
        return self.profiles_dir / ".browser.lock"

    def platform_chrome_user_data_dir(self, platform_key: str | None) -> Path:
        """Chrome user-data directory of one platform.

        Every platform gets its own browser profile, so each platform presents
        an independent device identity to the site instead of sharing one
        cookie jar and one device fingerprint.
        """
        if not platform_key:
            return self.chrome_user_data_dir
        return self.chrome_user_data_dir / sanitize_platform_key(platform_key)

    def platform_session_cookies_path(self, platform_key: str | None) -> Path:
        """Cookie snapshot file of one platform (never mixed between platforms)."""
        if not platform_key:
            return self.session_cookies_path
        return self.profiles_dir / "cookies" / f"{sanitize_platform_key(platform_key)}.json"

    def platform_shared_session_cookies_path(self, platform_key: str | None) -> Path:
        """Cookie snapshot of the everyday (user-owned) Chrome profile.

        Kept apart from the isolated snapshots on purpose: a session token
        harvested from the user's own browser must never be injected into a
        fresh isolated profile - that is exactly what a risk engine reads as a
        foreign device.
        """
        name = sanitize_platform_key(platform_key)
        return self.profiles_dir / "cookies" / f"{name}.shared.json"

    def ensure_runtime_dirs(self) -> None:
        """Create all writable runtime directories if they do not exist."""
        for directory in (
            self.data_dir,
            self.logs_dir,
            self.exports_dir,
            self.profiles_dir,
            self.plugins_dir,
            self.chrome_dir,
            self.chrome_user_data_dir,
        ):
            directory.mkdir(parents=True, exist_ok=True)

    def find_chrome_binary(self) -> Path | None:
        """Locate bundled chrome.exe strictly inside portable chrome/ directory."""
        roots = [self.chrome_dir]
        bundled_chrome_dir = self.bundle_dir / "chrome"
        if bundled_chrome_dir != self.chrome_dir:
            roots.append(bundled_chrome_dir)

        rel_candidates = (
            Path("chrome.exe"),
            Path("chrome-win64") / "chrome.exe",
            Path("Application") / "chrome.exe",
        )
        for root in roots:
            for rel in rel_candidates:
                candidate = root / rel
                if candidate.is_file():
                    return candidate.resolve()
        return None

    def find_chromedriver_binary(self) -> Path | None:
        """Locate bundled chromedriver.exe strictly inside portable chrome/ directory."""
        roots = [self.chrome_dir]
        bundled_chrome_dir = self.bundle_dir / "chrome"
        if bundled_chrome_dir != self.chrome_dir:
            roots.append(bundled_chrome_dir)

        rel_candidates = (
            Path("chromedriver.exe"),
            Path("chromedriver-win64") / "chromedriver.exe",
        )
        for root in roots:
            for rel in rel_candidates:
                candidate = root / rel
                if candidate.is_file():
                    return candidate.resolve()
        return None

    def relative_label(self, target: Path) -> str:
        """Return a portable POSIX-style path relative to runtime_dir when possible."""
        try:
            return target.relative_to(self.runtime_dir).as_posix()
        except ValueError:
            return target.name


def resolve_app_paths(runtime_dir: Path | None = None) -> AppPaths:
    """Build an AppPaths instance without relying on hardcoded filesystem paths."""
    bundle_root = get_bundle_dir()
    runtime_root = runtime_dir.resolve() if runtime_dir is not None else get_runtime_dir()

    bundled_frontend = bundle_root / "frontend" / "dist"
    runtime_frontend = runtime_root / "frontend" / "dist"
    frontend_dist = bundled_frontend if bundled_frontend.exists() else runtime_frontend

    data_dir = runtime_root / "data"
    profiles_dir = runtime_root / "profiles"
    return AppPaths(
        bundle_dir=bundle_root,
        runtime_dir=runtime_root,
        data_dir=data_dir,
        db_path=data_dir / "media_spider.db",
        logs_dir=runtime_root / "logs",
        exports_dir=runtime_root / "exports",
        profiles_dir=profiles_dir,
        plugins_dir=runtime_root / "plugins",
        chrome_dir=runtime_root / "chrome",
        chrome_user_data_dir=profiles_dir / "chrome_user_data",
        session_cookies_path=profiles_dir / "session_cookies.json",
        frontend_dist_dir=frontend_dist,
    )
