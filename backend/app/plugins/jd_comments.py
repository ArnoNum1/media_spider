"""JD product comment scraping plugin built on SpiderFramework.

Selectors are grounded in real JD PC detail DOM snapshots stored in reference/:
  - reference/jd_card.txt          product page: .sku-title-name, .all-btn "全部评价", #comment-root
  - reference/jd_comment.txt       comment overlay: #rateList > _rateListContainer_ > [data-virtuoso-scroller]
                                   comment card: .jdc-pc-rate-card
  - reference/jd_comment_down.txt  bottom fold: 「N个用户默认评价了该商品」(N is a variable)
  - reference/jd_comment*.txt      clickable fold: 「已为您过滤了参考价值不大的评价」(_hoverContent_)

Collection semantics (aligned with the original scripts/taobao_comments.py)
--------------------------------------------------------------------------
1. set_delay + set_scroll_cooldown - global action delay and batch long cooldown.
   JD uses stronger values than Taobao: delay 3-6 s, long cooldown every 12 scrolls
   for 90-180 s (Taobao: delay 2-4 s, every 20 scrolls for 60-120 s).
2. Find the "全部评价" button by scrolling: up to 8 rounds of scroll(500) + wait(1),
   stop as soon as the button appears; then wait(2), click, wait(3).
3. Each round: detect_block() -> raise_cooldown() and stop; extract_table() of the
   current DOM (dedupe); scroll_container(container, 'bottom') - jump straight to the
   bottom to trigger lazy loading of the virtualized list.
4. JD-specific folds: when 「已为您过滤了参考价值不大的评价」 shows up it is clicked to
   load more comments; 「N个用户默认评价了该商品」 marks the real bottom and stops.
5. On 8 consecutive empty rounds: first run cooldown(reason="到底确认前冷却") and retry
   once to rule out rate limiting, then only stop if it is still empty. New rows reset
   the counter and reset_cooldown_backoff().
6. Close the comment overlay when done.
"""

from __future__ import annotations

import random
import re
from dataclasses import replace
from typing import Any

from backend.app.browser.exceptions import BrowserClosedError
from backend.app.core.timezone import format_cst_display
from backend.app.plugins.base import BasePlugin, PluginContext, PluginMeta
from backend.app.spider.anti_risk import AntiRiskConfig, AntiRiskController
from backend.app.spider.context import TaskStoppedError
from backend.app.spider.framework import SpiderFramework

# --- Product page selectors (reference/jd_card.txt) ---
XPATH_TITLE_PRIMARY = "//span[contains(@class, 'sku-title-name')]"
XPATH_TITLE_FALLBACK = "//div[contains(@class, 'sku-title')]"
XPATH_VIEW_ALL_BTN = "//div[contains(@class, 'all-btn')][contains(normalize-space(.), '全部评价')]"

# --- Comment overlay (reference/jd_comment.txt) ---
XPATH_OVERLAY = "//div[@id='rateList']"
# Fallbacks in case the overlay keeps its layout but not the rateList id.
XPATH_OVERLAY_FALLBACKS = (
    "//div[contains(@class, 'jdc-page-overlay')]",
    "//div[contains(@class, '_rateListBox_')]",
)
XPATH_CLOSE_BTN = "//div[@id='rateList']//div[contains(@class, '_closeIcon_')]"
XPATH_SCROLL_VIRTUOSO = "//div[@id='rateList']//div[@data-virtuoso-scroller='true']"
XPATH_SCROLL_CONTAINER = "//div[@id='rateList']//div[contains(@class, '_rateListContainer_')]"

# Exact token match on "jdc-pc-rate-card" so cards and their children
# (jdc-pc-rate-card-user / -nick / -info ...) are never confused.
XPATH_CARD_TOKEN = "//div[contains(concat(' ', normalize-space(@class), ' '), ' jdc-pc-rate-card ')]"

# --- Fold blocks inside the list ---
XPATH_FOLD_HOVER = (
    "//div[@id='rateList']//div[contains(@class, '_foldComment_')]"
    "//div[contains(@class, '_hoverContent_')]"
)
XPATH_FOLD_BOTTOM = (
    "//div[@id='rateList']//div[contains(@class, '_foldComment_')]"
    "[contains(normalize-space(.), '默认评价了该商品')]"
)
XPATH_FOLD_FILTER = (
    "//div[@id='rateList']//div[contains(@class, '_foldComment_')]"
    "[contains(normalize-space(.), '参考价值不大')]"
)
XPATH_FOLD_TEXTS = (
    "//div[@id='rateList']//div[contains(@class, '_foldComment_')]"
    "//div[contains(@class, '_content_') or contains(@class, '_hoverContent_')]"
)

