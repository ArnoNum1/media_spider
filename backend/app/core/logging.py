"""Unified logging configuration with daily rotation and UTC+8 timestamps."""

from __future__ import annotations

import logging
import sys
import time
from datetime import datetime, timedelta
from logging.handlers import TimedRotatingFileHandler
from pathlib import Path

from backend.app.core.config import Settings
from backend.app.core.paths import AppPaths
from backend.app.core.timezone import SHANGHAI_TZ, cst_time_tuple

LOG_FORMAT = "%(asctime)s.%(msecs)03d +0800 | %(levelname)-8s | %(name)s | %(message)s"
DATE_FORMAT = "%Y-%m-%d %H:%M:%S"


class CSTFormatter(logging.Formatter):
    """Logging formatter that always renders timestamps in Asia/Shanghai (UTC+8)."""

    converter = staticmethod(cst_time_tuple)


class DailyCSTFileHandler(TimedRotatingFileHandler):
    """TimedRotatingFileHandler that rolls over at midnight UTC+8 and names archives cleanly."""

    def __init__(
        self,
        filename: Path,
        backup_count: int = 30,
        encoding: str = "utf-8",
    ) -> None:
        super().__init__(
            filename=str(filename),
            when="midnight",
            interval=1,
            backupCount=backup_count,
            encoding=encoding,
            utc=False,
        )
        self.suffix = "%Y-%m-%d"
        self.namer = self._daily_namer
        # Align rollover boundary strictly to midnight UTC+8.
        self.rolloverAt = self.computeRollover(int(time.time()))

    def computeRollover(self, currentTime: int) -> int:  # noqa: N802 (stdlib signature)
        """Compute the next midnight in UTC+8 as a POSIX timestamp."""
        current_dt = datetime.fromtimestamp(currentTime, tz=SHANGHAI_TZ)
        next_midnight = (current_dt + timedelta(days=1)).replace(
            hour=0,
            minute=0,
            second=0,
            microsecond=0,
        )
        return int(next_midnight.timestamp())

    @staticmethod
    def _daily_namer(default_name: str) -> str:
        """Transform 'app.log.2026-11-26' into 'app-2026-11-26.log'."""
        path = Path(default_name)
        date_suffix = path.suffix.lstrip(".")
        stem_path = path.with_suffix("")  # e.g. .../app.log
        if stem_path.suffix == ".log" and date_suffix:
            return str(stem_path.with_name(f"{stem_path.stem}-{date_suffix}.log"))
        return default_name


class _QuietHeartbeatFilter(logging.Filter):
    """Suppress noisy periodic frontend heartbeat access logs."""

    def filter(self, record: logging.LogRecord) -> bool:
        return "/api/lifecycle/heartbeat" not in record.getMessage()


def setup_logging(paths: AppPaths, settings: Settings) -> logging.Logger:
    """Configure unified console (when available) + daily-rotating file logging in UTC+8."""
    paths.logs_dir.mkdir(parents=True, exist_ok=True)

    level = getattr(logging, settings.log_level.upper(), logging.INFO)
    formatter = CSTFormatter(fmt=LOG_FORMAT, datefmt=DATE_FORMAT)

    root_logger = logging.getLogger()
    for handler in list(root_logger.handlers):
        root_logger.removeHandler(handler)
        try:
            handler.close()
        except Exception:
            pass

    root_logger.setLevel(level)

    # Under pythonw.exe or PyInstaller --noconsole, sys.stdout may be None.
    if sys.stdout is not None:
        console_handler = logging.StreamHandler(sys.stdout)
        console_handler.setLevel(level)
        console_handler.setFormatter(formatter)
        root_logger.addHandler(console_handler)

    file_handler = DailyCSTFileHandler(
        filename=paths.log_file_path,
        backup_count=settings.log_retention_days,
        encoding="utf-8",
    )
    file_handler.setLevel(level)
    file_handler.setFormatter(formatter)
    root_logger.addHandler(file_handler)

    # Route Uvicorn / FastAPI logs through the same unified root handlers.
    heartbeat_filter = _QuietHeartbeatFilter()
    for logger_name in ("uvicorn", "uvicorn.error", "uvicorn.access", "fastapi"):
        ext_logger = logging.getLogger(logger_name)
        ext_logger.handlers.clear()
        ext_logger.filters.clear()
        ext_logger.propagate = True
        ext_logger.setLevel(level)
        if logger_name == "uvicorn.access":
            ext_logger.addFilter(heartbeat_filter)

    return logging.getLogger("media_spider")


def get_logger(name: str) -> logging.Logger:
    """Get a namespaced application logger."""
    return logging.getLogger(f"media_spider.{name}")
