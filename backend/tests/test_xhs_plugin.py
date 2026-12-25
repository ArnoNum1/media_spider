"""Unit tests for XhsCommentsPlugin (zero real Xiaohongshu visits)."""

from __future__ import annotations

import logging
import re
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
from backend.app.plugins.xhs_comments import (
    XhsCommentsPlugin,
    XPATH_END_MARKER,
    XPATH_PARENT_MAIN_ITEMS,
)
from backend.app.spider.anti_risk import AntiRiskConfig
from backend.app.tasks.exporter import export_rows_to_excel

_IDX_RE = re.compile(r"\)\[(\d+)\]")
_ID_ATTR_RE = re.compile(r"@id='([^']+)'")


def _fast_risk() -> AntiRiskConfig:
    return AntiRiskConfig(
        action_delay_range=(0.0, 0.0),
        scroll_interval_range=(0.0, 0.0),
        scroll_post_pause_range=(0.0, 0.0),
    )


def _main(
    user: str,
    content: str,
    *,
    time_text: str = "2026-12-08",
    region: str = "广东",
    comment_id: str = "",
) -> dict:
    data = {
        "user_name": user,
        "comment_time": time_text,
        "region": region,
        "content": content,
    }
    if comment_id:
        data["comment_id"] = comment_id
    return data


def _reply(
    user: str,
    content: str,
    *,
    time_text: str = "2026-12-09",
    comment_id: str = "",
) -> dict:
    data = {"user_name": user, "comment_time": time_text, "content": content}
    if comment_id:
        data["comment_id"] = comment_id
    return data


def _is_main_xpath(xpath: str) -> bool:
    return xpath.rstrip().endswith(
        "/div[contains(@class,'comment-item') and not(contains(@class,'comment-item-sub'))]"
    )


def _is_sub_xpath(xpath: str) -> bool:
    return xpath.rstrip().endswith("//div[contains(@class,'comment-item-sub')]")


