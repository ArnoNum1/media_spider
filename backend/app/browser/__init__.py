"""Browser lifecycle management, stealth injection, and session cleanup."""

from backend.app.browser.exceptions import (
    BrowserAlreadyRunningError,
    BrowserBinaryNotFoundError,
    BrowserClosedError,
    BrowserError,
    HeadlessNotSupportedError,
)
from backend.app.browser.manager import BrowserConfig, BrowserManager, get_browser_manager
from backend.app.browser.session_cleaner import cleanup_session_restore_files

__all__ = [
    "BrowserAlreadyRunningError",
    "BrowserBinaryNotFoundError",
    "BrowserClosedError",
    "BrowserConfig",
    "BrowserError",
    "BrowserManager",
    "HeadlessNotSupportedError",
    "cleanup_session_restore_files",
    "get_browser_manager",
]
