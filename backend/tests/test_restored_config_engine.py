"""Restoration tests for the original MediaSpider configuration-driven layer (zero network)."""

from __future__ import annotations

import json
from pathlib import Path
from unittest.mock import MagicMock

import pytest
from fastapi.testclient import TestClient

from backend.app.core.config import Settings
from backend.app.core.paths import get_bundle_dir, resolve_app_paths
from backend.app.engine.config_loader import ConfigLoader
from backend.app.engine.selectors import css_to_xpath
from backend.app.engine.step_executor import StepExecutor, StepExecutionError
from backend.app.main import create_app
from backend.app.storage.config_sync import ensure_configs_complete

BUNDLED_CONFIGS = get_bundle_dir() / "configs"


def _loader() -> ConfigLoader:
    return ConfigLoader(BUNDLED_CONFIGS)


def test_restored_configs_cover_three_platforms() -> None:
    assert (BUNDLED_CONFIGS / "base.json").is_file()
    assert (BUNDLED_CONFIGS / "platforms.json").is_file()
    loader = _loader()
    assert loader.list_platform_ids() == ["jd", "taobao", "xhs"]
    for platform_id in loader.list_platform_ids():
        platform_dir = BUNDLED_CONFIGS / "platforms" / platform_id
        names = {path.name for path in platform_dir.glob("*.json")}
        assert {"platform.json", "search.json", "comments.json", "export_template.json"} <= names


def test_config_loader_merges_base_defaults_into_steps() -> None:
    loader = _loader()
    raw = json.loads(
        (BUNDLED_CONFIGS / "platforms" / "taobao" / "comments.json").read_text(encoding="utf-8")
    )
    raw_steps = raw["steps"]
    assert raw_steps, "taobao comments config must declare steps"
    # The raw document leaves some steps without a delay, so the merge must fill them in.
    assert any("delay" not in step for step in raw_steps)

    page = loader.load_page_config("taobao", "comments")
    steps = page["steps"]
    assert steps[0]["action"] == "goto"
    assert "timeout" in steps[0]
    base_delay = loader.load_base_config()["defaults"]["delay"]
    merged_without_delay = [step for step in steps if "delay" in step]
    assert len(merged_without_delay) == len(steps)
    inherited = next(step["delay"] for step in steps if step["id"] == "step_3")
    assert inherited == base_delay


def test_config_loader_resolves_variables() -> None:
    loader = _loader()
    assert loader.resolve_variables("{url}", {"url": "file:///demo.html"}) == "file:///demo.html"
    assert loader.resolve_variables("{unknown}", {}) == "{unknown}"
    assert loader.get_default_delay() == (2.0, 5.0)


def test_css_to_xpath_translates_restored_selectors() -> None:
    assert css_to_xpath(".tb-detail-hd h1") == (
        "//*[contains(concat(' ', normalize-space(@class), ' '), ' tb-detail-hd ')]//h1"
    )
    assert css_to_xpath("#main") == "//*[@id='main']"
    assert css_to_xpath("div > span") == "//div/span"
    assert css_to_xpath("//already/xpath") == "//already/xpath"


def _fake_framework() -> MagicMock:
    framework = MagicMock()
    framework.goto.return_value = True
    framework.click.return_value = True
    framework.input.return_value = True
    framework.exists.return_value = True
    framework.extract.side_effect = lambda xpath, attr=None, default="": {
        "//*[@id='title']": "示例商品",
    }.get(xpath, "")
    framework.extract_table.return_value = []
    return framework


def test_step_executor_runs_config_driven_steps() -> None:
    framework = _fake_framework()
    executor = StepExecutor(framework, config_loader=_loader())
    steps = [
        {"id": "s1", "action": "goto", "params": {"url": "file:///item.html"}},
        {"id": "s2", "action": "click", "params": {"selector": "#reviews"}},
        {
            "id": "s3",
            "action": "extract",
            "params": {"fields": {"title": {"selector": "#title", "type": "text"}}},
        },
        {
            "id": "s4",
            "action": "save",
            "params": {"fields": {"商品标题": "{title}"}},
        },
    ]
    rows = executor.execute_steps(steps)
    assert framework.goto.call_args.args[0] == "file:///item.html"
    assert framework.click.call_args.args[0] == "//*[@id='reviews']"
    assert rows == [{"商品标题": "示例商品"}]