def test_xhs_plugin_phase_a_and_phase_b_flow(monkeypatch) -> None:
    """Phase A: lazy-load main comments until THE END; Phase B: expand & collect replies."""
    plugin = XhsCommentsPlugin(max_end_wait_rounds=2)
    logs: list[tuple[str, str]] = []

    state: dict = {
        "url": "",
        "scrolls": {},
        "scroll_args": [],
        "calls": [],
        "parents": {},
        "replies": {},
        "show_more": {},
        "end": {},
    }

    def _idx_for(xpath: str, url: str) -> int:
        m = _ID_ATTR_RE.search(xpath)
        if m and m.group(1).startswith("main-"):
            return int(m.group(1).split("-", 1)[1]) - 1
        m = _IDX_RE.search(xpath)
        return int(m.group(1)) - 1 if m else 0

    # note1: 1 parent initially; scroll #1 loads parent 2; scroll #2 shows THE END.
    # note2: 1 parent; scroll #1 shows THE END.
    def goto(self, url: str, timeout: float = 30.0) -> bool:
        state["url"] = url
        state["scrolls"][url] = 0
        if url == "file:///note1.html":
            state["parents"][url] = [_main("用户A", "主评论内容A")]
            state["replies"][url] = [
                [_reply("回复者A1", "回复内容A1")],
            ]
            state["show_more"][url] = [True]
        else:
            state["parents"][url] = [_main("用户C", "主评论内容C")]
            state["replies"][url] = [
                [_reply("回复者C1", "回复内容C1")],
            ]
            state["show_more"][url] = [False]
        state["end"][url] = False
        return True

    class FakeSpider:
        anti_risk = MagicMock(config=_fast_risk())

        def goto(self, url: str, timeout: float = 30.0) -> bool:
            return goto(self, url, timeout)

        def wait(self, seconds=1.0) -> None:
            pass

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

        def scroll(self, pixels=500, direction="down"):
            url = state["url"]
            state["scrolls"][url] += 1
            state["scroll_args"].append(pixels)
            n = state["scrolls"][url]
            if url == "file:///note1.html":
                if n == 1:
                    state["parents"][url].append(_main("用户B", "主评论内容B"))
                    state["replies"][url].append([_reply("回复者B1", "回复内容B1")])
                    state["show_more"][url].append(False)
                elif n >= 2:
                    state["end"][url] = True
            else:
                state["end"][url] = True
            return {"scroll_top": 0, "scroll_height": 0, "client_height": 0, "reached_bottom": False}

        def extract_list(self, xpath: str, attr: str | None = None):
            url = state["url"]
            parents = state["parents"][url]
            if attr == "id":
                if _is_main_xpath(xpath):
                    return [f"main-{k + 1}" for k in range(len(parents))]
                if _is_sub_xpath(xpath):
                    idx = _idx_for(xpath, url)
                    return [f"reply-{idx + 1}-{j + 1}" for j in range(len(state["replies"][url][idx]))]
                return []
            if "show-more" in xpath:
                idx = _idx_for(xpath, url)
                return ["展开 2 条回复"] if state["show_more"][url][idx] else []
            if "parent-comment" in xpath:
                return ["p"] * len(parents)
            return []

        def exists(self, xpath: str, timeout: float = 0.0) -> bool:
            url = state["url"]
            if xpath == XPATH_END_MARKER:
                return bool(state["end"].get(url))
            return False

        def click(self, xpath: str, timeout: float = 6.0) -> bool:
            url = state["url"]
            if "show-more" in xpath:
                idx = _idx_for(xpath, url)
                state["replies"][url][idx].extend(
                    [
                        _reply(f"回复者{idx + 1}-2", f"回复内容{idx + 1}-2"),
                        _reply(f"回复者{idx + 1}-3", f"回复内容{idx + 1}-3"),
                    ]
                )
                state["show_more"][url][idx] = False
                return True
            return False

        def extract_table(self, row_xpath: str, columns: dict[str, str]):
            url = state["url"]
            idx = _idx_for(row_xpath, url)
            if _is_sub_xpath(row_xpath):
                return [dict(x) for x in state["replies"][url][idx]]
            if _is_main_xpath(row_xpath):
                return [dict(state["parents"][url][idx])]
            return []

    monkeypatch.setattr("backend.app.plugins.xhs_comments.SpiderFramework", lambda: FakeSpider())

    ctx = PluginContext(
        urls=["file:///note1.html", "file:///note2.html"],
        log_callback=lambda lvl, msg: logs.append((lvl, msg)),
        stop_check=lambda: False,
        url_cooldown_range=(0.0, 0.0),
    )
    rows = plugin.run(ctx)

    # note1: 2 mains + (3 replies for parent1 after expand + 1 reply for parent2)
    # note2: 1 main + 1 reply
    assert len(rows) == 8, rows
    note1_rows = [r for r in rows if r["note_url"] == "file:///note1.html"]
    note2_rows = [r for r in rows if r["note_url"] == "file:///note2.html"]
    assert len(note1_rows) == 6
    assert len(note2_rows) == 2

    mains = [r for r in rows if r["comment_type"] == "主评论"]
    replies = [r for r in rows if r["comment_type"] == "回复评论"]
    assert [m["user_name"] for m in mains] == ["用户A", "用户B", "用户C"]
    assert all(m["parent_content"] == "" for m in mains)
    assert mains[0]["region"] == "广东"
    assert mains[0]["comment_time"] == "2026-12-08"
    assert [r["content"] for r in replies] == [
        "回复内容A1",
        "回复内容1-2",
        "回复内容1-3",
        "回复内容B1",
        "回复内容C1",
    ]
    assert replies[0]["parent_content"] == "主评论内容A"
    assert replies[0]["region"] == ""
    assert replies[1]["parent_content"] == "主评论内容A"
    assert replies[3]["parent_content"] == "主评论内容B"
    assert replies[4]["parent_content"] == "主评论内容C"

    # Original configuration through the framework switches
    assert ("set_delay", 2.0, 4.0) in state["calls"]
    assert ("set_scroll_cooldown", 20, (60.0, 120.0)) in state["calls"]
    # Phase A always scrolls the page straight to the bottom
    assert state["scroll_args"] and all(a == "bottom" for a in state["scroll_args"])
    # note1 round 1 had new rows but no THE END -> reset_cooldown_backoff()
    assert any(c[0] == "reset_cooldown_backoff" for c in state["calls"])

    messages = [m for _, m in logs]
    assert any("THE END" in m for m in messages)
    assert any("阶段A完成" in m for m in messages)
    assert any("本笔记采集完成" in m for m in messages)


