"""Unit tests for TaobaoCommentsPlugin, Excel exporter, and task/records APIs (zero real sites)."""

from __future__ import annotations

import logging
from pathlib import Path
from unittest.mock import MagicMock

from fastapi.testclient import TestClient
from openpyxl import load_workbook

from backend.app.core.config import Settings
from backend.app.core.paths import resolve_app_paths
from backend.app.main import create_app
from backend.app.plugins.base import PluginContext
from backend.app.plugins.taobao_comments import (
    TaobaoCommentsPlugin,
    parse_count,
    parse_meta_time_and_sku,
)
from backend.app.spider.anti_risk import AntiRiskConfig
from backend.app.tasks.exporter import export_rows_to_excel


def test_parse_meta_time_and_sku_and_counts() -> None:
    dt, sku = parse_meta_time_and_sku("2026年11月4日已购：【极夜黑】单电池版 / 标准套装")
    assert dt == "2026年11月4日"
    assert sku == "【极夜黑】单电池版 / 标准套装"

    dt2, sku2 = parse_meta_time_and_sku("2026-10-30")
    assert dt2 == "2026-10-30"
    assert sku2 == ""

    assert parse_count("0") == 0
    assert parse_count("12") == 12
    assert parse_count("1.2万") == 12000
    assert parse_count("") == 0


def _row_a() -> dict:
    return {
        "username": "用户A",
        "meta_raw": "2026年11月4日已购：极夜黑",
        "content": "续航不错",
        "append_content": "",
        "comment_count": "2",
        "like_count": "5",
    }


def _row_b() -> dict:
    return {
        "username": "用户B",
        "meta_raw": "2026年11月5日已购：冰川白",
        "content": "画质清晰",
        "append_content": "用了一周还是很稳",
        "comment_count": "1",
        "like_count": "3",
    }


def _row_c() -> dict:
    return {
        "username": "用户C",
        "meta_raw": "2026年11月6日已购：标准版",
        "content": "物流很快",
        "append_content": "",
        "comment_count": "0",
        "like_count": "1",
    }


