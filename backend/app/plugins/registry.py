"""Plugin registry for discovering and resolving implemented scraping plugins."""

from __future__ import annotations

from backend.app.plugins.base import BasePlugin
from backend.app.plugins.jd_comments import JdCommentsPlugin
from backend.app.plugins.taobao_comments import TaobaoCommentsPlugin
from backend.app.plugins.xhs_comments import XhsCommentsPlugin

_BUILTIN_PLUGIN_CLASSES: tuple[type[BasePlugin], ...] = (
    TaobaoCommentsPlugin,
    JdCommentsPlugin,
    XhsCommentsPlugin,
)


def list_plugins() -> list[BasePlugin]:
    """Instantiate and return all registered plugins."""
    return [cls() for cls in _BUILTIN_PLUGIN_CLASSES]


def get_plugin(plugin_id: str) -> BasePlugin | None:
    """Resolve a registered plugin by its unique id."""
    for cls in _BUILTIN_PLUGIN_CLASSES:
        if cls.meta.id == plugin_id:
            return cls()
    return None