def test_xhs_plugin_cooldown_confirm_when_no_new_and_no_the_end(monkeypatch) -> None:
    """No new rows and no THE END -> cooldown(reason=无新增时冷却确认); max rounds caps it."""
    plugin = XhsCommentsPlugin(max_scroll_rounds=3, max_end_wait_rounds=2)
    state = {"url": "", "scrolls": 0, "calls": [], "args": []}

    class FakeSpider:
        anti_risk = MagicMock(config=_fast_risk())

        def goto(self, url: str, timeout: float = 30.0) -> bool:
            state["url"] = url
            state["scrolls"] = 0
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
            state["calls"].append("raise_cooldown")

        def cooldown(self, seconds=None, reason=None) -> None:
            state["calls"].append(("cooldown", reason))

        def reset_cooldown_backoff(self) -> None:
            state["calls"].append("reset_cooldown_backoff")

        def scroll(self, pixels=500, direction="down"):
            state["scrolls"] += 1
            state["args"].append(pixels)
            return {}

        def extract_list(self, xpath: str, attr: str | None = None):
            if attr == "id":
                return ["main-1"] if _is_main_xpath(xpath) else []
            if "show-more" in xpath:
                return []
            return ["p"] if "parent-comment" in xpath else []

        def exists(self, xpath: str, timeout: float = 0.0) -> bool:
            return False  # THE END never appears (rate limited / endless feed)

        def click(self, xpath: str, timeout: float = 6.0) -> bool:
            return False

        def extract_table(self, row_xpath: str, columns: dict[str, str]):
            if _is_sub_xpath(row_xpath):
                return [_reply("回复者C1", "回复内容C1")]
            if _is_main_xpath(row_xpath):
                return [_main("用户C", "主评论内容C")]
            return []

    monkeypatch.setattr("backend.app.plugins.xhs_comments.SpiderFramework", lambda: FakeSpider())

    ctx = PluginContext(
        urls=["file:///note.html"],
        log_callback=lambda lvl, msg: None,
        stop_check=lambda: False,
        url_cooldown_range=(0.0, 0.0),
    )
    rows = plugin.run(ctx)

    # 1 main + 1 reply collected before the round cap stopped Phase A
    assert len(rows) == 2
    cooldown_calls = [c for c in state["calls"] if isinstance(c, tuple) and c[0] == "cooldown"]
    assert cooldown_calls == [("cooldown", "无新增时冷却确认"), ("cooldown", "无新增时冷却确认")]
    assert state["scrolls"] == 3
    assert all(a == "bottom" for a in state["args"])
    assert "reset_cooldown_backoff" in state["calls"]