def test_taobao_plugin_original_semantics_flow(monkeypatch) -> None:
    """Original semantics: scroll to bottom, 8 empty rounds -> cooldown confirm -> stop."""
    plugin = TaobaoCommentsPlugin(max_no_new_scrolls=8)
    logs: list[tuple[str, str]] = []

    url_batches = {
        "file:///item1.html": [[_row_a()], [_row_a(), _row_b()]],
        "file:///item2.html": [[_row_c()]],
    }

    state: dict = {
        "url": "",
        "extract_idx": 0,
        "scrolls_for_url": {},
        "scroll_args": [],
        "calls": [],
        "drawer_open": False,
        "page_scrolls": 0,
    }

    class FakeSpider:
        anti_risk = MagicMock(
            config=AntiRiskConfig(
                action_delay_range=(0.0, 0.0),
                scroll_interval_range=(0.0, 0.0),
                scroll_post_pause_range=(0.0, 0.0),
            )
        )

        def goto(self, url: str, timeout: float = 30.0) -> bool:
            state["url"] = url
            state["extract_idx"] = 0
            state["scrolls_for_url"][url] = 0
            state["drawer_open"] = False
            return True

        def wait(self, seconds=1.0) -> None:
            pass

        # --- original framework switches ---
        def set_delay(self, min_delay, max_delay=None, unit="seconds") -> None:
            state["calls"].append(("set_delay", min_delay, max_delay))

        def set_scroll_cooldown(self, every, seconds=None) -> None:
            state["calls"].append(("set_scroll_cooldown", every, seconds))

        def detect_block(self) -> bool:
            state["calls"].append(("detect_block",))
            return False

        def raise_cooldown(self) -> None:
            state["calls"].append(("raise_cooldown",))

        def cooldown(self, seconds=None, reason=None) -> None:
            state["calls"].append(("cooldown", reason))

        def reset_cooldown_backoff(self) -> None:
            state["calls"].append(("reset_cooldown_backoff",))

        def extract(self, xpath: str, attr=None, default: str = "") -> str:
            if "h1" in xpath:
                return f"标题-{state['url']}"
            return default

        def exists(self, xpath: str, timeout: float = 0.0) -> bool:
            # The fold check must come first: the fold xpath embeds the container
            # xpath and therefore also contains 'overflow-y: scroll'.
            if "foldInfoContent--" in xpath:
                # No fold banner on item1 (tests the 8-empty + confirm stop);
                # fold banner present on item2 (stops early).
                return state["url"] == "file:///item2.html" and state["drawer_open"]
            if "ShowButton--" in xpath:
                return not state["drawer_open"]
            if "overflow-y: scroll" in xpath:
                return state["drawer_open"]
            return False

        def exists_text(self, text: str, exact: bool = False, timeout: float = 0.0) -> bool:
            return False

        def click(self, xpath: str, timeout: float = 6.0) -> bool:
            if "ShowButton--" in xpath:
                state["drawer_open"] = True
                return True
            return False

        def click_text(self, text: str, exact: bool = False, timeout: float = 10.0) -> bool:
            return False

        def scroll(self, pixels=500, direction="down"):
            state["page_scrolls"] += 1
            return {"scroll_top": 0, "scroll_height": 0, "client_height": 0, "reached_bottom": False}

        def scroll_container(self, xpath: str, distance=None, direction="down", timeout=10.0):
            state["scrolls_for_url"][state["url"]] += 1
            state["scroll_args"].append(distance)
            return {
                "scroll_top": 500,
                "scroll_height": 1000,
                "client_height": 500,
                "reached_bottom": True,
                "waited_cooldown_seconds": 0.0,
                "cooldown_count": 0,
            }

        def extract_table(self, row_xpath: str, columns: dict[str, str]):
            batches = url_batches[state["url"]]
            idx = min(state["extract_idx"], len(batches) - 1)
            state["extract_idx"] += 1
            return batches[idx]

    monkeypatch.setattr("backend.app.plugins.taobao_comments.SpiderFramework", lambda: FakeSpider())

    ctx = PluginContext(
        urls=["file:///item1.html", "file:///item2.html"],
        log_callback=lambda lvl, msg: logs.append((lvl, msg)),
        stop_check=lambda: False,
        url_cooldown_range=(0.0, 0.0),
    )
    rows = plugin.run(ctx)

    # 2 unique comments from item1 + 1 from item2
    assert len(rows) == 3
    assert rows[0]["username"] == "用户A"
    assert rows[0]["sku"] == "极夜黑"
    assert rows[0]["comment_count"] == 2
    assert rows[0]["like_count"] == 5
    assert "【追评】用了一周还是很稳" in rows[1]["content"]
    assert rows[2]["username"] == "用户C"

    # Original cooling configuration is applied through the framework switches.
    assert ("set_delay", 2.0, 4.0) in state["calls"]
    assert ("set_scroll_cooldown", 20, (60.0, 120.0)) in state["calls"]

    # item1: 2 rounds with new rows + 8 empty rounds (confirm) + 8 empty rounds (stop) = 18
    assert state["scrolls_for_url"]["file:///item1.html"] == 18
    # item2: 1 round with new row + 1 empty round stopped by the fold banner
    assert state["scrolls_for_url"]["file:///item2.html"] == 2
    # Every scroll jumps the comment container straight to the bottom (original 'bottom').
    assert state["scroll_args"] and all(arg == "bottom" for arg in state["scroll_args"])
    # The button was found immediately, so no page scroll was needed.
    assert state["page_scrolls"] == 0

    # Cooldown confirmation happened exactly once, before concluding the bottom.
    cooldown_calls = [c for c in state["calls"] if c[0] == "cooldown"]
    assert cooldown_calls == [("cooldown", "到底确认前冷却")]
    assert any(c[0] == "detect_block" for c in state["calls"])
    assert any(c[0] == "reset_cooldown_backoff" for c in state["calls"])

    messages = [m for _, m in logs]
    assert any("先冷却确认是否被限流" in m for m in messages)
    assert any("确认评论已到底部" in m for m in messages)
    assert any("底部折叠提示" in m for m in messages)


