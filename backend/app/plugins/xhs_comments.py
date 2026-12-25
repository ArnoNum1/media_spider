"""Xiaohongshu note comment scraping plugin built on SpiderFramework.

Ported from the original scripts/xhs_comments.py with the same collection semantics
and hardened against real-page DOM behaviour:

  - set_delay(2, 4) + set_scroll_cooldown(20, (60, 120))
  - Phase A - load all main comments:
      scroll the whole page to the bottom (scroll('bottom') segmented scroll);
      main comments are tracked by their stable comment id (fallback: positional);
      after THE END shows up, one final extraction pass is done before leaving Phase A
      so the last lazy-loaded batch is never missed;
      after scrolling, poll for the 「- THE END -」 marker (div.end-container):
        * THE END shows up     -> final extraction -> leave Phase A
        * not within max wait  -> new rows this round: reset_cooldown_backoff(), keep scrolling
                                  no new rows this round: cooldown(reason="无新增时冷却确认")
      guard rails from the original: detect_block() -> raise_cooldown() and stop the note;
      max_scroll_rounds (200) prevent endless loops.
  - Phase B - expand and collect replies:
      for every main comment (resolved by stable id), read the visible replies
      (div.comment-item-sub), then click 「展开 N 条回复」 / 「展开更多回复」 (div.show-more)
      repeatedly: Xiaohongshu only reveals a few replies per click and keeps the
      button with the text 「展开更多回复」 until everything is expanded;
      each click keeps the normal 5-10s action wait, then replies are re-extracted and
      deduplicated by reply comment id (fallback: main/user/content); when the button
      disappears, two no-change confirmations are required before declaring complete;
      expand rounds have a 500-round safety cap (WARN when hit).

Sheet columns (original): 用户名称 / 时间 / 地区 / 类型(主评论|回复评论) / 评论内容 / 所属主评论.
A reply row fills 「所属主评论」 with its main comment's content; a main comment row leaves it empty.
"""

from __future__ import annotations

import random
from dataclasses import replace
from typing import Any
from urllib.parse import urlparse

from backend.app.browser.exceptions import BrowserClosedError
from backend.app.core.timezone import format_cst_display
from backend.app.plugins.base import BasePlugin, PluginContext, PluginMeta
from backend.app.spider.anti_risk import AntiRiskController
from backend.app.spider.context import TaskStoppedError
from backend.app.spider.framework import SpiderFramework

# Original selectors (scripts/xhs_comments.py)
XPATH_PARENT_COMMENT = "//div[contains(@class,'parent-comment')]"
XPATH_END_MARKER = "//div[contains(@class,'end-container')]"

_MAIN_ITEM_PREDICATE = (
    "contains(@class,'comment-item') and not(contains(@class,'comment-item-sub'))"
)
# Direct main-comment element of every parent-comment wrapper (used to read stable ids).
XPATH_PARENT_MAIN_ITEMS = f"{XPATH_PARENT_COMMENT}/div[{_MAIN_ITEM_PREDICATE}]"

MAIN_FIELDS: dict[str, str] = {
    "user_name": ".//div[contains(@class,'author')]/a[contains(@class,'name')]",
    "comment_time": ".//div[contains(@class,'date')]/span[1]",
    "region": ".//span[contains(@class,'location')]",
    "content": ".//div[contains(@class,'content')]//span[contains(@class,'note-text')]",
    "comment_id": "./@id",
}
REPLY_FIELDS: dict[str, str] = {
    "user_name": ".//div[contains(@class,'author')]/a[contains(@class,'name')]",
    "comment_time": ".//div[contains(@class,'date')]/span[1]",
    "content": ".//div[contains(@class,'content')]//span[contains(@class,'note-text')]",
    "comment_id": "./@id",
}

# Original script pacing: spider.set_delay(2, 4) + spider.set_scroll_cooldown(20, (60, 120))
ORIGINAL_DELAY_RANGE: tuple[float, float] = (2.0, 4.0)
ORIGINAL_COOLDOWN_EVERY = 20
ORIGINAL_COOLDOWN_RANGE: tuple[float, float] = (60.0, 120.0)

# Disables the AntiRiskController's own batch cooldown (the long cooldown is driven
# by set_scroll_cooldown / _maybe_cooldown like in the original framework).
_DISABLED_BATCH_SIZE = 1_000_000