FILTER_HINT_TEXT = "参考价值不大的评价"
BOTTOM_HINT_TEXT = "默认评价了该商品"

# Relative field XPaths evaluated per card element by SpiderFramework.extract_table.
CARD_COLUMNS: dict[str, str] = {
    "nickname": ".//span[contains(@class, 'jdc-pc-rate-card-nick')]",
    "user_tag": ".//div[contains(@class, 'jd-content-pc-tag')]",
    "comment_time": ".//span[contains(concat(' ', normalize-space(@class), ' '), ' date ')]",
    "sku": ".//span[contains(concat(' ', normalize-space(@class), ' '), ' info ')]",
    "content": ".//span[contains(@class, 'jdc-pc-rate-card-main-desc')]",
    "merchant_reply": ".//div[contains(@class, 'jdc-pc-rate-card-reply')]//span",
    # The bottom-right action bar holds two counters: [1] reply (显示「回复」when 0),
    # [2] useful (显示「有用」when 0). Exact token match avoids matching the
    # -item children which share the same class prefix.
    "reply_count": (
        "(.//div[contains(concat(' ', normalize-space(@class), ' '), "
        "' jdc-pc-rate-card-info-right ')]//span[contains(@class, 'jdc-count')])[1]"
    ),
    "like_count": (
        "(.//div[contains(concat(' ', normalize-space(@class), ' '), "
        "' jdc-pc-rate-card-info-right ')]//span[contains(@class, 'jdc-count')])[2]"
    ),
}

# --- JD anti-risk cadence (stronger than Taobao) ---
# The long batch cooldown is driven by set_scroll_cooldown (original mechanism), so
# the controller's own batch cooldown is disabled to avoid sleeping twice.
_DISABLED_BATCH_SIZE = 1_000_000
JD_ANTI_RISK_PROFILE = AntiRiskConfig(
    action_delay_range=(0.5, 1.2),
    scroll_interval_range=(3.0, 7.0),
    scroll_post_pause_range=(0.8, 1.8),
    scroll_batch_size=_DISABLED_BATCH_SIZE,
    scroll_cooldown_range=(0.0, 0.0),
)
JD_DELAY_RANGE: tuple[float, float] = (3.0, 6.0)
JD_COOLDOWN_EVERY = 12
JD_COOLDOWN_RANGE: tuple[float, float] = (90.0, 180.0)
JD_URL_COOLDOWN_RANGE: tuple[float, float] = (12.0, 30.0)

_DIGITS_PATTERN = re.compile(r"\d+")
_JS_SCROLL_PROBE = """
var vs = document.querySelector("[data-virtuoso-scroller='true']");
var rc = document.querySelector("[class*='_rateListContainer_']");
return {
  virtuoso_scrollable: !!vs && (vs.scrollHeight - vs.clientHeight > 10),
  container_scrollable: !!rc && (rc.scrollHeight - rc.clientHeight > 10)
};
"""


def parse_jd_count(raw: str) -> int:
    """Parse a JD counter cleanly; labels like 回复 / 有用 default to 0."""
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
    match = _DIGITS_PATTERN.search(text.replace(",", ""))
    return int(match.group(0)) if match else 0


