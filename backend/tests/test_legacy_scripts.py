"""Contract tests for the restored legacy plugin scripts and the restored framework surface.

The original plugin scripts talk to a real Taobao/Xiaohongshu page, so they are never executed
here (project discipline: no real website requests). Instead we statically verify that every
framework API they call exists with a compatible signature, and unit-test the restored APIs
against a mocked driver.
"""

from __future__ import annotations

import ast
import inspect
from pathlib import Path
from unittest.mock import MagicMock

from openpyxl import load_workbook

from backend.app.spider.anti_risk import AntiRiskConfig
from backend.app.spider.context import spider_runtime
from backend.app.spider.framework import KEYS, SpiderFramework

LEGACY_DIR = Path(__file__).resolve().parents[1] / "app" / "plugins" / "legacy"
SCRIPTS = ("taobao_comments_script.py", "xhs_comments_script.py")

FAST_RISK = AntiRiskConfig(
    action_delay_range=(0.0, 0.0),
    scroll_interval_range=(0.0, 0.0),
    scroll_post_pause_range=(0.0, 0.0),
    scroll_batch_size=1000,
    scroll_cooldown_range=(0.0, 0.0),
    liveness_poll_interval=0.01,
)


def _spider(driver: MagicMock) -> SpiderFramework:
    with spider_runtime(driver, anti_risk=FAST_RISK):
        return SpiderFramework()


def _called_attributes(path: Path) -> set[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    names: set[str] = set()
    for node in ast.walk(tree):
        if (
            isinstance(node, ast.Attribute)
            and isinstance(node.value, ast.Name)
            and node.value.id == "spider"
        ):
            names.add(node.attr)
    return names


def test_legacy_scripts_are_syntactically_valid() -> None:
    for script in SCRIPTS:
        path = LEGACY_DIR / script
        assert path.is_file(), f"缺少原版脚本 {script}"
        compile(path.read_text(encoding="utf-8"), str(path), "exec")


def test_legacy_scripts_only_use_restored_framework_apis() -> None:
    missing: dict[str, set[str]] = {}
    for script in SCRIPTS:
        called = _called_attributes(LEGACY_DIR / script)
        unknown = {name for name in called if not hasattr(SpiderFramework, name)}
        if unknown:
            missing[script] = unknown
    assert not missing, f"原版脚本调用了未实现的框架 API: {missing}"


def test_legacy_scripts_use_expected_keyword_arguments() -> None:
    signature = inspect.signature(SpiderFramework.push_value)
    assert "column" in signature.parameters
    cooldown_signature = inspect.signature(SpiderFramework.cooldown)
    assert "reason" in cooldown_signature.parameters


def test_legacy_shim_exports_framework_and_keys() -> None:
    from backend.app.plugins.legacy import spider as shim

    assert shim.SpiderFramework is SpiderFramework
    assert shim.KEYS is KEYS
    assert KEYS.Enter == KEYS.ENTER


def test_restored_delay_and_cooldown_configuration() -> None:
    spider = _spider(MagicMock())
    spider.set_delay(2, 4)
    assert spider._global_delay == (2.0, 4.0)
    spider.set_delay(500, 800, "ms")
    assert spider._global_delay == (0.5, 0.8)

    spider.set_scroll_cooldown(20, (60, 120))
    assert spider._cooldown_every == 20
    assert spider._cooldown_seconds == (60.0, 120.0)
    spider.set_scroll_cooldown(0)
    assert spider._cooldown_every == 0


def test_restored_cooldown_backoff_state() -> None:
    spider = _spider(MagicMock())
    spider._cooldown_seconds = (0.01, 0.02)
    spider.raise_cooldown()
    assert spider._cooldown_backoff == 1
    spider.raise_cooldown()
    assert spider._cooldown_backoff == 2
    spider.reset_cooldown_backoff()
    assert spider._cooldown_backoff == 0
    spider.cooldown(reason="到底确认前冷却")


def test_restored_detect_block_reads_dom_only() -> None:
    driver = MagicMock()
    driver.execute_script.return_value = "RGV587"
    spider = _spider(driver)
    assert spider.detect_block() is True
    driver.execute_script.return_value = ""
    assert spider.detect_block() is False
    # Detection must never issue a navigation or an HTTP request.
    driver.get.assert_not_called()
    driver.execute_async_script.assert_not_called()


def test_restored_excel_pipeline_writes_sheets(tmp_path: Path) -> None:
    spider = _spider(MagicMock())
    spider.excel_switch_sheet("评论", ["用户名称", "时间", "评论内容"])
    spider.push_value("用户A", column="用户名称")
    spider.push_value("2026-11-21", column="时间")
    spider.push_value("很好用", column="评论内容")
    spider.excel_newline()
    spider.push_value("用户B", column="用户名称")
    spider.push_value("2026-11-22", column="时间")
    spider.push_value("一般", column="评论内容")
    spider.excel_newline()

    rows = spider.get_data()
    assert len(rows) == 2
    assert rows[0]["用户名称"] == "用户A"

    target = tmp_path / "legacy.xlsx"
    spider.save_excel(target)
    workbook = load_workbook(target)
    sheet = workbook["评论"]
    assert sheet.max_row == 3
    assert [sheet.cell(2, column).value for column in range(1, 4)] == [
        "用户A",
        "2026-11-21",
        "很好用",
    ]
    workbook.close()


def test_restored_push_value_falls_back_to_header_order() -> None:
    spider = _spider(MagicMock())
    spider.excel_init(["甲", "乙"])
    spider.push_value("1")
    spider.push_value("2")
    assert spider._current_row == {"甲": "1", "乙": "2"}