def test_taobao_plugin_scrolls_page_to_find_view_all_button(monkeypatch) -> None:
    """Original: scroll(500) + wait(1) up to 8 rounds until the button appears."""
    plugin = TaobaoCommentsPlugin(max_no_new_scrolls=8)
    state = {"checks": 0, "page_scrolls": 0}

    class FakeSpider:
        anti_risk = MagicMock(
            config=AntiRiskConfig(
                action_delay_range=(0.0, 0.0),
                scroll_interval_range=(0.0, 0.0),
                scroll_post_pause_range=(0.0, 0.0),
            )
        )

        def goto(self, url: str, timeout: float = 30.0) -> bool:
            return True

        def wait(self, seconds=1.0) -> None:
            pass

        def set_delay(self, *a, **kw) -> None:
            pass

        def set_scroll_cooldown(self, *a, **kw) -> None:
            pass

        def extract(self, xpath: str, attr=None, default: str = "") -> str:
            return "标题" if "h1" in xpath else default

        def exists(self, xpath: str, timeout: float = 0.0) -> bool:
            if "ShowButton--" in xpath:
                state["checks"] += 1
                return state["checks"] > 2
            if "overflow-y: scroll" in xpath:
                return state["checks"] > 2
            return False

        def exists_text(self, text: str, exact: bool = False, timeout: float = 0.0) -> bool:
            return False

        def click(self, xpath: str, timeout: float = 6.0) -> bool:
            return True

        def click_text(self, text: str, exact: bool = False, timeout: float = 10.0) -> bool:
            return False

        def scroll(self, pixels=500, direction="down"):
            state["page_scrolls"] += 1
            return {"scroll_top": 0, "scroll_height": 0, "client_height": 0, "reached_bottom": False}

        def detect_block(self) -> bool:
            return True  # stop right after the drawer opens

        def raise_cooldown(self) -> None:
            pass

        def cooldown(self, seconds=None, reason=None) -> None:
            pass

        def reset_cooldown_backoff(self) -> None:
            pass

        def scroll_container(self, xpath: str, distance=None, direction="down", timeout=10.0):
            return {"scroll_top": 0, "scroll_height": 0, "client_height": 0, "reached_bottom": False}

        def extract_table(self, row_xpath: str, columns: dict[str, str]):
            return []

    monkeypatch.setattr("backend.app.plugins.taobao_comments.SpiderFramework", lambda: FakeSpider())

    ctx = PluginContext(
        urls=["file:///item.html"],
        log_callback=lambda lvl, msg: None,
        stop_check=lambda: False,
        url_cooldown_range=(0.0, 0.0),
    )
    rows = plugin.run(ctx)
    assert rows == []
    assert state["page_scrolls"] == 2  # scrolled twice, then the button appeared


