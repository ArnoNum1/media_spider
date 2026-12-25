"""Configuration loader: merges base + platform + page configs (restored from the original build).

The original MediaSpider (20261126-1425) drove every platform through JSON documents under
``configs/``: ``base.json`` holds global defaults, ``platforms.json`` is the platform registry,
and ``platforms/<id>/<page>.json`` declares the steps of one page flow. This module reproduces
that merge contract on top of the current project layout.
"""

from __future__ import annotations

import copy
import json
import re
from pathlib import Path
from typing import Any

VARIABLE_PATTERN = re.compile(r"\{([A-Za-z_][A-Za-z0-9_]*)\}")
DEFAULT_STEP_KEYS = ("delay", "retry", "timeout", "on_error")


class ConfigLoader:
    """配置加载器 - 合并 base + platform + page 配置"""

    def __init__(self, configs_dir: Path | str) -> None:
        self.configs_dir = Path(configs_dir)

    def _load_json(self, path: Path) -> dict[str, Any]:
        """Read one JSON document, returning an empty mapping when absent."""
        if not path.is_file():
            return {}
        with path.open("r", encoding="utf-8") as handle:
            data = json.load(handle)
        return data if isinstance(data, dict) else {}

    def load_base_config(self) -> dict[str, Any]:
        """Load the global base configuration (defaults, anti_detect, browser)."""
        return self._load_json(self.configs_dir / "base.json")

    def load_platform_registry(self) -> dict[str, Any]:
        """Load the platform registry (``platforms.json``)."""
        return self._load_json(self.configs_dir / "platforms.json")

    def load_platform_config(self, platform: str) -> dict[str, Any]:
        """加载平台配置"""
        return self._load_json(self.configs_dir / "platforms" / platform / "platform.json")

    def list_platform_ids(self) -> list[str]:
        """Return the platform identifiers that ship with a configuration directory."""
        root = self.configs_dir / "platforms"
        if not root.is_dir():
            return []
        return sorted(p.name for p in root.iterdir() if p.is_dir())

    def load_page_config(self, platform: str, page: str) -> dict[str, Any]:
        """加载页面配置并合并默认值"""
        page_config = self._load_json(self.configs_dir / "platforms" / platform / f"{page}.json")
        if not page_config:
            return {}
        defaults = self.load_base_config().get("defaults", {})
        merged = copy.deepcopy(page_config)
        self._apply_defaults(merged, defaults)
        platform_config = self.load_platform_config(platform)
        if platform_config:
            merged.setdefault("platform", {})
            merged["platform"] = {**platform_config, **merged.get("platform", {})}
        return merged

    def _apply_defaults(self, node: Any, defaults: dict[str, Any]) -> None:
        """递归应用默认值到步骤"""
        if not isinstance(node, dict) or not defaults:
            return
        steps = node.get("steps")
        if isinstance(steps, list):
            for step in steps:
                self._apply_step_defaults(step, defaults)
        elif isinstance(node.get("step"), dict):
            self._apply_step_defaults(node["step"], defaults)

    def _apply_step_defaults(self, step: dict[str, Any], defaults: dict[str, Any]) -> None:
        """Fill missing delay/retry/timeout/on_error and recurse into nested flows."""
        if not isinstance(step, dict):
            return
        for key in DEFAULT_STEP_KEYS:
            if key not in step and key in defaults:
                step[key] = copy.deepcopy(defaults[key])
        nested = step.get("loop")
        if isinstance(nested, dict):
            self._apply_defaults(nested, defaults)
        branch = step.get("branch")
        if isinstance(branch, dict):
            for branch_key in ("then", "else"):
                self._apply_defaults(branch.get(branch_key), defaults)

    def get_browser_config(self) -> dict[str, Any]:
        """获取浏览器配置"""
        return self.load_base_config().get("browser", {})

    def get_anti_detect_config(self) -> dict[str, Any]:
        """获取反爬配置"""
        return self.load_base_config().get("anti_detect", {})

    def get_default_delay(self) -> tuple[float, float]:
        """获取全局默认时延（defaults.delay）"""
        delay = self.load_base_config().get("defaults", {}).get("delay", {})
        try:
            minimum = float(delay.get("min", 0))
        except (TypeError, ValueError):
            minimum = 0.0
        try:
            maximum = float(delay.get("max", minimum))
        except (TypeError, ValueError):
            maximum = minimum
        if maximum < minimum:
            minimum, maximum = maximum, minimum
        return minimum, maximum

    def resolve_variables(self, text: str, variables: dict[str, Any] | None = None) -> str:
        """解析变量替换 {var}"""
        if not isinstance(text, str) or not variables:
            return text

        def replace(match: re.Match[str]) -> str:
            key = match.group(1)
            if key in variables:
                value = variables[key]
                return "" if value is None else str(value)
            return match.group(0)

        return VARIABLE_PATTERN.sub(replace, text)
