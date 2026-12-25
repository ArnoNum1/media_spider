"""Taobao product comment scraping plugin built on SpiderFramework.

Selectors are grounded in real Taobao PC detail DOM snapshots (CSS-module prefix matching
so random hash suffixes never break extraction):
  - Product page button: //div[contains(@class, 'ShowButton--') and contains(., '查看全部评价')]
  - Scrollable drawer:   //div[contains(@class, 'comments--') and contains(@style, 'overflow-y: scroll')]
  - Comment row:         .//div[contains(@class, 'Comment--')]
  - Fields: username, comment_time, sku, content, comment_count, like_count
  - Bottom detection:    foldInfoWrap-- / foldInfoContent-- OR 8 consecutive scrolls with no new rows

Collection semantics (aligned with the original scripts/taobao_comments.py)
--------------------------------------------------------------------------
1. set_delay(2, 4) + set_scroll_cooldown(20, (60, 120)) - global action delay and batch
   long cooldown every 20 scrolls, exactly like the original script.
2. Find the "查看全部评价" button by scrolling: up to 8 rounds of scroll(500) + wait(1),
   stop as soon as the button appears; then wait(2), click, wait(3).
3. Each round: detect_block() -> raise_cooldown() and stop; extract_table() of the
   current DOM (dedupe); scroll_container(container, 'bottom') - jump straight to the
   bottom to trigger lazy loading.
4. If a round yields no new rows: count it. On 8 consecutive empty rounds, first run
   cooldown(reason="到底确认前冷却") and retry once to rule out rate limiting (an empty
   response caused by throttling looks identical to the real bottom), then only stop
   if it is still empty. New rows reset the counter and reset_cooldown_backoff().
5. Close the comment popup when done (original selector).
"""

from __future__ import annotations

import random
import re
from dataclasses import replace
from typing import Any

from backend.app.browser.exceptions import BrowserClosedError
from backend.app.core.timezone import format_cst_display
from backend.app.plugins.base import BasePlugin, PluginContext, PluginMeta
from backend.app.spider.anti_risk import AntiRiskController
from backend.app.spider.context import TaskStoppedError
from backend.app.spider.framework import SpiderFramework

# Stable CSS-module prefix XPaths derived from reference/taobao_*.txt
XPATH_VIEW_ALL_BTN = (
    "//div[contains(@class, 'ShowButton--') and contains(normalize-space(.), '查看全部评价')]"
)
XPATH_SCROLL_CONTAINER_PRIMARY = (
    "//div[contains(@class, 'comments--') and contains(@style, 'overflow-y: scroll')]"
)
XPATH_SCROLL_CONTAINER_FALLBACK = (
    "//div[contains(@class, 'comments--') and .//div[contains(@class, 'headerBtnsWrap--')]]"
)
XPATH_PRODUCT_TITLE = "//h1[1]"
XPATH_FOLD_BOTTOM_SUFFIX = "//div[contains(@class, 'foldInfoContent--')]"
# Original script's comment popup close button
XPATH_CLOSE_BTN = "/html/body/div[5]/div[2]/div[1]/img"

_DATE_PATTERN = re.compile(r"(\d{4}年\d{1,2}月\d{1,2}日|\d{4}-\d{1,2}-\d{1,2})")
_DIGITS_PATTERN = re.compile(r"\d+")

# Original script pacing: spider.set_delay(2, 4) + spider.set_scroll_cooldown(20, (60, 120))
ORIGINAL_DELAY_RANGE: tuple[float, float] = (2.0, 4.0)
ORIGINAL_COOLDOWN_EVERY = 20
ORIGINAL_COOLDOWN_RANGE: tuple[float, float] = (60.0, 120.0)

# Disables the AntiRiskController's own batch cooldown (the long cooldown is driven
# by set_scroll_cooldown / _maybe_cooldown like in the original framework).
_DISABLED_BATCH_SIZE = 1_000_000


def parse_meta_time_and_sku(meta_raw: str) -> tuple[str, str]:
    """Split Taobao meta text like '2026年11月4日已购：【极夜黑】单电池版' into (time, sku)."""
    text = (meta_raw or "").strip()
    if not text:
        return "", ""

    for sep in ("已购：", "已购:"):
        if sep in text:
            left, right = text.split(sep, 1)
            return left.strip(" ·|/\t\n"), right.strip()

    match = _DATE_PATTERN.search(text)
    if match:
        date_str = match.group(1)
        remainder = text.replace(date_str, "", 1).strip(" ·|/\t\n")
        return date_str, remainder

    return text, ""


