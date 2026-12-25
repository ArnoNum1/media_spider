"""Plugin catalog API backed by the plugin registry."""

from __future__ import annotations

from fastapi import APIRouter
from pydantic import BaseModel

from backend.app.plugins.registry import list_plugins as get_registered_plugins

router = APIRouter(prefix="/plugins", tags=["plugins"])


class PluginItem(BaseModel):
    id: str
    name: str
    platform: str
    description: str
    version: str = "1.0.0"
    url_hint: str = ""


class PluginListResponse(BaseModel):
    plugins: list[PluginItem]


@router.get("", response_model=PluginListResponse, summary="获取已实现插件列表")
def list_plugins() -> PluginListResponse:
    """Return all registered scraping plugins."""
    items = [
        PluginItem(
            id=plugin.meta.id,
            name=plugin.meta.name,
            platform=plugin.meta.platform,
            description=plugin.meta.description,
            version=plugin.meta.version,
            url_hint=plugin.meta.url_hint,
        )
        for plugin in get_registered_plugins()
    ]
    return PluginListResponse(plugins=items)
