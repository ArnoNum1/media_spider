"""Custom exceptions for browser management and fast-abort detection."""

from __future__ import annotations


class BrowserError(RuntimeError):
    """Base error for managed browser operations."""


class BrowserBinaryNotFoundError(BrowserError):
    """Raised when bundled chrome.exe or chromedriver.exe is missing."""


class BrowserAlreadyRunningError(BrowserError):
    """Raised when attempting to launch a second browser instance simultaneously."""


class BrowserClosedError(BrowserError):
    """Raised immediately when the browser window or process has been closed."""


class BrowserProfileInUseError(BrowserError):
    """Raised when the browser profile is occupied by a Chrome we cannot take over.

    In shared mode this happens while the everyday Chrome is still running:
    the profile belongs to the user, so the tool refuses to touch it instead of
    killing a browser the user is working in.
    """


class HeadlessNotSupportedError(ValueError):
    """Raised if headless mode is requested (only headed mode is allowed)."""
