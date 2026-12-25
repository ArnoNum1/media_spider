"""Unit tests for JdCommentsPlugin (zero real JD visits)."""

from __future__ import annotations

import logging
import sys
from pathlib import Path
from unittest.mock import MagicMock

from fastapi.testclient import TestClient
from openpyxl import load_workbook

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from backend.app.core.config import Settings
from backend.app.core.paths import resolve_app_paths
from backend.app.main import create_app
from backend.app.plugins.base import PluginContext
from backend.app.plugins.jd_comments import (
    JdCommentsPlugin,
    XPATH_FOLD_BOTTOM,
    XPATH_FOLD_FILTER,
    XPATH_FOLD_HOVER,
    XPATH_OVERLAY,
    XPATH_SCROLL_VIRTUOSO,
    XPATH_VIEW_ALL_BTN,
    parse_jd_count,
)
from backend.app.spider.anti_risk import AntiRiskConfig
from backend.app.tasks.exporter import export_rows_to_excel


def test_parse_jd_count() -> None:
    assert parse_jd_count("1") == 1
    assert parse_jd_count("12") == 12
    assert parse_jd_count("1,234") == 1234
    assert parse_jd_count("1.2万") == 12000
    assert parse_jd_count("回复") == 0
    assert parse_jd_count("有用") == 0
    assert parse_jd_count("") == 0


