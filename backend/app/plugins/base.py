"""Base abstractions for scraping plugins."""

from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any


@dataclass(frozen=True)
class PluginMeta:
    """Declarative metadata displayed in the UI sidebar and records."""

    id: str
    name: str
    platform: str
    description: str
    version: str = "1.0.0"
    url_hint: str = "请输入目标商品页面 URL（每行一条）"
    export_columns: tuple[tuple[str, str], ...] = field(default_factory=tuple)


class PluginContext:
    """Runtime callbacks passed to a plugin during task execution."""

    def __init__(
        self,
        *,
        urls: list[str],
        log_callback: Callable[[str, str], None],
        stop_check: Callable[[], bool],
        progress_callback: Callable[[int], None] | None = None,
        url_cooldown_range: tuple[float, float] = (5.0, 12.0),
        rows_callback: Callable[[list[dict[str, Any]]], None] | None = None,
    ) -> None:
        self.urls = urls
        self._log_callback = log_callback
        self._stop_check = stop_check
        self._progress_callback = progress_callback
        self._rows_callback = rows_callback
        self.url_cooldown_range = url_cooldown_range
        # Set by a plugin when collection had to stop early (e.g. browser closed /
        # user pressed stop) so the runner can keep both partial rows and the reason.
        self.abort_reason: str | None = None

    def abort(self, reason: str) -> None:
        """Remember why collection stopped early (first reason wins)."""
        if self.abort_reason is None:
            self.abort_reason = reason or "aborted"

    def log(self, message: str, level: str = "INFO") -> None:
        self._log_callback(level.upper(), message)

    def should_stop(self) -> bool:
        return self._stop_check()

    def report_rows(self, total_rows: int) -> None:
        if self._progress_callback is not None:
            self._progress_callback(total_rows)

    def emit_rows(self, rows: list[dict[str, Any]]) -> None:
        """Report newly collected rows immediately so they can be persisted (checkpoint)
        even if the task is interrupted by an unexpected error later."""
        if rows and self._rows_callback is not None:
            try:
                self._rows_callback(rows)
            except Exception:
                pass


class BasePlugin(ABC):
    """Abstract base class for all site scraping plugins."""

    meta: PluginMeta

    @abstractmethod
    def run(self, ctx: PluginContext) -> list[dict[str, Any]]:
        """Execute scraping across ctx.urls using SpiderFramework() and return collected rows."""