def test_xhs_plugin_detect_block_raises_cooldown(monkeypatch) -> None:
    """Original: a block page stops the note immediately with raise_cooldown()."""
    plugin = XhsCommentsPlugin(max_end_wait_rounds=2)
    calls: list[str] = []

    class FakeSpider:
        anti_risk = MagicMock(config=_fast_risk())

        def goto(self, url: str, timeout: float = 30.0) -> bool:
            return True

        def wait(self, seconds=1.0) -> None:
            pass

        def set_delay(self, *a, **kw) -> None:
            pass

        def set_scroll_cooldown(self, *a, **kw) -> None:
            pass

        def detect_block(self) -> bool:
            calls.append("detect_block")
            return True

        def raise_cooldown(self) -> None:
            calls.append("raise_cooldown")

        def cooldown(self, seconds=None, reason=None) -> None:
            calls.append("cooldown")

        def reset_cooldown_backoff(self) -> None:
            pass

        def scroll(self, pixels=500, direction="down"):
            calls.append("scroll")
            return {}

        def extract_list(self, xpath: str, attr: str | None = None):
            return []

        def exists(self, xpath: str, timeout: float = 0.0) -> bool:
            return False

        def click(self, xpath: str, timeout: float = 6.0) -> bool:
            calls.append("click")
            return False

        def extract_table(self, row_xpath: str, columns: dict[str, str]):
            calls.append("extract_table")
            return []

    monkeypatch.setattr("backend.app.plugins.xhs_comments.SpiderFramework", lambda: FakeSpider())

    ctx = PluginContext(
        urls=["file:///note.html"],
        log_callback=lambda lvl, msg: None,
        stop_check=lambda: False,
        url_cooldown_range=(0.0, 0.0),
    )
    rows = plugin.run(ctx)
    assert rows == []
    assert "detect_block" in calls
    assert "raise_cooldown" in calls
    assert "scroll" not in calls
    # Blocked in Phase A -> Phase B reply expansion / clicking must be skipped.
    assert "click" not in calls


def test_xhs_plugin_repeated_more_replies_with_transient_button_absence(monkeypatch) -> None:
    """「展开 N 条回复」 -> 「展开更多回复」 repeated clicks; button briefly disappearing
    after a click must not be treated as completion prematurely."""
    plugin = XhsCommentsPlugin(max_end_wait_rounds=1, expand_confirm_wait=0.0)
    logs: list[tuple[str, str]] = []
    state = {
        "stage": 0,  # 0: 展开 5 条回复; 1/2: 展开更多回复; 3: all loaded (no button)
        "clicks": 0,
        "hidden_checks": 0,
        "replies": [_reply("回复者1", "回复内容1", comment_id="reply-1")],
        "extract_calls": 0,
    }

    class FakeSpider:
        anti_risk = MagicMock(config=_fast_risk())

        def goto(self, url: str, timeout: float = 30.0) -> bool:
            state["stage"] = 0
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

        def scroll(self, pixels=500, direction="down"):
            return {}

        def extract_list(self, xpath: str, attr: str | None = None):
            if attr == "id":
                return ["comment-m1"] if _is_main_xpath(xpath) else []
            if "show-more" in xpath:
                if state["hidden_checks"] > 0:
                    state["hidden_checks"] -= 1
                    return []
                if state["stage"] == 0:
                    return ["展开 5 条回复"]
                if state["stage"] < 3:
                    return ["展开更多回复"]
                return []
            if "parent-comment" in xpath:
                return ["p"]
            return []

        def exists(self, xpath: str, timeout: float = 0.0) -> bool:
            return xpath == XPATH_END_MARKER

        def click(self, xpath: str, timeout: float = 6.0) -> bool:
            if "show-more" not in xpath:
                return False
            state["clicks"] += 1
            state["stage"] += 1
            new_no = state["stage"] + 1
            state["replies"].append(
                _reply(f"回复者{new_no}", f"回复内容{new_no}", comment_id=f"reply-{new_no}")
            )
            if state["stage"] == 1:
                # Simulate the button being detached briefly while XHS re-renders.
                state["hidden_checks"] = 1
            return True

        def extract_table(self, row_xpath: str, columns: dict[str, str]):
            if _is_sub_xpath(row_xpath):
                return [dict(r) for r in state["replies"]]
            if _is_main_xpath(row_xpath):
                return [
                    _main(
                        "主评论用户",
                        "主评论内容",
                        comment_id="comment-m1",
                    )
                ]
            return []

    monkeypatch.setattr("backend.app.plugins.xhs_comments.SpiderFramework", lambda: FakeSpider())
    ctx = PluginContext(
        urls=["file:///note.html"],
        log_callback=lambda lvl, msg: logs.append((lvl, msg)),
        stop_check=lambda: False,
        url_cooldown_range=(0.0, 0.0),
    )
    rows = plugin.run(ctx)

    reply_rows = [r for r in rows if r["comment_type"] == "回复评论"]
    assert [r["content"] for r in reply_rows] == [
        "回复内容1",
        "回复内容2",
        "回复内容3",
        "回复内容4",
    ]
    assert state["clicks"] == 3
    messages = [m for _, m in logs]
    assert any("展开 5 条回复" in m for m in messages)
    assert any("展开更多回复" in m for m in messages)
    assert any("回复采集完毕" in m for m in messages)