ORIGINAL_MAX_SCROLL_ROUNDS = 200
ORIGINAL_MAX_END_WAIT_ROUNDS = 30
ORIGINAL_MAX_EXPAND_ROUNDS = 60
# Safety cap for repeated 「展开更多回复」 clicks (real threads can have hundreds of replies
# and only ~5 replies are revealed per click).
SAFE_MAX_EXPAND_ROUNDS = 500
# Wait (seconds, before wait_scale) used when confirming that no more replies are loading.
EXPAND_CONFIRM_WAIT = 2.0

# Other platforms' short/long link hosts that are obviously not Xiaohongshu notes.
_OTHER_PLATFORM_HOSTS = (
    "douyin.com",
    "iesdouyin.com",
    "taobao.com",
    "tmall.com",
    "jd.com",
    "pinduoduo.com",
    "yangkeduo.com",
    "weibo.com",
    "bilibili.com",
    "kuaishou.com",
    "zhihu.com",
)


def _xpath_literal(value: str) -> str:
    """Return a safe XPath string literal for attribute matching."""
    if "'" not in value:
        return f"'{value}'"
    if '"' not in value:
        return f'"{value}"'
    pieces: list[str] = []
    for idx, part in enumerate(value.split("'")):
        if idx:
            pieces.append('"\'"')
        pieces.append(f"'{part}'")
    return "concat(" + ", ".join(pieces) + ")"


def _other_platform_host(url: str) -> str | None:
    """Return the host when the URL clearly belongs to another platform."""
    try:
        host = (urlparse(url).hostname or "").lower()
    except Exception:
        return None
    if not host:
        return None
    if host.endswith("xiaohongshu.com") or host.endswith("xhslink.com"):
        return None
    for domain in _OTHER_PLATFORM_HOSTS:
        if host == domain or host.endswith("." + domain):
            return host
    return None


