"""UTC+8 (Asia/Shanghai) timezone helpers.

Uses a fixed UTC+8 offset so Windows distributions and PyInstaller bundles
never depend on external tzdata packages.
"""

from __future__ import annotations

import time
from datetime import datetime, timedelta, timezone

SHANGHAI_TZ = timezone(timedelta(hours=8), name="Asia/Shanghai")
TIMEZONE_LABEL = "Asia/Shanghai (UTC+8)"


def now_cst() -> datetime:
    """Return current timezone-aware datetime in UTC+8."""
    return datetime.now(SHANGHAI_TZ)


def to_cst(dt: datetime) -> datetime:
    """Convert any datetime (aware or naive treated as UTC+8) to UTC+8."""
    if dt.tzinfo is None:
        return dt.replace(tzinfo=SHANGHAI_TZ)
    return dt.astimezone(SHANGHAI_TZ)


def format_cst_iso(dt: datetime | None = None) -> str:
    """Format a datetime as ISO-8601 string in UTC+8 (seconds precision)."""
    target = now_cst() if dt is None else to_cst(dt)
    return target.isoformat(timespec="seconds")


def format_cst_display(dt: datetime | None = None) -> str:
    """Format a datetime as 'YYYY-MM-DD HH:MM:SS' in UTC+8."""
    target = now_cst() if dt is None else to_cst(dt)
    return target.strftime("%Y-%m-%d %H:%M:%S")


def cst_time_tuple(timestamp: float | None = None) -> time.struct_time:
    """Convert a POSIX timestamp to a time.struct_time in UTC+8 for logging."""
    if timestamp is None:
        dt = now_cst()
    else:
        dt = datetime.fromtimestamp(timestamp, tz=SHANGHAI_TZ)
    return dt.timetuple()
