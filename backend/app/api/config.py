"""Configuration management endpoints (restored from the original MediaSpider build).

The original application exposed its JSON-driven platform configuration over
`/api/config/*` so the UI could browse and edit page definitions. These endpoints
restore that surface on top of the restored configuration directory.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field

from backend.app.core.paths import AppPaths
from backend.app.engine.config_loader import ConfigLoader

router = APIRouter(prefix="/config", tags=["config"])

SAFE_NAME = re.compile(r"^[A-Za-z0-9_\-]+$")
NON_PAGE_FILES = {"platform.json", "export_template.json"}


class UpdatePageConfigRequest(BaseModel):
    """Payload for writing one page configuration back to disk."""

    config: dict[str, Any] = Field(default_factory=dict)


def _paths(request: Request) -> AppPaths:
    return request.app.state.paths


def _loader(request: Request) -> ConfigLoader:
    return ConfigLoader(_paths(request).configs_dir)


def _validate(name: str, label: str) -> str:
    if not SAFE_NAME.match(name or ""):
        raise HTTPException(status_code=400, detail=f"非法{label}: {name}")
    return name


@router.get("/base", summary="获取基础配置")
def get_base_config(request: Request):
    """Return the global base configuration (defaults, anti_detect, browser)."""
    return _loader(request).load_base_config()


@router.get("/platforms", summary="列出平台及其可用页面配置")
def list_platforms(request: Request):
    """List every configured platform together with its available page configs."""
    loader = _loader(request)
    registry = loader.load_platform_registry()
    by_name = {str(entry.get("name")): entry for entry in registry.get("platforms", [])}
    items = []
    for platform_id in loader.list_platform_ids():
        platform_config = loader.load_platform_config(platform_id)
        name = str(platform_config.get("name") or platform_id)
        entry = by_name.get(name, {})
        platform_dir = _paths(request).configs_dir / "platforms" / platform_id
        pages = sorted(
            path.stem
            for path in platform_dir.glob("*.json")
            if path.name not in NON_PAGE_FILES
        )
        items.append(
            {
                "id": platform_id,
                "name": name,
                "login_url": platform_config.get("login_url") or entry.get("login_url") or "",
                "description": platform_config.get("description") or entry.get("description") or "",
                "pages": pages,
            }
        )
    return {"platforms": items}


@router.get("/platforms/{platform}", summary="获取平台配置")
def get_platform_info(platform: str, request: Request):
    """Return one platform configuration document."""
    _validate(platform, "平台标识")
    config = _loader(request).load_platform_config(platform)
    if not config:
        raise HTTPException(status_code=404, detail=f"未找到平台配置: {platform}")
    return config


@router.get("/platforms/{platform}/pages/{page}", summary="获取页面配置")
def get_page_config(platform: str, page: str, request: Request):
    """Return one page configuration merged with the global defaults."""
    _validate(platform, "平台标识")
    _validate(page, "页面标识")
    config = _loader(request).load_page_config(platform, page)
    if not config:
        raise HTTPException(status_code=404, detail=f"未找到页面配置: {platform}/{page}")
    return config


@router.put("/platforms/{platform}/pages/{page}", summary="更新页面配置")
def update_page_config(platform: str, page: str, payload: UpdatePageConfigRequest, request: Request):
    """Persist an edited page configuration into the writable configs directory."""
    _validate(platform, "平台标识")
    _validate(page, "页面标识")
    target_dir = _paths(request).configs_dir / "platforms" / platform
    target = target_dir / f"{page}.json"
    if not target.exists():
        raise HTTPException(status_code=404, detail=f"未找到页面配置: {platform}/{page}")
    target_dir.mkdir(parents=True, exist_ok=True)
    target.write_text(
        json.dumps(payload.config, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    return {"status": "ok", "platform": platform, "page": page}
