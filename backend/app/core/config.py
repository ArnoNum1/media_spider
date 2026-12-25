"""Application metadata and runtime settings."""

from __future__ import annotations

import os
from dataclasses import dataclass

APP_NAME = "舆情采集工作台"
APP_SLUG = "media-spider"
APP_VERSION = "0.3.0"
API_PREFIX = "/api"


@dataclass(frozen=True)
class Settings:
    """Runtime settings with portable environment variable overrides."""

    app_name: str = APP_NAME
    app_slug: str = APP_SLUG
    version: str = APP_VERSION
    host: str = "127.0.0.1"
    port: int = 8000
    log_level: str = "INFO"
    log_retention_days: int = 30
    debug: bool = False


def load_settings() -> Settings:
    """Load runtime settings from environment variables with safe defaults."""
    host = os.environ.get("MEDIA_SPIDER_HOST", "127.0.0.1").strip() or "127.0.0.1"
    raw_port = os.environ.get("MEDIA_SPIDER_PORT", "8000").strip()
    try:
        port = int(raw_port)
    except ValueError:
        port = 8000

    log_level = os.environ.get("MEDIA_SPIDER_LOG_LEVEL", "INFO").strip().upper() or "INFO"

    raw_retention = os.environ.get("MEDIA_SPIDER_LOG_RETENTION_DAYS", "30").strip()
    try:
        retention_days = max(1, int(raw_retention))
    except ValueError:
        retention_days = 30

    debug = os.environ.get("MEDIA_SPIDER_DEBUG", "false").strip().lower() in {
        "1",
        "true",
        "yes",
        "on",
    }

    return Settings(
        host=host,
        port=port,
        log_level=log_level,
        log_retention_days=retention_days,
        debug=debug,
    )