def test_jd_plugin_original_semantics_flow(monkeypatch) -> None:
    """Multi-URL loop, dedupe, filter-fold click, bottom hint, 8-empty + cooldown confirm."""
    plugin = JdCommentsPlugin(
        max_no_new_scrolls=8,
        anti_risk_config=AntiRiskConfig(
            action_delay_range=(0.0, 0.0),
            scroll_interval_range=(0.0, 0.0),
            scroll_post_pause_range=(0.0, 0.0),
        ),
        url_cooldown_range=(0.0, 0.0),
    )
    logs: list[tuple[str, str]] = []

    row_a = {
        "nickname": "j***3",
        "user_tag": "该店铺购买≥2次",
        "comment_time": "12-08",
        "sku": "花生酱与巧克力",
        "content": "很棒啊 花生巧克力奶味十足",
        "merchant_reply": "",
        "reply_count": "1",
        "like_count": "有用",
    }
    row_b = {
        "nickname": "Q***4",
        "user_tag": "该店铺购买≥10次",
        "comment_time": "12-08",
        "sku": "凝脂奶油草莓",
        "content": "奶味十足，像吃浓缩的奶粉",
        "merchant_reply": "感谢您的支持与喜爱",
        "reply_count": "0",
        "like_count": "有用",
    }
    row_c = {
        "nickname": "z101_充实x3544",
        "user_tag": "",
        "comment_time": "11-03",
        "sku": "巧克力与榛子",
        "content": "很好的冰淇淋，口感细腻",
        "merchant_reply": "",
        "reply_count": "回复",
        "like_count": "有用",
    }
    row_d = {
        "nickname": "用户D",
        "user_tag": "",
        "comment_time": "11-01",
        "sku": "规格D",
        "content": "第二条链接的首屏评论",
        "merchant_reply": "",
        "reply_count": "回复",
        "like_count": "有用",
    }

    state: dict = {
        "url": "",
        "overlay": False,
        "visible": {},
        "scrolls": {},
        "scroll_args": [],
        "calls": [],
        "filter_open": {},
        "filter_clicked": {},
        "bottom": {},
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
        driver = None

        def goto(self, url: str, timeout: float = 30.0) -> bool:
            state["url"] = url
            state["overlay"] = False
            state["scrolls"][url] = 0
            if url == "file:///item1.html":
                state["visible"].setdefault(url, [row_a])
            else:
                state["visible"].setdefault(url, [row_d])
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
            if "sku-title" in xpath:
                return f"标题-{state['url']}"
            return default

        def exists(self, xpath: str, timeout: float = 0.0) -> bool:
            url = state["url"]
            if xpath == XPATH_OVERLAY:
                return state["overlay"]
            if xpath == XPATH_VIEW_ALL_BTN:
                return not state["overlay"]
            if xpath == XPATH_SCROLL_VIRTUOSO:
                return state["overlay"]
            if xpath in (XPATH_FOLD_HOVER, XPATH_FOLD_FILTER):
                return bool(state["filter_open"].get(url)) and not bool(
                    state["filter_clicked"].get(url)
                )
            if xpath == XPATH_FOLD_BOTTOM:
                return bool(state["bottom"].get(url))
            return False

        def exists_text(self, text: str, exact: bool = False, timeout: float = 0.0) -> bool:
            return False

        def click(self, xpath: str, timeout: float = 6.0) -> bool:
            url = state["url"]
            if xpath == XPATH_VIEW_ALL_BTN:
                state["overlay"] = True
                return True
            if xpath in (XPATH_FOLD_HOVER, XPATH_FOLD_FILTER):
                state["filter_clicked"][url] = True
                state["visible"][url].append(row_c)
                return True
            return False

        def click_text(self, text: str, exact: bool = False, timeout: float = 10.0) -> bool:
            if text == "全部评价":
                state["overlay"] = True
                return True
            return False

        def scroll(self, pixels=500, direction="down"):
            state["page_scrolls"] += 1
            return {"scroll_top": 0, "scroll_height": 0, "client_height": 0, "reached_bottom": False}

        def scroll_container(self, xpath: str, distance=None, direction="down", timeout=10.0):
            url = state["url"]
            state["scrolls"][url] += 1
            state["scroll_args"].append(distance)
            n = state["scrolls"][url]
            if url == "file:///item1.html":
                if n == 1:
                    state["visible"][url].append(row_b)
                    state["filter_open"][url] = True
                elif n == 2:
                    state["bottom"][url] = True
            return {
                "scroll_top": 500 * n,
                "scroll_height": 4000,
                "client_height": 800,
                "reached_bottom": False,
                "waited_cooldown_seconds": 0.0,
                "cooldown_count": 0,
            }

        def extract_table(self, row_xpath: str, columns: dict[str, str]):
            return [dict(r) for r in state["visible"][state["url"]]]

    monkeypatch.setattr("backend.app.plugins.jd_comments.SpiderFramework", lambda: FakeSpider())

    ctx = PluginContext(
        urls=["file:///item1.html", "file:///item2.html"],
        log_callback=lambda lvl, msg: logs.append((lvl, msg)),
        stop_check=lambda: False,
        url_cooldown_range=(0.0, 0.0),
    )
    rows = plugin.run(ctx)

    # item1: row_a + row_b (scroll 1) + row_c (filter fold click) ; item2: row_d
    assert len(rows) == 4, rows
    assert [r["nickname"] for r in rows] == ["j***3", "Q***4", "z101_充实x3544", "用户D"]
    assert rows[0]["product_title"] == "标题-file:///item1.html"
    assert rows[0]["user_tag"] == "该店铺购买≥2次"
    assert rows[0]["comment_time"] == "12-08"
    assert rows[0]["sku"] == "花生酱与巧克力"
    assert rows[0]["reply_count"] == 1
    assert rows[0]["like_count"] == 0
    assert rows[1]["merchant_reply"] == "感谢您的支持与喜爱"
    assert rows[2]["reply_count"] == 0

    # JD cooling is stronger than Taobao and applied through the original switches.
    assert ("set_delay", 3.0, 6.0) in state["calls"]
    assert ("set_scroll_cooldown", 12, (90.0, 180.0)) in state["calls"]

    # item1: 2 rounds (bottom hint on round 2); item2: 1 new + 8 empty (confirm) + 8 empty (stop) = 17
    assert state["scrolls"]["file:///item1.html"] == 2
    assert state["scrolls"]["file:///item2.html"] == 17
    assert state["scroll_args"] and all(arg == "bottom" for arg in state["scroll_args"])
    assert state["page_scrolls"] == 0  # button found immediately

    cooldown_calls = [c for c in state["calls"] if c[0] == "cooldown"]
    assert cooldown_calls == [("cooldown", "到底确认前冷却")]
    assert any(c[0] == "reset_cooldown_backoff" for c in state["calls"])

    messages = [m for _, m in logs]
    assert any("过滤了参考价值不大的评价" in m for m in messages)
    assert any("判定已滚动到评论底部" in m for m in messages)
    assert any("先冷却确认是否被限流" in m for m in messages)
    assert any("确认评论已到底部" in m for m in messages)
    assert any("开始执行【京东商品评论采集】" in m for m in messages)


def test_jd_plugin_detect_block_raises_cooldown(monkeypatch) -> None:
    """Original: a block page stops the product immediately with raise_cooldown()."""
    plugin = JdCommentsPlugin(
        anti_risk_config=AntiRiskConfig(
            action_delay_range=(0.0, 0.0),
            scroll_interval_range=(0.0, 0.0),
            scroll_post_pause_range=(0.0, 0.0),
        ),
        url_cooldown_range=(0.0, 0.0),
    )
    calls: list[str] = []
    state = {"overlay": False}

    class FakeSpider:
        anti_risk = MagicMock(
            config=AntiRiskConfig(
                action_delay_range=(0.0, 0.0),
                scroll_interval_range=(0.0, 0.0),
                scroll_post_pause_range=(0.0, 0.0),
            )
        )
        driver = None

        def goto(self, url: str, timeout: float = 30.0) -> bool:
            return True

        def wait(self, seconds=1.0) -> None:
            pass

        def set_delay(self, *a, **kw) -> None:
            pass

        def set_scroll_cooldown(self, *a, **kw) -> None:
            pass

        def extract(self, xpath: str, attr=None, default: str = "") -> str:
            return "标题" if "sku-title" in xpath else default

        def exists(self, xpath: str, timeout: float = 0.0) -> bool:
            if xpath == XPATH_OVERLAY:
                return state["overlay"]
            if xpath == XPATH_VIEW_ALL_BTN:
                return not state["overlay"]
            if xpath == XPATH_SCROLL_VIRTUOSO:
                return state["overlay"]
            return False

        def exists_text(self, text: str, exact: bool = False, timeout: float = 0.0) -> bool:
            return False

        def click(self, xpath: str, timeout: float = 6.0) -> bool:
            if xpath == XPATH_VIEW_ALL_BTN:
                state["overlay"] = True
                return True
            return False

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

    monkeypatch.setattr("backend.app.plugins.jd_comments.SpiderFramework", lambda: FakeSpider())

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


def test_jd_open_all_comments_retries_click_until_overlay_appears(monkeypatch) -> None:
    """The review overlay loads lazily: a slow first click is retried, not failed."""
    plugin = JdCommentsPlugin(
        anti_risk_config=AntiRiskConfig(
            action_delay_range=(0.0, 0.0),
            scroll_interval_range=(0.0, 0.0),
            scroll_post_pause_range=(0.0, 0.0),
        ),
        url_cooldown_range=(0.0, 0.0),
        wait_scale=0.0,
        overlay_retries=3,
    )
    state = {"overlay": False, "clicks": 0}

    class FakeSpider:
        anti_risk = MagicMock(
            config=AntiRiskConfig(
                action_delay_range=(0.0, 0.0),
                scroll_interval_range=(0.0, 0.0),
                scroll_post_pause_range=(0.0, 0.0),
            )
        )
        driver = None

        def goto(self, url: str, timeout: float = 30.0) -> bool:
            return True

        def wait(self, seconds=1.0) -> None:
            pass

        def set_delay(self, *a, **kw) -> None:
            pass

        def set_scroll_cooldown(self, *a, **kw) -> None:
            pass

        def detect_block(self) -> bool:
            return False

        def raise_cooldown(self) -> None:
            pass

        def cooldown(self, seconds=None, reason=None) -> None:
            pass

        def reset_cooldown_backoff(self) -> None:
            pass

        def extract(self, xpath: str, attr=None, default: str = "") -> str:
            return "标题" if "sku-title" in xpath else default

        def exists(self, xpath: str, timeout: float = 0.0) -> bool:
            if xpath == XPATH_OVERLAY:
                return state["overlay"]
            if xpath == XPATH_VIEW_ALL_BTN:
                return not state["overlay"]
            if xpath == XPATH_SCROLL_VIRTUOSO:
                return state["overlay"]
            return False

        def exists_text(self, text: str, exact: bool = False, timeout: float = 0.0) -> bool:
            return False

        def click(self, xpath: str, timeout: float = 6.0) -> bool:
            if xpath == XPATH_VIEW_ALL_BTN:
                state["clicks"] += 1
                if state["clicks"] >= 2:  # first click was too slow to open the panel
                    state["overlay"] = True
                return True
            return False

        def click_text(self, text: str, exact: bool = False, timeout: float = 10.0) -> bool:
            return False

        def scroll(self, pixels=500, direction="down"):
            return {}

        def scroll_container(self, xpath: str, distance=None, direction="down", timeout=10.0):
            return {"reached_bottom": False}

        def extract_list(self, xpath: str):
            return []

        def extract_table(self, row_xpath: str, columns: dict[str, str]):
            return []

    monkeypatch.setattr("backend.app.plugins.jd_comments.SpiderFramework", lambda: FakeSpider())

    logs: list[str] = []
    ctx = PluginContext(
        urls=["file:///item.html"],
        log_callback=lambda lvl, msg: logs.append(msg),
        stop_check=lambda: False,
        url_cooldown_range=(0.0, 0.0),
    )
    rows = plugin.run(ctx)

    assert rows == []
    assert state["clicks"] == 2
    assert any("仍未出现评价面板" in m for m in logs)
    assert any("已进入商品评价面板" in m for m in logs)


def test_jd_excel_export_columns(tmp_path: Path) -> None:
    out_xlsx = tmp_path / "exports" / "test_jd.xlsx"
    sample_rows = [
        {
            "product_title": "PROPER 冰淇淋",
            "product_url": "file:///demo.html",
            "nickname": "j***3",
            "user_tag": "该店铺购买≥2次",
            "comment_time": "12-08",
            "sku": "花生酱与巧克力",
            "content": "很棒啊",
            "merchant_reply": "感谢支持",
            "reply_count": 1,
            "like_count": 0,
            "collected_at": "2026-12-15 10:00:00",
        }
    ]
    export_rows_to_excel(
        sample_rows,
        columns=JdCommentsPlugin.meta.export_columns,
        output_path=out_xlsx,
        sheet_name="京东评论",
    )
    assert out_xlsx.is_file()
    wb = load_workbook(out_xlsx)
    ws = wb.active
    assert ws is not None
    assert [ws.cell(1, c).value for c in range(1, 12)] == [
        "商品标题",
        "商品链接",
        "用户昵称",
        "购买标识",
        "评论时间",
        "购买规格",
        "评论内容",
        "商家回复",
        "回复数",
        "有用数",
        "采集时间",
    ]
    assert ws.cell(2, 3).value == "j***3"
    assert ws.cell(2, 9).value == 1
    wb.close()


def test_plugins_endpoint_lists_jd_comments(tmp_path: Path) -> None:
    paths = resolve_app_paths(runtime_dir=tmp_path)
    app = create_app(paths=paths, settings=Settings())
    try:
        with TestClient(app) as client:
            res = client.get("/api/plugins")
            assert res.status_code == 200
            plugins = res.json()["plugins"]
            assert any(
                p["id"] == "jd_comments" and p["platform"] == "jd" for p in plugins
            ), plugins
    finally:
        root_logger = logging.getLogger()
        for handler in list(root_logger.handlers):
            root_logger.removeHandler(handler)
            handler.close()