def test_xhs_plugin_expand_rounds_safety_cap(monkeypatch) -> None:
    """A never-ending 「展开更多回复」 button is stopped by the safety cap with a WARN."""
    plugin = XhsCommentsPlugin(max_end_wait_rounds=1, max_expand_rounds=2, expand_confirm_wait=0.0)
    logs: list[tuple[str, str]] = []
    state = {"clicks": 0, "replies": [_reply("回复者1", "回复内容1", comment_id="r-1")]}

    class FakeSpider:
        anti_risk = MagicMock(config=_fast_risk())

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

        def scroll(self, pixels=500, direction="down"):
            return {}

        def extract_list(self, xpath: str, attr: str | None = None):
            if attr == "id":
                return ["main-1"] if _is_main_xpath(xpath) else []
            if "show-more" in xpath:
                return ["展开更多回复"]
            return ["p"] if "parent-comment" in xpath else []

        def exists(self, xpath: str, timeout: float = 0.0) -> bool:
            return xpath == XPATH_END_MARKER

        def click(self, xpath: str, timeout: float = 6.0) -> bool:
            state["clicks"] += 1
            n = state["clicks"] + 1
            state["replies"].append(_reply(f"回复者{n}", f"回复内容{n}", comment_id=f"r-{n}"))
            return True

        def extract_table(self, row_xpath: str, columns: dict[str, str]):
            if _is_sub_xpath(row_xpath):
                return [dict(r) for r in state["replies"]]
            if _is_main_xpath(row_xpath):
                return [_main("主评论用户", "主评论内容", comment_id="main-1")]
            return []

    monkeypatch.setattr("backend.app.plugins.xhs_comments.SpiderFramework", lambda: FakeSpider())
    ctx = PluginContext(
        urls=["file:///note.html"],
        log_callback=lambda lvl, msg: logs.append((lvl, msg)),
        stop_check=lambda: False,
        url_cooldown_range=(0.0, 0.0),
    )
    rows = plugin.run(ctx)

    assert state["clicks"] == 2
    reply_rows = [r for r in rows if r["comment_type"] == "回复评论"]
    assert len(reply_rows) == 3  # initial + 2 clicks
    assert any("安全上限" in m for _, m in logs)


def test_xhs_plugin_phase_a_final_extraction_after_the_end(monkeypatch) -> None:
    """New main comments loaded together with THE END must be extracted before Phase A exits."""
    plugin = XhsCommentsPlugin(max_end_wait_rounds=1, expand_confirm_wait=0.0)
    logs: list[tuple[str, str]] = []
    state = {"parents": [_main("用户1", "内容1", comment_id="m-1"), _main("用户2", "内容2", comment_id="m-2")], "end": False, "scrolled": False}

    class FakeSpider:
        anti_risk = MagicMock(config=_fast_risk())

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

        def scroll(self, pixels=500, direction="down"):
            if not state["scrolled"]:
                state["scrolled"] = True
                # A late lazy-loaded main comment appears together with THE END.
                state["parents"].append(_main("用户3", "内容3", comment_id="m-3"))
                state["end"] = True
            return {}

        def extract_list(self, xpath: str, attr: str | None = None):
            if attr == "id":
                return [p["comment_id"] for p in state["parents"]] if _is_main_xpath(xpath) else []
            if "show-more" in xpath:
                return []
            return ["p"] * len(state["parents"]) if "parent-comment" in xpath else []

        def exists(self, xpath: str, timeout: float = 0.0) -> bool:
            return xpath == XPATH_END_MARKER and bool(state["end"])

        def click(self, xpath: str, timeout: float = 6.0) -> bool:
            return False

        def extract_table(self, row_xpath: str, columns: dict[str, str]):
            if _is_sub_xpath(row_xpath):
                return []
            if _is_main_xpath(row_xpath):
                m = _ID_ATTR_RE.search(row_xpath)
                cid = m.group(1) if m else ""
                return [dict(p) for p in state["parents"] if p["comment_id"] == cid]
            return []

    monkeypatch.setattr("backend.app.plugins.xhs_comments.SpiderFramework", lambda: FakeSpider())
    ctx = PluginContext(
        urls=["file:///note.html"],
        log_callback=lambda lvl, msg: logs.append((lvl, msg)),
        stop_check=lambda: False,
        url_cooldown_range=(0.0, 0.0),
    )
    rows = plugin.run(ctx)

    mains = [r for r in rows if r["comment_type"] == "主评论"]
    assert [m["user_name"] for m in mains] == ["用户1", "用户2", "用户3"]
    assert any("补充提取主评论 1 条" in m for _, m in logs)