class JdCommentsPlugin(BasePlugin):
    """Collects all comments from one or more JD product pages."""

    meta = PluginMeta(
        id="jd_comments",
        name="京东商品评论采集",
        platform="jd",
        description=(
            "访问京东商品页并打开「全部评价」，把评论列表直接滚到底触发懒加载，提取用户昵称、"
            "购买标识、评论时间、购买规格、评论内容、商家回复、回复数与有用数；遇到"
            "「已为您过滤了参考价值不大的评价」自动点击展开，出现「N个用户默认评价了该商品」"
            "判定到底；内置比淘宝更强的冷却、风控拦截检测与到底前冷却确认。"
        ),
        version="1.0.1",
        url_hint="请输入京东商品详情页 URL（https://item.jd.com/xxxx.html，每行一条）",
        export_columns=(
            ("product_title", "商品标题"),
            ("product_url", "商品链接"),
            ("nickname", "用户昵称"),
            ("user_tag", "购买标识"),
            ("comment_time", "评论时间"),
            ("sku", "购买规格"),
            ("content", "评论内容"),
            ("merchant_reply", "商家回复"),
            ("reply_count", "回复数"),
            ("like_count", "有用数"),
            ("collected_at", "采集时间"),
        ),
    )

    def __init__(
        self,
        *,
        max_no_new_scrolls: int = 8,
        anti_risk_config: AntiRiskConfig | None = None,
        delay_range: tuple[float, float] = JD_DELAY_RANGE,
        cooldown_every: int = JD_COOLDOWN_EVERY,
        cooldown_range: tuple[float, float] = JD_COOLDOWN_RANGE,
        url_cooldown_range: tuple[float, float] | None = None,
        max_fold_clicks: int = 8,
        empty_wait: float = 2.0,
        wait_scale: float = 1.0,
        max_view_all_scrolls: int = 8,
        # Waits that give the browser time to load (the real JD page loads its
        # review overlay lazily and can take several seconds).
        page_wait_range: tuple[float, float] = (5.0, 10.0),
        action_wait_range: tuple[float, float] = (5.0, 10.0),
        search_scroll_wait: tuple[float, float] = (1.0, 2.0),
        search_settle_wait: tuple[float, float] = (2.0, 4.0),
        scroll_settle_wait: tuple[float, float] = (1.5, 3.0),
        overlay_timeout: float = 20.0,
        overlay_retries: int = 2,
    ) -> None:
        self.max_no_new_scrolls = max(1, max_no_new_scrolls)
        self.anti_risk_config = anti_risk_config
        self.delay_range = tuple(delay_range)
        self.cooldown_every = max(0, int(cooldown_every))
        self.cooldown_range = tuple(cooldown_range)
        self.url_cooldown_range = (
            tuple(url_cooldown_range) if url_cooldown_range is not None else JD_URL_COOLDOWN_RANGE
        )
        self.max_fold_clicks = max(0, max_fold_clicks)
        self.empty_wait = max(0.0, float(empty_wait))
        self.wait_scale = max(0.0, float(wait_scale))
        self.max_view_all_scrolls = max(1, int(max_view_all_scrolls))
        self.page_wait_range = tuple(page_wait_range)
        self.action_wait_range = tuple(action_wait_range)
        self.search_scroll_wait = tuple(search_scroll_wait)
        self.search_settle_wait = tuple(search_settle_wait)
        self.scroll_settle_wait = tuple(scroll_settle_wait)
        self.overlay_timeout = max(1.0, float(overlay_timeout))
        self.overlay_retries = max(1, int(overlay_retries))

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
        profile = self.anti_risk_config or JD_ANTI_RISK_PROFILE
        try:
            spider.anti_risk = AntiRiskController(
                replace(
                    profile,
                    scroll_batch_size=_DISABLED_BATCH_SIZE,
                    scroll_cooldown_range=(0.0, 0.0),
                )
            )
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

        url_low = max(float(ctx.url_cooldown_range[0]), float(self.url_cooldown_range[0]))
        url_high = max(float(ctx.url_cooldown_range[1]), float(self.url_cooldown_range[1]))
        if url_high < url_low:
            url_low, url_high = url_high, url_low

        ctx.log(
            f"开始执行【{self.meta.name}】，待采集链接共 {total_urls} 条"
            f"（小冷却={profile.scroll_interval_range[0]:.0f}-"
            f"{profile.scroll_interval_range[1]:.0f}s，"
            f"全局时延={self.delay_range[0]:.0f}-{self.delay_range[1]:.0f}s，"
            f"大冷却=每{self.cooldown_every}次滚动休眠"
            f"{self.cooldown_range[0]:.0f}-{self.cooldown_range[1]:.0f}s，"
            f"链接间隔={url_low:.0f}-{url_high:.0f}s）"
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
                    f"[{idx}/{total_urls}] 本链接采集完成，新增 {len(url_rows)} 条评论"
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
                ctx.log(f"[{idx}/{total_urls}] 采集异常，已跳过本条链接: {exc}", level="ERROR")

            # Inter-URL cooldown to avoid rapid page-jump risk triggers.
            if idx < total_urls and not ctx.should_stop():
                if url_high > 0:
                    gap = random.uniform(url_low, url_high)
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
    def _extract_title(spider: SpiderFramework) -> str:
        for xpath in (XPATH_TITLE_PRIMARY, XPATH_TITLE_FALLBACK):
            try:
                text = (spider.extract(xpath, default="") or "").strip()
            except Exception:
                text = ""
            if text:
                return text
        return ""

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
                return bool(exists_text("全部评价", timeout=0.0))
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
                if exists_text("全部评价", timeout=0.0):
                    return bool(click_text("全部评价", timeout=5.0))
            except Exception:
                return False
        return False

    @staticmethod
    def _overlay_exists(spider: SpiderFramework, timeout: float) -> bool:
        try:
            if spider.exists(XPATH_OVERLAY, timeout=timeout):
                return True
        except Exception:
            pass
        for xpath in XPATH_OVERLAY_FALLBACKS:
            try:
                if spider.exists(xpath, timeout=0.5):
                    return True
            except Exception:
                continue
        return False

    def _open_all_comments(self, spider: SpiderFramework, ctx: PluginContext) -> None:
        if self._overlay_exists(spider, timeout=1.0):
            ctx.log("检测到评价面板已处于展开状态")
            return

        # Original semantics: scroll step by step until the button shows up
        # (up to 8 rounds to prevent an endless loop), then click it.
        ctx.log("正在查找「全部评价」按钮（边滚动边找，出现即点击）...")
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
            raise RuntimeError("滚动后仍未找到『全部评价』按钮（可能未登录、触发风控或页面结构异常）")

        # The real JD page loads the review overlay lazily: give the browser 5-10s
        # after every click, poll the overlay for up to overlay_timeout seconds and
        # retry the click when the panel still has not shown up.
        for attempt in range(1, self.overlay_retries + 1):
            clicked = bool(self._click_view_all_button(spider))
            if not clicked:
                ctx.log(f"第 {attempt} 次点击「全部评价」失败，继续等待后重试", level="WARN")
                spider.wait(self._w(self.action_wait_range))
                continue
            ctx.log(f"已点击「全部评价」，等待评价面板加载（最多等待 {self.overlay_timeout:.0f} 秒）...")
            spider.wait(self._w(self.action_wait_range))
            if self._overlay_exists(spider, timeout=self.overlay_timeout):
                ctx.log("已进入商品评价面板，准备开始滚动采集")
                return
            ctx.log(
                f"第 {attempt} 次点击「全部评价」后仍未出现评价面板，继续重试等待",
                level="WARN",
            )

        raise RuntimeError("已点击「全部评价」，但未检测到商品评价面板（#rateList）")

    def _close_comment_overlay(self, spider: SpiderFramework) -> None:
        """Close the comment overlay before moving on to the next URL."""
        try:
            if spider.exists(XPATH_CLOSE_BTN, timeout=0.5):
                spider.click(XPATH_CLOSE_BTN, timeout=3.0)
                spider.wait(self._w(self.action_wait_range))
        except Exception:
            pass

    def _resolve_scroll_container(self, spider: SpiderFramework) -> str:
        """Pick the element that really scrolls the comment list.

        The JD overlay nests a Virtuoso virtual list ([data-virtuoso-scroller])
        inside a scroll container (_rateListContainer_). Which one scrolls
        depends on the Virtuoso scroll mode, so probe both and fall back to the
        first existing candidate.
        """
        driver = getattr(spider, "driver", None)
        if driver is not None:
            try:
                probe = driver.execute_script(_JS_SCROLL_PROBE)
            except Exception:
                probe = None
            if isinstance(probe, dict):
                if probe.get("virtuoso_scrollable"):
                    return XPATH_SCROLL_VIRTUOSO
                if probe.get("container_scrollable"):
                    return XPATH_SCROLL_CONTAINER

        for xpath in (XPATH_SCROLL_VIRTUOSO, XPATH_SCROLL_CONTAINER):
            try:
                if spider.exists(xpath, timeout=3.0):
                    return xpath
            except Exception:
                continue
        return XPATH_SCROLL_VIRTUOSO

    @staticmethod
    def _bottom_reached(spider: SpiderFramework) -> bool:
        """True when the bottom fold hint (N个用户默认评价了该商品) is present.

        Only the fold blocks inside the comment overlay are inspected: a whole
        page text search would also match inline script sources that mention
        the hint text.
        """
        try:
            if spider.exists(XPATH_FOLD_BOTTOM, timeout=1.0):
                return True
        except Exception:
            pass
        extract_list = getattr(spider, "extract_list", None)
        if callable(extract_list):
            try:
                texts = extract_list(XPATH_FOLD_TEXTS)
            except Exception:
                texts = []
            for text in texts or []:
                if BOTTOM_HINT_TEXT in str(text or ""):
                    return True
        return False

    def _try_click_filter_fold(self, spider: SpiderFramework, ctx: PluginContext) -> bool:
        """Click 「已为您过滤了参考价值不大的评价」 when it appears."""
        target = ""
        for xpath in (XPATH_FOLD_HOVER, XPATH_FOLD_FILTER):
            try:
                if spider.exists(xpath, timeout=0.5):
                    target = xpath
                    break
            except Exception:
                continue
        if not target:
            return False

        clicked = False
        try:
            clicked = bool(spider.click(target, timeout=3.0))
        except Exception:
            clicked = False
        if not clicked:
            try:
                clicked = bool(spider.click_text(FILTER_HINT_TEXT, timeout=3.0))
            except Exception:
                clicked = False

        if clicked:
            ctx.log("检测到「已为您过滤了参考价值不大的评价」提示，已点击展开并继续滚动")
            spider.wait(self._w(self.action_wait_range))
        return clicked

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
        row_xpath = f"{container_xpath}{XPATH_CARD_TOKEN}"
        raw_rows = spider.extract_table(row_xpath, CARD_COLUMNS)

        now_display = format_cst_display()
        normalized: list[dict[str, Any]] = []
        for item in raw_rows:
            nickname = (item.get("nickname") or "").strip()
            content = (item.get("content") or "").strip()
            # Skip skeleton placeholders
            if not nickname and not content:
                continue
            normalized.append(
                {
                    "product_title": product_title,
                    "product_url": product_url,
                    "nickname": nickname,
                    "user_tag": (item.get("user_tag") or "").strip(),
                    "comment_time": (item.get("comment_time") or "").strip(),
                    "sku": (item.get("sku") or "").strip(),
                    "content": content,
                    "merchant_reply": (item.get("merchant_reply") or "").strip(),
                    "reply_count": parse_jd_count(item.get("reply_count") or ""),
                    "like_count": parse_jd_count(item.get("like_count") or ""),
                    "collected_at": now_display,
                }
            )
        return normalized

    @staticmethod
    def _row_dedup_key(row: dict[str, Any]) -> tuple[str, str, str, str]:
        return (
            str(row.get("nickname", "")),
            str(row.get("comment_time", "")),
            str(row.get("sku", "")),
            str(row.get("content", "")),
        )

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
        product_title = self._extract_title(spider)
        if product_title:
            ctx.log(f"商品标题：{product_title[:60]}")

        self._open_all_comments(spider, ctx)
        container_xpath = self._resolve_scroll_container(spider)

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
        filter_clicks = 0
        click_streak = 0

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
                # Virtualized list renders lazily after the scroll: give it time.
                spider.wait(self._w(self.scroll_settle_wait))

                # JD terminal marker: 「N个用户默认评价了该商品」(N is a variable)
                if self._bottom_reached(spider):
                    ctx.log(f"检测到「{BOTTOM_HINT_TEXT}」提示，判定已滚动到评论底部")
                    break

                clicked_filter = False
                if filter_clicks < self.max_fold_clicks and self._try_click_filter_fold(spider, ctx):
                    filter_clicks += 1
                    clicked_filter = True
                    added += harvest()

                if added > 0:
                    no_change_count = 0
                    click_streak = 0
                    end_confirmed = False
                    spider.reset_cooldown_backoff()
                    ctx.log(
                        f"第 {scroll_rounds} 次滚动：新增 {added} 条评论，当前商品累计 {len(collected)} 条"
                        f"（scrollTop={telemetry.get('scroll_top', 0)}/{telemetry.get('scroll_height', 0)}）"
                    )
                    continue

                if clicked_filter and click_streak < 2:
                    click_streak += 1
                    ctx.log(f"第 {scroll_rounds} 次滚动：已点击过滤提示，继续滚动加载")
                    continue

                # Empty round (no new rows and nothing expanded)
                click_streak = 0
                no_change_count += 1
                ctx.log(
                    f"第 {scroll_rounds} 次滚动：暂无新评论"
                    f"（连续无新增 {no_change_count}/{self.max_no_new_scrolls}）"
                )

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
        finally:
            self._close_comment_overlay(spider)

        return collected
