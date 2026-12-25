"""Platform runtime context for zero-arg SpiderFramework() driver injection."""

from __future__ import annotations

import threading
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from typing import Any

from backend.app.browser.manager import BrowserManager
from backend.app.spider.anti_risk import AntiRiskConfig


class SpiderContextError(RuntimeError):
    """Raised when SpiderFramework() is constructed without an injected browser context."""


class TaskStoppedError(RuntimeError):
    """Raised immediately when the user requests stopping the current scraping task."""


@dataclass(frozen=True)
class SpiderContext:
    """Injected runtime dependencies bound by the platform before running a script."""

    driver: Any
    browser_manager: BrowserManager | None = None
    anti_risk: AntiRiskConfig | None = None
    stop_check: Callable[[], bool] | None = None


_ACTIVE_CONTEXT: ContextVar[SpiderContext | None] = ContextVar(
    "media_spider_active_context",
    default=None,
)
_FALLBACK_LOCK = threading.RLock()
_FALLBACK_CONTEXT: SpiderContext | None = None


def bind_spider_context(
    driver: Any,
    browser_manager: BrowserManager | None = None,
    anti_risk: AntiRiskConfig | None = None,
    stop_check: Callable[[], bool] | None = None,
) -> SpiderContext:
    """Bind the active WebDriver for zero-arg SpiderFramework() construction."""
    global _FALLBACK_CONTEXT
    ctx = SpiderContext(
        driver=driver,
        browser_manager=browser_manager,
        anti_risk=anti_risk,
        stop_check=stop_check,
    )
    _ACTIVE_CONTEXT.set(ctx)
    with _FALLBACK_LOCK:
        _FALLBACK_CONTEXT = ctx
    return ctx


def clear_spider_context() -> None:
    """Clear the injected WebDriver context."""
    global _FALLBACK_CONTEXT
    _ACTIVE_CONTEXT.set(None)
    with _FALLBACK_LOCK:
        _FALLBACK_CONTEXT = None


def get_spider_context() -> SpiderContext:
    """Retrieve the active platform-injected SpiderContext."""
    ctx = _ACTIVE_CONTEXT.get()
    if ctx is not None:
        return ctx
    with _FALLBACK_LOCK:
        if _FALLBACK_CONTEXT is not None:
            return _FALLBACK_CONTEXT
    raise SpiderContextError(
        "尚未注入浏览器 driver：请由平台启动浏览器并通过 spider_runtime()/bind_spider_context() 注入后再实例化 SpiderFramework()。"
    )


@contextmanager
def spider_runtime(
    driver: Any,
    browser_manager: BrowserManager | None = None,
    anti_risk: AntiRiskConfig | None = None,
    stop_check: Callable[[], bool] | None = None,
) -> Iterator[SpiderContext]:
    """Context manager that binds and cleans up the injected driver context."""
    global _FALLBACK_CONTEXT
    ctx = SpiderContext(
        driver=driver,
        browser_manager=browser_manager,
        anti_risk=anti_risk,
        stop_check=stop_check,
    )
    token = _ACTIVE_CONTEXT.set(ctx)
    with _FALLBACK_LOCK:
        previous_fallback = _FALLBACK_CONTEXT
        _FALLBACK_CONTEXT = ctx
    try:
        yield ctx
    finally:
        _ACTIVE_CONTEXT.reset(token)
        with _FALLBACK_LOCK:
            _FALLBACK_CONTEXT = previous_fallback
