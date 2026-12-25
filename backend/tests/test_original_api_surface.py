"""Fidelity tests for the restored original MediaSpider framework surface.

The original MediaSpider framework only shipped as compiled .pyc inside the
executable. These tests pin the restored public surface (method names taken from
the original bytecode), the original scroll semantics (page + internal container
JS, edge loop, CSS-selector containers) and the configuration action vocabulary
that the bundled platform configs rely on.

Everything here is mocked or file:// based - no real website is contacted.
"""

from __future__ import annotations

import ast
import inspect
import json
from pathlib import Path
from unittest.mock import MagicMock

from backend.app.engine.step_executor import StepExecutor
from backend.app.spider.anti_risk import AntiRiskConfig
from backend.app.spider.context import spider_runtime
from backend.app.spider.framework import SpiderFramework

PROJECT_ROOT = Path(__file__).resolve().parents[2]
CONFIG_DIR = PROJECT_ROOT / "configs"

# Every public/private method of the original SpiderFramework (from the original
# .pyc bytecode, see reference/_extract/_blueprint/api-surface.txt).
ORIGINAL_FRAMEWORK_API = (
    "__init__ stop _check_stopped _browser_alive set_driver_provider "
    "set_default_headers set_log_callback _log set_delay _apply_delay "
    "_scroll_guard _mark_scrolled set_scroll_cooldown _maybe_cooldown cooldown "
    "detect_block raise_cooldown reset_cooldown_backoff _sleep_interruptible "
    "goto click click_text input wait keyboard exists exists_text extract "
    "push_value _write_value excel_init excel_newline save_excel get_data scroll "
    "scroll_container inspect switch_tab get_current_handle close_tab "
    "extract_list extract_table extract_item excel_switch_sheet close"
).split()

FAST_RISK = AntiRiskConfig(
    action_delay_range=(0.0, 0.0),
    scroll_interval_range=(0.0, 0.0),
    scroll_post_pause_range=(0.0, 0.0),
    scroll_batch_size=1000,
    scroll_cooldown_range=(0.0, 0.0),
    liveness_poll_interval=0.01,
    legacy_scroll_step_delay_range=(0.0, 0.0),
    legacy_scroll_back_delay_range=(0.0, 0.0),
    legacy_scroll_settle_range=(0.0, 0.0),
)


def _spider(driver: MagicMock) -> SpiderFramework:
    with spider_runtime(driver, anti_risk=FAST_RISK):
        return SpiderFramework()


def _page_driver() -> MagicMock:
    """Mock driver answering the page-level JS calls used by the restored scroll."""
    driver = MagicMock()

    def execute_script(script: str, *args: object) -> object:
        if "reached_bottom" in script and "scrollHeight" in script:
            return {
                "scroll_top": 2200,
                "scroll_height": 3000,
                "client_height": 800,
                "reached_bottom": True,
                "reached_top": False,
            }
        if "scrollHeight" in script:
            return 3000
        return True

    driver.execute_script.side_effect = execute_script
    return driver


def test_original_framework_api_surface_is_complete() -> None:
    missing = [
        name
        for name in ORIGINAL_FRAMEWORK_API
        if not hasattr(SpiderFramework, name)
    ]
    assert not missing, f"原版框架 API 缺失: {missing}"


def test_original_framework_signature_compatibility() -> None:
    """Callers of the original API must keep working with the restored signatures."""
    assert "unit" in inspect.signature(SpiderFramework.set_delay).parameters
    assert "seconds" in inspect.signature(SpiderFramework.cooldown).parameters
    assert "reason" in inspect.signature(SpiderFramework.cooldown).parameters
    assert "every" in inspect.signature(SpiderFramework.set_scroll_cooldown).parameters
    assert "direction" in inspect.signature(SpiderFramework.scroll).parameters
    assert "direction" in inspect.signature(SpiderFramework.scroll_container).parameters
    assert "columns" in inspect.signature(SpiderFramework.extract_item).parameters
    assert isinstance(
        inspect.getattr_static(SpiderFramework, "set_driver_provider"), classmethod
    )


def test_scroll_bottom_uses_original_page_js_and_edge_loop() -> None:
    driver = _page_driver()
    spider = _spider(driver)
    telemetry = spider.scroll("bottom")

    scripts = [call.args[0] for call in driver.execute_script.call_args_list]
    legacy_js = [s for s in scripts if "c.scrollTop += delta" in s]
    assert legacy_js, "scroll() 未使用原版页面滚动 JS（应同时滚动内部容器）"
    assert telemetry["reached_bottom"] is True
    # The original scrolls segment by segment until the edge is really reached.
    legacy_calls = [
        call for call in driver.execute_script.call_args_list
        if "c.scrollTop += delta" in call.args[0]
    ]
    assert len(legacy_calls) >= 1