def parse_count(raw: str) -> int:
    """Parse integer counter (comment_count / like_count) cleanly, defaulting to 0."""
    text = (raw or "").strip()
    if not text:
        return 0
    if "万" in text:
        num_match = re.search(r"[\d.]+", text)
        if num_match:
            try:
                return int(float(num_match.group(0)) * 10000)
            except ValueError:
                return 0
    match = _DIGITS_PATTERN.search(text)
    return int(match.group(0)) if match else 0


class TaobaoCommentsPlugin(BasePlugin):
    """Collects all comments from one or more Taobao product URLs."""

    meta = PluginMeta(
        id="taobao_comments",
        name="淘宝商品评论采集",
        platform="taobao",
        description=(
            "访问淘宝商品页并自动打开「查看全部评价」，把评论容器直接滚到底触发懒加载，"
            "提取用户名、时间、购买SKU、评论内容、评论数与点赞数；内置大小冷却、"
            "风控拦截检测与到底前冷却确认。"
        ),
        version="1.0.0",
        url_hint="请输入淘宝商品详情页 URL（https://item.taobao.com/... 或 https://detail.tmall.com/...，每行一条）",
        export_columns=(
            ("product_title", "商品标题"),
            ("product_url", "商品链接"),
            ("username", "用户名"),
            ("comment_time", "评论时间"),
            ("sku", "购买SKU"),
            ("content", "评论内容"),
            ("comment_count", "评论数"),
            ("like_count", "点赞数"),
            ("collected_at", "采集时间"),
        ),
    )

    def __init__(
        self,
        *,
        max_no_new_scrolls: int = 8,
        delay_range: tuple[float, float] = ORIGINAL_DELAY_RANGE,
        cooldown_every: int = ORIGINAL_COOLDOWN_EVERY,
        cooldown_range: tuple[float, float] = ORIGINAL_COOLDOWN_RANGE,
        empty_wait: float = 2.0,
        wait_scale: float = 1.0,
        max_view_all_scrolls: int = 8,
        # Waits that give the browser time to load (5-10s after page load / clicks).
        page_wait_range: tuple[float, float] = (5.0, 10.0),
        action_wait_range: tuple[float, float] = (5.0, 10.0),
        search_scroll_wait: tuple[float, float] = (1.0, 2.0),
        search_settle_wait: tuple[float, float] = (2.0, 4.0),
        scroll_settle_wait: tuple[float, float] = (1.5, 3.0),
        container_timeout: float = 15.0,
        click_retries: int = 2,
    ) -> None:
        self.max_no_new_scrolls = max(1, max_no_new_scrolls)
        self.delay_range = tuple(delay_range)
        self.cooldown_every = max(0, int(cooldown_every))
        self.cooldown_range = tuple(cooldown_range)
        self.empty_wait = max(0.0, float(empty_wait))
        self.wait_scale = max(0.0, float(wait_scale))
        self.max_view_all_scrolls = max(1, int(max_view_all_scrolls))
        self.page_wait_range = tuple(page_wait_range)
        self.action_wait_range = tuple(action_wait_range)
        self.search_scroll_wait = tuple(search_scroll_wait)
        self.search_settle_wait = tuple(search_settle_wait)
        self.scroll_settle_wait = tuple(scroll_settle_wait)
        self.container_timeout = max(1.0, float(container_timeout))
        self.click_retries = max(1, int(click_retries))

    def _w(self, seconds):
        """Scale waits for fast local tests; accepts a number or a (min, max) range."""
        if isinstance(seconds, (tuple, list)):
            low, high = float(seconds[0]), float(seconds[1])
            return (max(0.0, low) * self.wait_scale, max(low, high) * self.wait_scale)
        return max(0.0, float(seconds)) * self.wait_scale

    # ------------------------------------------------------------------
    # Main loop
    # ------------------------------------------------------------------
    def run(self, ctx: PluginContext) -> list[dict[str, Any]]:
        spider = SpiderFramework()

        # Original semantics: global delay + batch long cooldown via the framework's
        # legacy switches. The AntiRiskController keeps only the small cadence
        # (scroll interval / post-scroll pause); its own batch cooldown is disabled so
        # the long cooldown is not slept twice.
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
            f"连续{self.max_no_new_scrolls}次无新增先冷却确认到底）"
        )

        for idx, raw_url in enumerate(ctx.urls, start=1):
            if ctx.should_stop():
                ctx.log("收到停止指令，中止后续链接采集", level="WARN")
                break

            url = raw_url.strip()
            if not url:
                continue

            ctx.log(f"[{idx}/{total_urls}] 正在访问商品页面: {url}")
            try:
                url_rows = self._collect_single_url(spider, ctx, url, len(all_rows))
                all_rows.extend(url_rows)
                ctx.report_rows(len(all_rows))
                ctx.log(
                    f"[{idx}/{total_urls}] 本链接采集完成，新增 {len(url_rows)} 条评论（累计 {len(all_rows)} 条）",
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
                ctx.log(f"[{idx}/{total_urls}] 采集异常，已跳过本条链接: {exc}", level="ERROR")

            # Inter-URL cooldown to avoid rapid page-jump risk triggers.
            if idx < total_urls and not ctx.should_stop():
                low, high = ctx.url_cooldown_range
                if high > 0:
                    gap = random.uniform(low, high)
                    ctx.log(f"切换下一条商品链接前冷却 {gap:.1f} 秒...")
                    self._sleep_with_stop(spider, ctx, gap)

        ctx.log(f"全部链接处理完毕，共采集 {len(all_rows)} 条去重评论", level="SUCCESS")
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
    # Page flow helpers
    # ------------------------------------------------------------------
    @staticmethod
    def _is_xpath_visible(spider: SpiderFramework, xpath: str) -> bool:
        try:
            return bool(
                spider.driver.execute_script(
                    """
                    const node = document.evaluate(
                      arguments[0], document, null, XPathResult.FIRST_ORDERED_NODE_TYPE, null
                    ).singleNodeValue;
                    if (!node) return false;
                    const style = window.getComputedStyle(node);
                    if (style.display === 'none' || style.visibility === 'hidden') return false;
                    const rect = node.getBoundingClientRect();
                    return rect.width > 0 && rect.height > 0;
                    """,
                    xpath,
                )
            )
        except Exception:
            return False

    def _resolve_comment_container_xpath(self, spider: SpiderFramework) -> str | None:
        for xpath in (XPATH_SCROLL_CONTAINER_PRIMARY, XPATH_SCROLL_CONTAINER_FALLBACK):
            if spider.exists(xpath, timeout=self.container_timeout):
                # Prefer visibly rendered container when running against real DOM;
                # fall back cleanly for lightweight mock spiders without execute_script.
                if not hasattr(spider, "driver") or self._is_xpath_visible(spider, xpath):
                    return xpath
        return None

    @staticmethod
    def _view_all_button_exists(spider: SpiderFramework) -> bool:
        try:
            if spider.exists(XPATH_VIEW_ALL_BTN, timeout=0.5):
                return True
        except Exception:
            pass
        exists_text = getattr(spider, "exists_text", None)
        if callable(exists_text):
            try:
                return bool(exists_text("查看全部评价", timeout=0.0))
            except Exception:
                return False
        return False

    @staticmethod
    def _click_view_all_button(spider: SpiderFramework) -> bool:
        try:
            if spider.exists(XPATH_VIEW_ALL_BTN, timeout=1.0):
                return bool(spider.click(XPATH_VIEW_ALL_BTN, timeout=8.0))
        except Exception:
            pass
        exists_text = getattr(spider, "exists_text", None)
        click_text = getattr(spider, "click_text", None)
        if callable(exists_text) and callable(click_text):
            try:
                if exists_text("查看全部评价", timeout=0.0):
                    return bool(click_text("查看全部评价", timeout=5.0))
            except Exception:
                return False
        return False

    def _open_all_comments_drawer(self, spider: SpiderFramework, ctx: PluginContext) -> str:
        # Only skip clicking if the scrollable all-comments container is ALREADY visibly open.
        if (
            spider.exists(XPATH_SCROLL_CONTAINER_PRIMARY, timeout=1.0)
            and (not hasattr(spider, "driver") or self._is_xpath_visible(spider, XPATH_SCROLL_CONTAINER_PRIMARY))
        ):
            ctx.log("检测到全部评价容器已处于展开状态")
            return XPATH_SCROLL_CONTAINER_PRIMARY

        # Original semantics: scroll step by step until the button shows up
        # (up to 8 rounds to prevent an endless loop), then click it.
        ctx.log("正在查找「查看全部评价」按钮（边滚动边找，出现即点击）...")
        found = False
        for _ in range(self.max_view_all_scrolls):
            if self._view_all_button_exists(spider):
                found = True
                break
            spider.scroll(500)
            spider.wait(self._w(self.search_scroll_wait))
        # Let the browser settle after the search before clicking.
        spider.wait(self._w(self.search_settle_wait))

        if not found:
            raise RuntimeError("滚动后仍未找到『查看全部评价』按钮，跳过评论采集")

        # Give the browser 5-10s after the click, poll the container for up to
        # container_timeout seconds and retry the click when it still has not shown up.
        for attempt in range(1, self.click_retries + 1):
            if not self._click_view_all_button(spider):
                ctx.log(f"第 {attempt} 次点击「查看全部评价」失败，稍后重试", level="WARN")
                spider.wait(self._w(self.action_wait_range))
                continue
            ctx.log(
                f"已点击「查看全部评价」，等待评价面板加载（最多等待 {self.container_timeout:.0f} 秒）..."
            )
            spider.wait(self._w(self.action_wait_range))
            container_xpath = self._resolve_comment_container_xpath(spider)
            if container_xpath:
                ctx.log("已进入全部评价面板，准备开始滚动采集")
                return container_xpath
            ctx.log(
                f"第 {attempt} 次点击后仍未检测到全部评价滚动容器，继续重试等待",
                level="WARN",
            )

        raise RuntimeError("已点击「查看全部评价」，但未检测到全部评价滚动容器")

    def _close_comment_popup(self, spider: SpiderFramework) -> None:
        """Original step 5: close the comment popup before moving on."""
        try:
            if spider.exists(XPATH_CLOSE_BTN, timeout=0.5):
                spider.click(XPATH_CLOSE_BTN, timeout=3.0)
                spider.wait(self._w(self.action_wait_range))
        except Exception:
            pass

    # ------------------------------------------------------------------
    # Extraction
    # ------------------------------------------------------------------
    def _extract_visible_comments(
        self,
        spider: SpiderFramework,
        container_xpath: str,
        product_url: str,
        product_title: str,
    ) -> list[dict[str, Any]]:
        row_xpath = f"{container_xpath}//div[contains(@class, 'Comment--')]"
        raw_rows = spider.extract_table(
            row_xpath,
            {
                "username": ".//div[contains(@class, 'userName--')]",
                "meta_raw": ".//div[contains(@class, 'meta--')]",
                "content": ".//div[contains(@class, 'contentWrapper--')]/div[contains(@class, 'content--')]",
                "append_content": ".//div[contains(@class, 'append--')]//div[contains(@class, 'content--')]",
                "comment_count": ".//div[contains(@class, 'headerBtnItem--')][.//i[contains(@class, 'icon-taobaopinglun')]]/div",
                "like_count": ".//div[contains(@class, 'headerBtnItem--')][.//i[contains(@class, 'icon-taobaoxianxing') or contains(@class, 'icon-taobaodianzan')]]/div",
            },
        )

        now_display = format_cst_display()
        normalized: list[dict[str, Any]] = []
        for item in raw_rows:
            username = (item.get("username") or "").strip()
            comment_time, sku = parse_meta_time_and_sku(item.get("meta_raw") or "")
            content = (item.get("content") or "").strip()
            append_text = (item.get("append_content") or "").strip()
            if append_text:
                content = f"{content}\n【追评】{append_text}" if content else f"【追评】{append_text}"

            # Skip empty skeleton placeholders
            if not username and not content:
                continue

            normalized.append(
                {
                    "product_title": product_title,
                    "product_url": product_url,
                    "username": username,
                    "comment_time": comment_time,
                    "sku": sku,
                    "content": content,
                    "comment_count": parse_count(item.get("comment_count") or ""),
                    "like_count": parse_count(item.get("like_count") or ""),
                    "collected_at": now_display,
                }
            )
        return normalized

    @staticmethod
    def _row_dedup_key(row: dict[str, Any]) -> tuple[str, str, str, str]:
        return (
            row.get("username", ""),
            row.get("comment_time", ""),
            row.get("sku", ""),
            row.get("content", ""),
        )

    @staticmethod
    def _fold_banner_exists(spider: SpiderFramework, fold_xpath: str) -> bool:
        try:
            return bool(spider.exists(fold_xpath, timeout=0.0))
        except Exception:
            return False

    def _collect_single_url(
        self,
        spider: SpiderFramework,
        ctx: PluginContext,
        url: str,
        existing_total: int,
    ) -> list[dict[str, Any]]:
        loaded = spider.goto(url, timeout=30.0)
        if not loaded:
            ctx.log("页面加载达到 30 秒上限，已停止加载并继续尝试解析", level="WARN")

        spider.wait(self._w(self.page_wait_range))
        product_title = spider.extract(XPATH_PRODUCT_TITLE, default="").strip()
        if product_title:
            ctx.log(f"商品标题：{product_title[:60]}")

        container_xpath = self._open_all_comments_drawer(spider, ctx)

        collected: list[dict[str, Any]] = []
        seen_keys: set[tuple[str, str, str, str]] = set()

        def harvest() -> int:
            batch = self._extract_visible_comments(spider, container_xpath, url, product_title)
            new_rows: list[dict[str, Any]] = []
            for row in batch:
                key = self._row_dedup_key(row)
                if key not in seen_keys:
                    seen_keys.add(key)
                    collected.append(row)
                    new_rows.append(row)
            if new_rows:
                # Persist immediately: an unexpected error later must not lose these rows.
                ctx.emit_rows(new_rows)
                ctx.report_rows(existing_total + len(collected))
            return len(new_rows)

        no_change_count = 0
        end_confirmed = False
        scroll_rounds = 0
        fold_xpath = f"{container_xpath}{XPATH_FOLD_BOTTOM_SUFFIX}"

        try:
            while not ctx.should_stop():
                # Original: check for a block page first; a blocked session must stop
                # immediately and back off exponentially.
                if spider.detect_block():
                    ctx.log("[风控] 检测到访问被拒绝/验证拦截，停止本商品采集", level="WARN")
                    spider.raise_cooldown()
                    break

                scroll_rounds += 1
                # Original order: extract the current DOM first, then jump the comment
                # container straight to the bottom to trigger lazy loading.
                added = harvest()
                telemetry = spider.scroll_container(container_xpath, "bottom")
                # Lazy loading is async: give the browser a moment before harvesting again.
                spider.wait(self._w(self.scroll_settle_wait))

                if added == 0:
                    no_change_count += 1
                    ctx.log(
                        f"第 {scroll_rounds} 次滚动：暂无新评论"
                        f"（连续无新增 {no_change_count}/{self.max_no_new_scrolls}）"
                    )

                    # Fast bottom signal (not in the original script): the Taobao
                    # terminal fold banner shows up at the bottom of the list.
                    if telemetry.get("reached_bottom") and self._fold_banner_exists(spider, fold_xpath):
                        fold_tip = spider.extract(fold_xpath, default="已到达底部")
                        ctx.log(f"检测到评论区底部折叠提示「{fold_tip}」，判定已滚动到底部")
                        break

                    if no_change_count >= self.max_no_new_scrolls:
                        if not end_confirmed:
                            end_confirmed = True
                            ctx.log(
                                f"连续{self.max_no_new_scrolls}次无新评论，"
                                f"先冷却确认是否被限流（非真到底）"
                            )
                            spider.cooldown(reason="到底确认前冷却")
                            if spider.detect_block():
                                ctx.log("[风控] 页面已出现拦截提示，停止本商品采集", level="WARN")
                                break
                            no_change_count = 0
                            continue
                        ctx.log("冷却后仍无新评论，确认评论已到底部")
                        break

                    spider.wait(self._w(self.empty_wait))
                else:
                    end_confirmed = False
                    no_change_count = 0
                    spider.reset_cooldown_backoff()
                    ctx.log(
                        f"第 {scroll_rounds} 次滚动：新增 {added} 条评论，当前商品累计 {len(collected)} 条"
                        f"（scrollTop={telemetry.get('scroll_top', 0)}/{telemetry.get('scroll_height', 0)}）"
                    )
        finally:
            self._close_comment_popup(spider)

        return collected