def test_taobao_plugin_detect_block_raises_cooldown(monkeypatch) -> None:
    """Original: a block page stops the product immediately with raise_cooldown()."""
    plugin = TaobaoCommentsPlugin(max_no_new_scrolls=8)
    calls: list[str] = []

    class FakeSpider:
        anti_risk = MagicMock(
            config=AntiRiskConfig(
                action_delay_range=(0.0, 0.0),
                scroll_interval_range=(0.0, 0.0),
                scroll_post_pause_range=(0.0, 0.0),
            )
        )
        drawer_open = False

        def goto(self, url: str, timeout: float = 30.0) -> bool:
            return True

        def wait(self, seconds=1.0) -> None:
            pass

        def set_delay(self, *a, **kw) -> None:
            pass

        def set_scroll_cooldown(self, *a, **kw) -> None:
            pass

        def extract(self, xpath: str, attr=None, default: str = "") -> str:
            return "标题" if "h1" in xpath else default

        def exists(self, xpath: str, timeout: float = 0.0) -> bool:
            if "ShowButton--" in xpath:
                return True
            if "overflow-y: scroll" in xpath:
                return self.drawer_open
            return False

        def exists_text(self, text: str, exact: bool = False, timeout: float = 0.0) -> bool:
            return False

        def click(self, xpath: str, timeout: float = 6.0) -> bool:
            self.drawer_open = True
            return True

        def click_text(self, text: str, exact: bool = False, timeout: float = 10.0) -> bool:
            return False

        def scroll(self, pixels=500, direction="down"):
            return {}

        def detect_block(self) -> bool:
            calls.append("detect_block")
            return True

        def raise_cooldown(self) -> None:
            calls.append("raise_cooldown")

        def cooldown(self, seconds=None, reason=None) -> None:
            calls.append("cooldown")

        def reset_cooldown_backoff(self) -> None:
            pass

        def scroll_container(self, xpath: str, distance=None, direction="down", timeout=10.0):
            calls.append("scroll_container")
            return {"reached_bottom": False}

        def extract_table(self, row_xpath: str, columns: dict[str, str]):
            return []

    monkeypatch.setattr("backend.app.plugins.taobao_comments.SpiderFramework", lambda: FakeSpider())

    ctx = PluginContext(
        urls=["file:///item.html"],
        log_callback=lambda lvl, msg: None,
        stop_check=lambda: False,
        url_cooldown_range=(0.0, 0.0),
    )
    rows = plugin.run(ctx)
    assert rows == []
    assert "detect_block" in calls
    assert "raise_cooldown" in calls
    assert "scroll_container" not in calls


def test_excel_export_and_records_api(tmp_path: Path) -> None:
    out_xlsx = tmp_path / "exports" / "test_taobao.xlsx"
    sample_rows = [
        {
            "product_title": "运动相机",
            "product_url": "file:///demo.html",
            "username": "卡**蒿",
            "comment_time": "2026年10月21日",
            "sku": "极夜黑单电池版",
            "content": "直出色彩高级",
            "comment_count": 1,
            "like_count": 3,
            "collected_at": "2026-11-26 20:20:00",
        }
    ]
    export_rows_to_excel(
        sample_rows,
        columns=TaobaoCommentsPlugin.meta.export_columns,
        output_path=out_xlsx,
        sheet_name="淘宝评论",
    )
    assert out_xlsx.is_file()

    wb = load_workbook(out_xlsx)
    ws = wb.active
    assert ws is not None
    assert [ws.cell(1, c).value for c in range(1, 10)] == [
        "商品标题",
        "商品链接",
        "用户名",
        "评论时间",
        "购买SKU",
        "评论内容",
        "评论数",
        "点赞数",
        "采集时间",
    ]
    assert ws.cell(2, 3).value == "卡**蒿"
    assert ws.cell(2, 7).value == 1
    assert ws.cell(2, 8).value == 3
    wb.close()


def test_plugins_endpoint_lists_taobao_comments(tmp_path: Path) -> None:
    paths = resolve_app_paths(runtime_dir=tmp_path)
    app = create_app(paths=paths, settings=Settings())
    try:
        with TestClient(app) as client:
            res = client.get("/api/plugins")
            assert res.status_code == 200
            plugins = res.json()["plugins"]
            assert any(p["id"] == "taobao_comments" and p["platform"] == "taobao" for p in plugins)
    finally:
        root_logger = logging.getLogger()
        for handler in list(root_logger.handlers):
            root_logger.removeHandler(handler)
            handler.close()