def test_step_executor_error_policy_skip_and_abort() -> None:
    framework = _fake_framework()
    framework.click.side_effect = RuntimeError("元素不可点击")
    executor = StepExecutor(framework, config_loader=_loader())
    steps = [{"id": "s1", "action": "click", "params": {"selector": "#x"}, "on_error": "skip"}]
    assert executor.execute_steps(steps) == []

    failing = [{"id": "s1", "action": "click", "params": {"selector": "#x"}, "on_error": "abort"}]
    with pytest.raises(StepExecutionError):
        executor.execute_steps(failing)


def test_step_executor_branch_conditions_and_flags() -> None:
    framework = _fake_framework()
    executor = StepExecutor(framework, config_loader=_loader())
    assert executor._evaluate_condition("5", ">", "3") is True
    assert executor._evaluate_condition("abc", "contains", "b") is True
    assert executor._evaluate_condition("abc", "==", "abc") is True
    assert executor._evaluate_condition("abc", "!=", "abd") is True
    assert executor._evaluate_condition("2", "<=", "2") is True

    executor.execute_steps(
        [
            {"id": "f1", "action": "flag", "params": {"variable": "n", "operation": "increment"}},
            {
                "id": "b1",
                "action": "branch",
                "params": {"variable": "n", "operator": ">", "value": "0"},
            },
        ]
    )
    assert executor.variables["n"] == 1
    assert executor.variables["__branch_result"] is True


def test_config_sync_preserves_user_edits_but_refreshes_registry(tmp_path: Path) -> None:
    user_dir = tmp_path / "configs"
    assert ensure_configs_complete(BUNDLED_CONFIGS, user_dir) > 0
    assert (user_dir / "platforms" / "taobao" / "comments.json").is_file()

    edited = user_dir / "platforms" / "taobao" / "comments.json"
    edited.write_text(json.dumps({"steps": []}), encoding="utf-8")

    registry = user_dir / "platforms.json"
    registry.write_text(json.dumps({"platforms": []}), encoding="utf-8")

    ensure_configs_complete(BUNDLED_CONFIGS, user_dir)
    assert json.loads(edited.read_text(encoding="utf-8")) == {"steps": []}
    assert "淘宝" in registry.read_text(encoding="utf-8")


def test_config_api_exposes_restored_surface(tmp_path: Path) -> None:
    paths = resolve_app_paths(runtime_dir=tmp_path)
    app = create_app(paths=paths, settings=Settings())
    with TestClient(app) as client:
        base = client.get("/api/config/base")
        assert base.status_code == 200
        assert "defaults" in base.json()

        platforms = client.get("/api/config/platforms")
        assert platforms.status_code == 200
        ids = {item["id"] for item in platforms.json()["platforms"]}
        assert {"taobao", "jd", "xhs"} <= ids

        page = client.get("/api/config/platforms/taobao/pages/comments")
        assert page.status_code == 200
        assert page.json()["steps"]

        missing = client.get("/api/config/platforms/taobao/pages/nope")
        assert missing.status_code == 404


def test_smart_scroll_scrolls_until_end_indicator() -> None:
    framework = _fake_framework()
    framework.exists_text.return_value = False
    executor = StepExecutor(framework, config_loader=_loader())
    executor.execute_steps(
        [
            {
                "id": "s1",
                "action": "smart_scroll",
                "params": {"container": ".rate-grid", "max_attempts": 3},
            }
        ]
    )
    assert framework.scroll_container.call_count == 3

    stopping = _fake_framework()
    stopping.exists_text.return_value = True
    executor2 = StepExecutor(stopping, config_loader=_loader())
    executor2.execute_steps(
        [
            {
                "id": "s1",
                "action": "smart_scroll",
                "params": {
                    "container": ".rate-grid",
                    "max_attempts": 5,
                    "end_indicator": "此用户没有填写评价",
                },
            }
        ]
    )
    assert stopping.scroll_container.call_count == 0
