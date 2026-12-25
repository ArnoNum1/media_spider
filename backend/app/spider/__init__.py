"""Platform-injected scraping framework with built-in anti-risk controls."""

from backend.app.spider.anti_risk import AntiRiskConfig, AntiRiskController
from backend.app.spider.context import (
    SpiderContext,
    SpiderContextError,
    bind_spider_context,
    clear_spider_context,
    get_spider_context,
    spider_runtime,
)
from backend.app.spider.framework import SpiderFramework

__all__ = [
    "AntiRiskConfig",
    "AntiRiskController",
    "SpiderContext",
    "SpiderContextError",
    "SpiderFramework",
    "bind_spider_context",
    "clear_spider_context",
    "get_spider_context",
    "spider_runtime",
]