def test_xhs_plugin_id_iteration_survives_dom_reorder_and_warn_skip(monkeypatch) -> None:
    """Phase B resolves parents by stable id even after DOM reorder; an empty main is warned."""
    plugin = XhsCommentsPlugin(max_end_wait_rounds=1, expand_confirm_wait=0.0)
    logs: list[tuple[str, str]] = []
    parents = [
        {"id": "m-a", "main": _main("用户A", "主评论A"), "replies": [_reply("回复A", "回复内容A", comment_id="ra")]},
        {"id": "m-b", "main": _main("用户B", "主评论B"), "replies": [_reply("回复B", "回复内容B", comment_id="rb")]},
        {"id": "m-c", "main": _main("用户C", ""), "replies": []},
    ]
    state = {"reordered": False}

    class FakeSpider:
        anti_risk = MagicMock(config=_fast_risk())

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

        def scroll(self, pixels=500, direction="down"):
            return {}

        def _parent_for(self, xpath: str):
            m = _ID_ATTR_RE.search(xpath)
            cid = m.group(1) if m else ""
            for p in parents:
                if p["id"] == cid:
                    return p
            return None

        def extract_list(self, xpath: str, attr: str | None = None):
            if attr == "id":
                return [p["id"] for p in parents] if _is_main_xpath(xpath) else []
            if "show-more" in xpath:
                return []
            return ["p"] * len(parents) if "parent-comment" in xpath else []

        def exists(self, xpath: str, timeout: float = 0.0) -> bool:
            return xpath == XPATH_END_MARKER

        def click(self, xpath: str, timeout: float = 6.0) -> bool:
            return False

        def extract_table(self, row_xpath: str, columns: dict[str, str]):
            p = self._parent_for(row_xpath)
            if _is_sub_xpath(row_xpath):
                if p is None:
                    return []
                if p["id"] == "m-a" and not state["reordered"]:
                    # Simulate DOM reorder after expanding the first thread.
                    state["reordered"] = True
                    parents.reverse()
                return [dict(r) for r in p["replies"]]
            if _is_main_xpath(row_xpath):
                return [dict(p["main"])] if p is not None else []
            return []

    monkeypatch.setattr("backend.app.plugins.xhs_comments.SpiderFramework", lambda: FakeSpider())
    ctx = PluginContext(
        urls=["file:///note.html"],
        log_callback=lambda lvl, msg: logs.append((lvl, msg)),
        stop_check=lambda: False,
        url_cooldown_range=(0.0, 0.0),
    )
    rows = plugin.run(ctx)

    reply_rows = [r for r in rows if r["comment_type"] == "回复评论"]
    assert {(r["content"], r["parent_content"]) for r in reply_rows} == {
        ("回复内容A", "主评论A"),
        ("回复内容B", "主评论B"),
    }
    messages = [m for _, m in logs]
    assert any("跳过回复展开" in m and "主评论内容为空" in m for m in messages)