def test_scroll_pixels_uses_segmented_steps() -> None:
    driver = _page_driver()
    spider = _spider(driver)
    spider.scroll(600)

    legacy_calls = [
        call for call in driver.execute_script.call_args_list
        if "c.scrollTop += delta" in call.args[0]
    ]
    deltas = [call.args[1] for call in legacy_calls]
    forward = [delta for delta in deltas if delta > 0]
    backward = [delta for delta in deltas if delta < 0]
    # 600px split into 150-300px segments -> at least two forward segments.
    assert len(forward) >= 2
    # The original may insert a backward "hesitation" step (20-50px, ~20% chance).
    assert all(20 <= abs(delta) <= 50 for delta in backward)


def test_scroll_container_accepts_css_selector_and_bottom_mode() -> None:
    driver = MagicMock()
    driver.execute_script.return_value = True
    spider = _spider(driver)

    telemetry = spider.scroll_container('[class*="comments--"]', "bottom")
    assert telemetry["scrolled"] is True

    container_calls = [
        call for call in driver.execute_script.call_args_list
        if "querySelectorAll" in call.args[0] and len(call.args) == 4
    ]
    assert container_calls, "CSS 容器滚动未走原版 querySelectorAll 路径"
    script, selector, mode, delta = container_calls[0].args
    assert selector == '[class*="comments--"]'
    assert mode == "bottom"
    assert delta == 0


def test_scroll_container_accepts_xpath() -> None:
    driver = MagicMock()
    driver.execute_script.return_value = True
    element = MagicMock()
    driver.find_elements.return_value = [element]
    spider = _spider(driver)

    telemetry = spider.scroll_container("//div[@id='comment-container']", 500)
    assert telemetry["scrolled"] is True
    scripts = [call.args[0] for call in driver.execute_script.call_args_list]
    assert any("scrollBy" in s for s in scripts)


def test_extract_item_returns_single_row_dict() -> None:
    driver = MagicMock()
    driver.execute_script.return_value = {"用户名称": "张三", "评论内容": "好评"}
    spider = _spider(driver)

    row = spider.extract_item(
        "(//div[contains(@class,'Comment--')])[3]",
        {"用户名称": ".//span", "评论内容": ".//div"},
    )
    assert row == {"用户名称": "张三", "评论内容": "好评"}
    # No navigation and no HTTP request - pure DOM read.
    driver.get.assert_not_called()


def test_extract_item_returns_empty_dict_when_missing() -> None:
    driver = MagicMock()
    driver.execute_script.return_value = None
    spider = _spider(driver)

    assert spider.extract_item("//div[@id='nope']", {"a": "."}) == {}


def test_scroll_propagates_stop_signal() -> None:
    """The stop flag must not be swallowed by the legacy "scroll failed" handler."""
    import pytest

    from backend.app.spider.context import TaskStoppedError

    driver = _page_driver()
    with spider_runtime(driver, anti_risk=FAST_RISK, stop_check=lambda: True):
        spider = SpiderFramework()
        with pytest.raises(TaskStoppedError):
            spider.scroll("bottom")


def test_stop_check_raises_task_stopped_error() -> None:
    driver = MagicMock()
    with spider_runtime(driver, anti_risk=FAST_RISK, stop_check=lambda: True):
        spider = SpiderFramework()
        try:
            spider._check_stopped()
        except Exception as exc:  # noqa: BLE001 - the concrete type is checked below
            assert type(exc).__name__ == "TaskStoppedError"
        else:  # pragma: no cover - guard for the negative case
            raise AssertionError("停止标志为真时 _check_stopped 应抛出异常")


def test_every_config_action_has_an_executor_handler() -> None:
    """The bundled platform configs must not reference an unimplemented action."""
    source = (PROJECT_ROOT / "backend" / "app" / "engine" / "step_executor.py").read_text(
        encoding="utf-8"
    )
    tree = ast.parse(source)
    handlers: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Assign) and any(
            isinstance(t, ast.Name) and t.id == "handlers" for t in node.targets
        ):
            if isinstance(node.value, ast.Dict):
                for key in node.value.keys:
                    if isinstance(key, ast.Constant) and isinstance(key.value, str):
                        handlers.add(key.value)
    assert handlers, "未能从 step_executor.py 解析出动作表"

    used: set[str] = set()

    def walk(node: object) -> None:
        if isinstance(node, dict):
            for key, value in node.items():
                if key == "action" and isinstance(value, str):
                    used.add(value)
                walk(value)
        elif isinstance(node, list):
            for item in node:
                walk(item)

    for path in CONFIG_DIR.rglob("*.json"):
        walk(json.loads(path.read_text(encoding="utf-8")))

    assert used, "配置目录中未解析到任何 action"
    missing = sorted(used - handlers)
    assert not missing, f"配置使用了未实现的动作: {missing}（执行器动作表: {sorted(handlers)}）"


def test_scroll_action_is_implemented() -> None:
    framework = MagicMock()
    executor = StepExecutor(framework)
    executor._action_scroll({"direction": "down", "distance": 500}, {}, {})
    framework.scroll.assert_called_once_with(500, "down")

    framework.reset_mock()
    executor._action_scroll({"distance": "bottom"}, {}, {})
    framework.scroll.assert_called_once_with("bottom", "down")