class XhsCommentsPlugin(BasePlugin):
    """Collects all comments (main + replies) from one or more Xiaohongshu notes."""

    meta = PluginMeta(
        id="xhs_comments",
        name="小红书笔记评论采集",
        platform="xhs",
        description=(
            "访问小红书笔记页，滚动到底加载全部主评论（以「- THE END -」标记判定到底），"
            "再逐个展开「展开 N 条回复 / 展开更多回复」采集回复评论，按主评论/回复评论写入同一张表；"
            "内置大小冷却、风控拦截检测与无新增时的冷却确认。"
        ),
        version="1.0.0",
        url_hint="请输入小红书笔记页 URL（https://www.xiaohongshu.com/explore/xxxx，每行一条）",
        export_columns=(
            ("note_url", "笔记链接"),
            ("user_name", "用户名称"),
            ("comment_time", "时间"),
            ("region", "地区"),
            ("comment_type", "类型"),
            ("content", "评论内容"),
            ("parent_content", "所属主评论"),
            ("collected_at", "采集时间"),
        ),
    )

    def __init__(
        self,
        *,
        delay_range: tuple[float, float] = ORIGINAL_DELAY_RANGE,
        cooldown_every: int = ORIGINAL_COOLDOWN_EVERY,
        cooldown_range: tuple[float, float] = ORIGINAL_COOLDOWN_RANGE,
        max_scroll_rounds: int = ORIGINAL_MAX_SCROLL_ROUNDS,
        max_end_wait_rounds: int = ORIGINAL_MAX_END_WAIT_ROUNDS,
        max_expand_rounds: int = SAFE_MAX_EXPAND_ROUNDS,
        expand_confirm_wait: float = EXPAND_CONFIRM_WAIT,
        wait_scale: float = 1.0,
        # Waits that give the browser time to load (5-10s after page load / clicks).
        page_wait_range: tuple[float, float] = (5.0, 10.0),
        action_wait_range: tuple[float, float] = (5.0, 10.0),
    ) -> None:
        self.delay_range = tuple(delay_range)
        self.cooldown_every = max(0, int(cooldown_every))
        self.cooldown_range = tuple(cooldown_range)
        self.max_scroll_rounds = max(1, int(max_scroll_rounds))
        self.max_end_wait_rounds = max(1, int(max_end_wait_rounds))
        self.max_expand_rounds = max(1, int(max_expand_rounds))
        self.expand_confirm_wait = max(0.0, float(expand_confirm_wait))
        self.wait_scale = max(0.0, float(wait_scale))
        self.page_wait_range = tuple(page_wait_range)
        self.action_wait_range = tuple(action_wait_range)

    def _w(self, seconds):
        """Scale waits for fast local tests; accepts a number or a (min, max) range."""
        if isinstance(seconds, (tuple, list)):
            low, high = float(seconds[0]), float(seconds[1])
            return (max(0.0, low) * self.wait_scale, max(low, high) * self.wait_scale)
        return max(0.0, float(seconds)) * self.wait_scale

    # ------------------------------------------------------------------
    # DOM helpers: stable main-comment references
    # ------------------------------------------------------------------
    @staticmethod
    def _ref_key(ref: tuple[str, Any]) -> str:
        return f"{ref[0]}:{ref[1]}"

    def _parent_refs(self, spider: SpiderFramework) -> list[tuple[str, Any]]:
        """Return stable references for all currently loaded parent comments.

        Prefer real comment ids (div.comment-item[id^='comment-']) so DOM
        re-rendering / reply expansion cannot shift positional indexes; fall back
        to positional indexes when a page has no ids.
        """
        ids: list[str] = []
        try:
            raw_ids = spider.extract_list(XPATH_PARENT_MAIN_ITEMS, attr="id")
            ids = [str(x or "").strip() for x in (raw_ids or [])]
        except (BrowserClosedError, TaskStoppedError):
            raise
        except Exception:
            ids = []
        try:
            count = len(spider.extract_list(XPATH_PARENT_COMMENT))
        except (BrowserClosedError, TaskStoppedError):
            raise
        except Exception:
            return []
        if (
            count > 0
            and len(ids) == count
            and all(ids)
            and len(set(ids)) == len(ids)
        ):
            return [("id", cid) for cid in ids]
        return [("pos", i) for i in range(1, count + 1)]

    @staticmethod
    def _anchor_for_ref(ref: tuple[str, Any]) -> str:
        if ref[0] == "id":
            literal = _xpath_literal(str(ref[1]))
            return (
                f"{XPATH_PARENT_COMMENT}"
                f"[./div[{_MAIN_ITEM_PREDICATE} and @id={literal}]]"
            )
        return f"({XPATH_PARENT_COMMENT})[{ref[1]}]"

    @staticmethod
    def _main_xpath_for_anchor(anchor: str) -> str:
        return f"{anchor}/div[{_MAIN_ITEM_PREDICATE}]"

    @staticmethod
    def _sub_xpath_for_anchor(anchor: str) -> str:
        return f"{anchor}//div[contains(@class,'comment-item-sub')]"

    @staticmethod
    def _show_more_xpath_for_anchor(anchor: str) -> str:
        return f"{anchor}//div[contains(@class,'show-more')]"

    @staticmethod
    def _show_more_text(spider: SpiderFramework, xpath: str) -> str:
        try:
            texts = spider.extract_list(xpath)
        except (BrowserClosedError, TaskStoppedError):
            raise
        except Exception:
            return ""
        for text in texts or []:
            value = (text or "").strip()
            if value:
                return value
        return ""

    @staticmethod
    def _is_expand_label(text: str) -> bool:
        if not text:
            return False
        return ("展开" in text or "更多回复" in text) and "收起" not in text

    # ------------------------------------------------------------------
    # Main loop
    # ------------------------------------------------------------------
    def run(self, ctx: PluginContext) -> list[dict[str, Any]]:
        spider = SpiderFramework()

        # Original semantics: global delay + batch long cooldown via the framework's
        # legacy switches. The AntiRiskController keeps only the small cadence; its own
        # batch cooldown is disabled so the long cooldown is not slept twice.
        try:
            base_cfg = replace(
                spider.anti_risk.config,
                scroll_batch_size=_DISABLED_BATCH_SIZE,
                scroll_cooldown_range=(0.0, 0.0),
            )
            spider.anti_risk = AntiRiskController(base_cfg)
        except Exception:
            pass
        try:
            spider.set_delay(self.delay_range[0], self.delay_range[1])
        except Exception:
            pass
        try:
            spider.set_scroll_cooldown(self.cooldown_every, self.cooldown_range)
        except Exception:
            pass

        all_rows: list[dict[str, Any]] = []
        total_urls = len(ctx.urls)

        ctx.log(
            f"开始执行【{self.meta.name}】，待采集链接共 {total_urls} 条"
            f"（全局时延={self.delay_range[0]:.0f}-{self.delay_range[1]:.0f}s，"
            f"大冷却=每{self.cooldown_every}次滚动休眠"
            f"{self.cooldown_range[0]:.0f}-{self.cooldown_range[1]:.0f}s，"
            f"展开安全上限={self.max_expand_rounds}轮）"
        )

        for idx, raw_url in enumerate(ctx.urls, start=1):
            if ctx.should_stop():
                ctx.log("收到停止指令，中止后续链接采集", level="WARN")
                break

            url = raw_url.strip()
            if not url:
                continue

            other_host = _other_platform_host(url)
            if other_host:
                ctx.log(
                    f"[{idx}/{total_urls}] 跳过非小红书链接（{other_host}）: {url}",
                    level="WARN",
                )
                continue

            ctx.log(f"[{idx}/{total_urls}] 正在访问笔记页面: {url}")
            try:
                note_rows = self._collect_single_note(spider, ctx, url, len(all_rows))
                all_rows.extend(note_rows)
                ctx.report_rows(len(all_rows))
                ctx.log(
                    f"[{idx}/{total_urls}] 本笔记采集完成，新增 {len(note_rows)} 条"
                    f"（累计 {len(all_rows)} 条）",
                    level="SUCCESS",
                )
            except BrowserClosedError as exc:
                ctx.log(
                    f"浏览器连接已断开，保留已采集的 {len(all_rows)} 条并结束任务: {exc}",
                    level="WARN",
                )
                ctx.abort(str(exc))
                break
            except TaskStoppedError as exc:
                ctx.log(
                    f"收到停止指令，保留已采集的 {len(all_rows)} 条并结束任务: {exc}",
                    level="WARN",
                )
                ctx.abort(f"用户已停止任务: {exc}")
                break
            except Exception as exc:
                ctx.log(f"[{idx}/{total_urls}] 笔记采集异常，已跳过该链接: {exc}", level="ERROR")

            # Inter-URL cooldown to avoid rapid page-jump risk triggers.
            if idx < total_urls and not ctx.should_stop():
                low, high = ctx.url_cooldown_range
                if high > 0:
                    gap = random.uniform(low, high)
                    ctx.log(f"切换下一条笔记链接前冷却 {gap:.1f} 秒...")
                    self._sleep_with_stop(spider, ctx, gap)

        ctx.log(f"全部链接处理完毕，共采集 {len(all_rows)} 条", level="SUCCESS")
        return all_rows

    def _sleep_with_stop(self, spider: SpiderFramework, ctx: PluginContext, seconds: float) -> None:
        remaining = max(0.0, seconds)
        while remaining > 0:
            if ctx.should_stop():
                return
            step = min(0.5, remaining)
            spider.wait(step)
            remaining -= step

    # ------------------------------------------------------------------
    # Per-note collection (original collect_comments)
    # ------------------------------------------------------------------
    def _collect_single_note(
        self,
        spider: SpiderFramework,
        ctx: PluginContext,
        note_url: str,
        existing_total: int,
    ) -> list[dict[str, Any]]:
        loaded = spider.goto(note_url, timeout=30.0)
        if not loaded:
            ctx.log("页面加载达到 30 秒上限，已停止加载并继续尝试解析", level="WARN")
        spider.wait(self._w(self.page_wait_range))

        collected: list[dict[str, Any]] = []
        seen_main: set[tuple[str, str]] = set()
        seen_main_refs: set[str] = set()
        warned_main_refs: set[str] = set()
        seen_reply: set[tuple[str, ...]] = set()
        now_display = format_cst_display()

        def add_main(user: str, time_text: str, region: str, content: str) -> None:
            collected.append(
                {
                    "note_url": note_url,
                    "user_name": user,
                    "comment_time": time_text,
                    "region": region,
                    "comment_type": "主评论",
                    "content": content,
                    "parent_content": "",
                    "collected_at": now_display,
                }
            )

        def add_reply(user: str, time_text: str, content: str, main_content: str) -> None:
            collected.append(
                {
                    "note_url": note_url,
                    "user_name": user,
                    "comment_time": time_text,
                    "region": "",
                    "comment_type": "回复评论",
                    "content": content,
                    "parent_content": main_content,
                    "collected_at": now_display,
                }
            )

        emitted = 0

        def flush_emit() -> None:
            """Persist rows added since the last call so an unexpected interruption
            (browser closed, plugin crash, app killed) never loses collected data."""
            nonlocal emitted
            if len(collected) > emitted:
                ctx.emit_rows(collected[emitted:])
                emitted = len(collected)

        # ===== Phase A: scroll to load all main comments =====
        # The only bottom criterion is the 「- THE END -」 marker (div.end-container):
        # once it shows up, every comment has been loaded.
        main_total = 0

        def collect_new_mains(refs: list[tuple[str, Any]]) -> int:
            """Extract main comments whose stable reference was not processed yet."""
            nonlocal main_total
            added = 0
            for ref in refs:
                if ctx.should_stop():
                    break
                ref_key = self._ref_key(ref)
                if ref_key in seen_main_refs:
                    continue
                anchor = self._anchor_for_ref(ref)
                mains = spider.extract_table(self._main_xpath_for_anchor(anchor), MAIN_FIELDS)
                picked: tuple[str, str, dict[str, Any]] | None = None
                for m in mains:
                    content = (m.get("content") or "").strip()
                    user = (m.get("user_name") or "").strip()
                    if not content:
                        continue
                    picked = (user, content, m)
                    break
                if picked is None:
                    if ref_key not in warned_main_refs:
                        warned_main_refs.add(ref_key)
                        ctx.log(
                            f"主评论元素 {ref[1]} 暂未提取到内容，后续轮次重试",
                            level="WARN",
                        )
                    continue
                seen_main_refs.add(ref_key)
                user, content, m = picked
                dedup_key = (user, content)
                if dedup_key in seen_main:
                    continue
                seen_main.add(dedup_key)
                main_total += 1
                added += 1
                add_main(
                    user,
                    (m.get("comment_time") or "").strip(),
                    (m.get("region") or "").strip(),
                    content,
                )
                ctx.log(f"主评论[{main_total}] {user}: {content[:40]}")
            return added

        scroll_round = 0
        blocked = False

        while not ctx.should_stop():
            scroll_round += 1
            if scroll_round > self.max_scroll_rounds:
                ctx.log(
                    f"滚动轮数达上限 {self.max_scroll_rounds}，停止主评论加载"
                    f"（共 {main_total} 条，可能被限流）",
                    level="WARN",
                )
                break

            if spider.detect_block():
                ctx.log("[风控] 检测到访问被拒绝/验证拦截，停止本笔记采集", level="WARN")
                spider.raise_cooldown()
                blocked = True
                break

            refs = self._parent_refs(spider)
            new_count = collect_new_mains(refs)
            if new_count:
                flush_emit()
                ctx.report_rows(existing_total + len(collected))

            # Scroll the page to the bottom to trigger loading the next page of main comments.
            spider.scroll("bottom")

            # Wait for THE END: lazy loading is async, poll the marker until it shows up.
            end_found = False
            for _ in range(self.max_end_wait_rounds):
                if ctx.should_stop():
                    return collected
                spider.wait(self._w(2))
                if spider.exists(XPATH_END_MARKER):
                    ctx.log(f"检测到 THE END 标记，主评论已全部加载完毕（共 {main_total} 条）")
                    end_found = True
                    break

            if end_found:
                # The last lazy-loaded batch can appear together with the THE END marker;
                # always run one final incremental extraction before leaving Phase A.
                final_refs = self._parent_refs(spider)
                final_new = collect_new_mains(final_refs)
                if final_new:
                    flush_emit()
                    ctx.report_rows(existing_total + len(collected))
                    ctx.log(
                        f"检测到 THE END 后补充提取主评论 {final_new} 条"
                        f"（共 {main_total} 条）"
                    )
                break

            # No THE END yet: either more comments are still loading, or the
            # session is rate limited (an empty response looks identical).
            if new_count == 0:
                ctx.log("本轮无新增且未出现 THE END，冷却确认是否被限流", level="WARN")
                spider.cooldown(reason="无新增时冷却确认")
            else:
                spider.reset_cooldown_backoff()
            ctx.log(f"尚未出现 THE END，继续滚动加载（已加载 {main_total} 条主评论）")

        ctx.log(f"阶段A完成：加载并写入主评论 {main_total} 条")
        if blocked:
            ctx.log("阶段A命中风控拦截，跳过回复展开", level="WARN")
            ctx.log(f"本笔记采集完成：主评论 {main_total} 条，回复 0 条")
            return collected
        if ctx.should_stop():
            ctx.log(f"本笔记采集完成：主评论 {main_total} 条，回复 {len(seen_reply)} 条")
            return collected

        # ===== Phase B: expand and collect replies for every main comment =====
        refs = self._parent_refs(spider)
        parent_count = len(refs)
        for i, ref in enumerate(refs, 1):
            if ctx.should_stop():
                break
            if spider.detect_block():
                ctx.log("[风控] 检测到访问被拒绝/验证拦截，停止回复展开", level="WARN")
                spider.raise_cooldown()
                break

            anchor = self._anchor_for_ref(ref)
            mains = spider.extract_table(self._main_xpath_for_anchor(anchor), MAIN_FIELDS)
            if not mains:
                ctx.log(
                    f"主评论[{i}/{parent_count}] 未提取到主评论元素（{ref[1]}），跳过回复展开",
                    level="WARN",
                )
                continue
            main_content = (mains[0].get("content") or "").strip()
            if not main_content:
                ctx.log(
                    f"主评论[{i}/{parent_count}] 主评论内容为空（{ref[1]}），跳过回复展开",
                    level="WARN",
                )
                continue

            sub_xpath = self._sub_xpath_for_anchor(anchor)
            show_more = self._show_more_xpath_for_anchor(anchor)

            expand_round = 0
            idle_rounds = 0
            click_failures = 0
            had_expand_button = False

            while True:
                if ctx.should_stop():
                    break

                subs = spider.extract_table(sub_xpath, REPLY_FIELDS)
                batch_new = 0
                for s in subs:
                    s_content = (s.get("content") or "").strip()
                    s_user = (s.get("user_name") or "").strip()
                    if not s_content:
                        continue
                    reply_id = (s.get("comment_id") or "").strip()
                    if reply_id:
                        reply_key: tuple[str, ...] = ("id", main_content, reply_id)
                    else:
                        reply_key = ("text", main_content, s_user, s_content)
                    if reply_key in seen_reply:
                        continue
                    seen_reply.add(reply_key)
                    add_reply(
                        s_user,
                        (s.get("comment_time") or "").strip(),
                        s_content,
                        main_content,
                    )
                    batch_new += 1
                if batch_new:
                    flush_emit()
                    ctx.report_rows(existing_total + len(collected))
                    ctx.log(
                        f"主评论[{i}/{parent_count}] 回复新增 {batch_new} 条，"
                        f"累计 {len(seen_reply)} 条"
                    )

                sm_text = self._show_more_text(spider, show_more)
                if self._is_expand_label(sm_text):
                    had_expand_button = True
                    if expand_round >= self.max_expand_rounds:
                        ctx.log(
                            f"主评论[{i}/{parent_count}] 展开轮数达安全上限 "
                            f"{self.max_expand_rounds}，停止该主评论回复展开"
                            f"（当前可见回复 {len(subs)} 条）",
                            level="WARN",
                        )
                        break
                    clicked = False
                    try:
                        clicked = bool(spider.click(show_more))
                    except (BrowserClosedError, TaskStoppedError):
                        raise
                    except Exception as exc:
                        ctx.log(
                            f"主评论[{i}/{parent_count}] 点击「{sm_text}」异常: {exc}",
                            level="WARN",
                        )
                    if not clicked:
                        click_failures += 1
                        ctx.log(
                            f"主评论[{i}/{parent_count}] 点击「{sm_text}」未成功"
                            f"（第 {click_failures} 次）",
                            level="WARN",
                        )
                        if click_failures >= 3:
                            ctx.log(
                                f"主评论[{i}/{parent_count}] 连续 3 次点击展开失败，"
                                f"停止该主评论回复展开",
                                level="WARN",
                            )
                            break
                        spider.wait(self._w(self.expand_confirm_wait))
                        continue
                    click_failures = 0
                    expand_round += 1
                    idle_rounds = 0
                    ctx.log(
                        f"主评论[{i}/{parent_count}] 点击「{sm_text}」展开回复"
                        f"（第 {expand_round} 次，当前可见 {len(subs)} 条）"
                    )
                    # Keep the normal 5-10s action wait for anti-risk pacing.
                    spider.wait(self._w(self.action_wait_range))
                    continue

                # No expandable button is visible right now.
                if not had_expand_button:
                    ctx.log(f"主评论[{i}/{parent_count}] 回复采集完毕")
                    break
                if batch_new:
                    # New replies just appeared without a button; wait once more and
                    # re-extract to make sure a final batch is not cut in half.
                    idle_rounds = 0
                    spider.wait(self._w(self.expand_confirm_wait))
                    continue
                idle_rounds += 1
                if idle_rounds >= 2:
                    ctx.log(f"主评论[{i}/{parent_count}] 回复采集完毕")
                    break
                # The button may be temporarily detached while XHS re-renders after a click;
                # wait and confirm again before treating the thread as complete.
                spider.wait(self._w(self.expand_confirm_wait))

        ctx.log(f"本笔记采集完成：主评论 {main_total} 条，回复 {len(seen_reply)} 条")
        return collected