def test_xhs_plugin_skips_other_platform_url(monkeypatch) -> None:
    plugin = XhsCommentsPlugin(max_end_wait_rounds=1, expand_confirm_wait=0.0)
    logs: list[tuple[str, str]] = []
    state = {"visited": []}

    class FakeSpider:
        anti_risk = MagicMock(config=_fast_risk())

        def goto(self, url: str, timeout: float = 30.0) -> bool:
            state["visited"].append(url)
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

        def scroll(self, pixels=500, direction="down"):
            return {}

        def extract_list(self, xpath: str, attr: str | None = None):
            if attr == "id":
                return ["m-1"] if _is_main_xpath(xpath) else []
            if "show-more" in xpath:
                return []
            return ["p"] if "parent-comment" in xpath else []

        def exists(self, xpath: str, timeout: float = 0.0) -> bool:
            return xpath == XPATH_END_MARKER

        def click(self, xpath: str, timeout: float = 6.0) -> bool:
            return False

        def extract_table(self, row_xpath: str, columns: dict[str, str]):
            if _is_sub_xpath(row_xpath):
                return []
            if _is_main_xpath(row_xpath):
                return [_main("用户A", "主评论A", comment_id="m-1")]
            return []

    monkeypatch.setattr("backend.app.plugins.xhs_comments.SpiderFramework", lambda: FakeSpider())
    ctx = PluginContext(
        urls=["https://v.douyin.com/EXAMPLE123/", "file:///note.html"],
        log_callback=lambda lvl, msg: logs.append((lvl, msg)),
        stop_check=lambda: False,
        url_cooldown_range=(0.0, 0.0),
    )
    rows = plugin.run(ctx)

    assert state["visited"] == ["file:///note.html"]
    assert len([r for r in rows if r["comment_type"] == "主评论"]) == 1
    assert any("跳过非小红书链接" in m for _, m in logs)


def test_xhs_excel_export_columns(tmp_path: Path) -> None:
    out_xlsx = tmp_path / "exports" / "test_xhs.xlsx"
    sample_rows = [
        {
            "note_url": "file:///note.html",
            "user_name": "用户A",
            "comment_time": "2026-12-08",
            "region": "广东",
            "comment_type": "主评论",
            "content": "主评论内容A",
            "parent_content": "",
            "collected_at": "2026-12-15 11:00:00",
            "comment_id": "comment-main-a",
        },
        {
            "note_url": "file:///note.html",
            "user_name": "回复者A1",
            "comment_time": "2026-12-09",
            "region": "",
            "comment_type": "回复评论",
            "content": "回复内容A1",
            "parent_content": "主评论内容A",
            "collected_at": "2026-12-15 11:00:00",
            "comment_id": "comment-reply-a1",
        },
    ]
    export_rows_to_excel(
        sample_rows,
        columns=XhsCommentsPlugin.meta.export_columns,
        output_path=out_xlsx,
        sheet_name="小红书评论",
    )
    assert out_xlsx.is_file()
    wb = load_workbook(out_xlsx)
    ws = wb.active
    assert ws is not None
    assert [ws.cell(1, c).value for c in range(1, 9)] == [
        "笔记链接",
        "用户名称",
        "时间",
        "地区",
        "类型",
        "评论内容",
        "所属主评论",
        "采集时间",
    ]
    assert ws.cell(2, 2).value == "用户A"
    assert ws.cell(2, 5).value == "主评论"
    assert ws.cell(2, 7).value in (None, "")
    assert ws.cell(3, 5).value == "回复评论"
    assert ws.cell(3, 7).value == "主评论内容A"
    wb.close()


def test_plugins_endpoint_lists_xhs_comments(tmp_path: Path) -> None:
    paths = resolve_app_paths(runtime_dir=tmp_path)
    app = create_app(paths=paths, settings=Settings())
    try:
        with TestClient(app) as client:
            res = client.get("/api/plugins")
            assert res.status_code == 200
            plugins = res.json()["plugins"]
            assert any(
                p["id"] == "xhs_comments" and p["platform"] == "xhs" for p in plugins
            ), plugins
    finally:
        root_logger = logging.getLogger()
        for handler in list(root_logger.handlers):
            root_logger.removeHandler(handler)
            handler.close()
