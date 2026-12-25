"""Core SpiderFramework for scripts: zero-arg init, resilient interactions, JS extraction, anti-risk scrolling."""

from __future__ import annotations

import concurrent.futures
import random
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any, TypeVar

from selenium.common.exceptions import (
    ElementClickInterceptedException,
    ElementNotInteractableException,
    InvalidElementStateException,
    InvalidSessionIdException,
    JavascriptException,
    MoveTargetOutOfBoundsException,
    NoSuchElementException,
    NoSuchWindowException,
    StaleElementReferenceException,
    TimeoutException,
    WebDriverException,
)
from selenium.webdriver.common.action_chains import ActionChains
from selenium.webdriver.common.by import By
from selenium.webdriver.common.keys import Keys
from selenium.webdriver.remote.webelement import WebElement

from backend.app.browser.exceptions import BrowserClosedError
from backend.app.browser.manager import BrowserManager
from backend.app.browser.stealth import apply_stealth
from backend.app.core.logging import get_logger
from backend.app.spider.anti_risk import AntiRiskConfig, AntiRiskController
from backend.app.spider.context import TaskStoppedError, get_spider_context

logger = get_logger("spider.framework")

T = TypeVar("T")

# Signals inside WebDriverException messages indicating the browser window/session died.
_DISCONNECT_MARKERS = (
    "no such window",
    "target window already closed",
    "web view not found",
    "chrome not reachable",
    "invalid session id",
    "session deleted because of page crash",
    "not connected to devtools",
    "disconnected:",
    "unable to receive message from renderer",
    "connection refused",
    "max retries exceeded",
    "forcibly closed",
)

_KEY_MAP: dict[str, str] = {
    "ENTER": Keys.ENTER,
    "RETURN": Keys.RETURN,
    "ESC": Keys.ESCAPE,
    "ESCAPE": Keys.ESCAPE,
    "TAB": Keys.TAB,
    "SPACE": Keys.SPACE,
    "BACKSPACE": Keys.BACKSPACE,
    "DELETE": Keys.DELETE,
    "DEL": Keys.DELETE,
    "UP": Keys.ARROW_UP,
    "ARROW_UP": Keys.ARROW_UP,
    "DOWN": Keys.ARROW_DOWN,
    "ARROW_DOWN": Keys.ARROW_DOWN,
    "LEFT": Keys.ARROW_LEFT,
    "ARROW_LEFT": Keys.ARROW_LEFT,
    "RIGHT": Keys.ARROW_RIGHT,
    "ARROW_RIGHT": Keys.ARROW_RIGHT,
    "PAGE_UP": Keys.PAGE_UP,
    "PAGEUP": Keys.PAGE_UP,
    "PAGE_DOWN": Keys.PAGE_DOWN,
    "PAGEDOWN": Keys.PAGE_DOWN,
    "HOME": Keys.HOME,
    "END": Keys.END,
    "CTRL": Keys.CONTROL,
    "CONTROL": Keys.CONTROL,
    "SHIFT": Keys.SHIFT,
    "ALT": Keys.ALT,
}

# Pure-JS single-shot table extraction supporting text nodes and trailing /@attr syntax.
_JS_EXTRACT_TABLE = r"""
const rowXpath = arguments[0];
const columns = arguments[1];

const evalSingle = (expr, contextNode) => {
  const attrMatch = expr.match(/^(.*)\/@([A-Za-z0-9_:-]+)$/);
  if (attrMatch) {
    const baseExpr = attrMatch[1] || '.';
    const attrName = attrMatch[2];
    const node = document.evaluate(
      baseExpr,
      contextNode,
      null,
      XPathResult.FIRST_ORDERED_NODE_TYPE,
      null
    ).singleNodeValue;
    if (!node || !node.getAttribute) return '';
    return (node.getAttribute(attrName) || '').trim();
  }

  const res = document.evaluate(
    expr,
    contextNode,
    null,
    XPathResult.ANY_TYPE,
    null
  );
  if (res.resultType === XPathResult.STRING_TYPE) return (res.stringValue || '').trim();
  if (res.resultType === XPathResult.NUMBER_TYPE) return String(res.numberValue);
  if (res.resultType === XPathResult.BOOLEAN_TYPE) return res.booleanValue ? 'true' : 'false';

  const node = res.iterateNext();
  if (!node) return '';
  if (node.nodeType === Node.ATTRIBUTE_NODE) return (node.value || '').trim();
  return (node.innerText !== undefined ? node.innerText : (node.textContent || '')).trim();
};

const snapshot = document.evaluate(
  rowXpath,
  document,
  null,
  XPathResult.ORDERED_NODE_SNAPSHOT_TYPE,
  null
);
const rows = [];
const colEntries = Object.entries(columns);

for (let i = 0; i < snapshot.snapshotLength; i += 1) {
  const rowNode = snapshot.snapshotItem(i);
  const record = {};
  for (const [colName, colXpath] of colEntries) {
    record[colName] = evalSingle(colXpath, rowNode);
  }
  rows.push(record);
}
return rows;
"""

# Pure-JS single-shot list extraction.
_JS_EXTRACT_LIST = r"""
const xpath = arguments[0];
const attr = arguments[1];
const snapshot = document.evaluate(
  xpath,
  document,
  null,
  XPathResult.ORDERED_NODE_SNAPSHOT_TYPE,
  null
);
const items = [];
for (let i = 0; i < snapshot.snapshotLength; i += 1) {
  const node = snapshot.snapshotItem(i);
  if (!node) continue;
  if (attr) {
    if (attr === 'innerHTML') {
      items.push((node.innerHTML || '').trim());
    } else if (attr === 'outerHTML') {
      items.push((node.outerHTML || '').trim());
    } else if (node.getAttribute) {
      items.push((node.getAttribute(attr) || '').trim());
    } else {
      items.push('');
    }
  } else if (node.nodeType === Node.ATTRIBUTE_NODE) {
    items.push((node.value || '').trim());
  } else {
    items.push((node.innerText !== undefined ? node.innerText : (node.textContent || '')).trim());
  }
}
return items;
"""

# Pure-JS value injection supporting native/Vue/React controlled inputs & contenteditable.
_JS_SET_INPUT_VALUE = r"""
const el = arguments[0];
const value = arguments[1];
const shouldClear = arguments[2];

el.focus();
if (el.isContentEditable) {
  const nextVal = shouldClear ? value : ((el.innerText || '') + value);
  el.innerText = nextVal;
  el.dispatchEvent(new InputEvent('input', { bubbles: true, data: value }));
  el.dispatchEvent(new Event('change', { bubbles: true }));
  return el.innerText;
}

const tag = (el.tagName || '').toUpperCase();
const proto = tag === 'TEXTAREA' ? HTMLTextAreaElement.prototype : HTMLInputElement.prototype;
const setter = Object.getOwnPropertyDescriptor(proto, 'value')?.set;
const nextVal = shouldClear ? value : ((el.value || '') + value);

if (setter) {
  setter.call(el, nextVal);
} else {
  el.value = nextVal;
}
el.dispatchEvent(new Event('input', { bubbles: true }));
el.dispatchEvent(new Event('change', { bubbles: true }));
return el.value;
"""

# Pure-JS segmented smooth scroll (for window or an internal scroll container).
_JS_SEGMENTED_SMOOTH_SCROLL = r"""
const targetEl = arguments[0];  // null => page scrollingElement/window
const totalDelta = arguments[1];  // signed pixel delta (+down / -up)
const segments = Math.max(1, arguments[2]);
const minDelayMs = Math.max(15, arguments[3]);
const maxDelayMs = Math.max(minDelayMs, arguments[4]);
const bumpContainers = arguments[5] === true;
const done = arguments[arguments.length - 1];

const scroller = targetEl || document.scrollingElement || document.documentElement || document.body;
const getTop = function () {
  if (targetEl) return targetEl.scrollTop;
  return window.pageYOffset || scroller.scrollTop || 0;
};
const startTop = getTop();

// Generate human-like ease-in-out weights with slight jitter.
const weights = [];
let weightSum = 0;
for (let i = 0; i < segments; i += 1) {
  const t = (i + 0.5) / segments;
  const bell = Math.sin(Math.PI * t);  // smooth acceleration & deceleration
  const jitter = 0.75 + Math.random() * 0.5;
  const w = Math.max(0.15, bell * jitter);
  weights.push(w);
  weightSum += w;
}

const steps = [];
let allocated = 0;
for (let i = 0; i < segments; i += 1) {
  const step = i === segments - 1
    ? (totalDelta - allocated)
    : Math.round((totalDelta * weights[i]) / weightSum);
  allocated += step;
  steps.push(step);
}

// Wait until the smooth-scroll animation of the previous segment settles.
// Without this wait every next segment cancels the running animation, so the
// accumulated movement is far below the requested delta (page never reaches
// the bottom edge).
const waitSettle = function (callback) {
  let last = null;
  let stable = 0;
  const tick = function () {
    const current = getTop();
    if (last !== null && Math.abs(current - last) < 0.5) {
      stable += 1;
    } else {
      stable = 0;
    }
    last = current;
    if (stable >= 2) {
      callback();
      return;
    }
    window.setTimeout(tick, 25);
  };
  window.setTimeout(tick, 25);
};

const scrollStep = function (delta) {
  if (targetEl) {
    targetEl.scrollBy({ top: delta, behavior: 'smooth' });
    return;
  }
  window.scrollBy({ top: delta, behavior: 'smooth' });
  if (bumpContainers) {
    // Original MediaSpider behaviour: the same delta is pushed into every
    // internal scrollable container (comment drawers, lazy-load lists).
    var all = document.querySelectorAll('*');
    for (var i = 0; i < all.length; i++) {
      var c = all[i];
      if (c.scrollHeight > c.clientHeight + 20 && c.tagName !== 'HTML' && c.tagName !== 'BODY') {
        c.scrollTop += delta;
      }
    }
  }
};

let idx = 0;
const runStep = () => {
  if (idx >= steps.length) {
    waitSettle(() => {
      const endTop = getTop();
      const scrollHeight = scroller.scrollHeight || 0;
      const clientHeight = targetEl ? targetEl.clientHeight : (window.innerHeight || scroller.clientHeight || 0);
      const reachedBottom = (endTop + clientHeight) >= (scrollHeight - 2);
      done({
        scroll_top: Math.round(endTop),
        scroll_height: Math.round(scrollHeight),
        client_height: Math.round(clientHeight),
        moved: Math.round(endTop - startTop),
        reached_bottom: reachedBottom,
        segments_executed: steps.length,
      });
    });
    return;
  }

  const delta = steps[idx];
  idx += 1;

  scrollStep(delta);

  waitSettle(() => {
    const pauseMs = minDelayMs + Math.floor(Math.random() * (maxDelayMs - minDelayMs + 1));
    window.setTimeout(runStep, pauseMs);
  });
};

runStep();
"""


# Original MediaSpider page-scroll JS (restored from the original .pyc).
# It smooth-scrolls the window and then pushes the same delta onto the
# scrolling element and every internal scrollable container (comment drawers).
_JS_LEGACY_PAGE_SCROLL = (
    "var delta = arguments[0];"
    "window.scrollBy({top: delta, behavior: 'smooth'});"
    "var el = document.scrollingElement || document.documentElement;"
    "el.scrollTop += delta;"
    "var all = document.querySelectorAll('*');"
    "for (var i = 0; i < all.length; i++) { var c = all[i];"
    "  if (c.scrollHeight > c.clientHeight + 20 && c.tagName !== 'HTML' && c.tagName !== 'BODY') {"
    "    c.scrollTop += delta;"
    "  } }"
)

# Original MediaSpider container-scroll JS (CSS selector based).
# The original only had a boolean "toBottom" flag; it is generalised to a mode
# string so that 'top' can be supported with the same code path.
_JS_LEGACY_CONTAINER_SCROLL = (
    "var sel = arguments[0];"
    "var mode = arguments[1];"
    "var delta = arguments[2];"
    "var containers = document.querySelectorAll(sel);"
    "var scrolled = false;"
    "for (var i = 0; i < containers.length; i++) { var c = containers[i];"
    "  if (c.scrollHeight > c.clientHeight + 20) {"
    "    if (mode === 'bottom') { c.scrollTop = c.scrollHeight; }"
    "    else if (mode === 'top') { c.scrollTop = 0; }"
    "    else { c.scrollBy({top: delta, behavior: 'smooth'}); }"
    "    scrolled = true;"
    "  }"
    "}"
    "return scrolled;"
)

# Metrics of the first scrollable container matching a CSS selector.
_JS_LEGACY_CONTAINER_METRICS = (
    "var sel = arguments[0];"
    "var containers = document.querySelectorAll(sel);"
    "for (var i = 0; i < containers.length; i++) { var c = containers[i];"
    "  if (c.scrollHeight > c.clientHeight + 20) {"
    "    return {scroll_top: Math.round(c.scrollTop),"
    "            scroll_height: Math.round(c.scrollHeight),"
    "            client_height: Math.round(c.clientHeight),"
    "            reached_bottom: (c.scrollTop + c.clientHeight) >= (c.scrollHeight - 2)};"
    "  }"
    "}"
    "return null;"
)

# Page level scroll metrics / edge detection.
_JS_LEGACY_PAGE_METRICS = (
    "var el = document.scrollingElement || document.documentElement;"
    "var maxH = Math.max(document.body ? document.body.scrollHeight : 0,"
    "                  document.documentElement.scrollHeight);"
    "var viewH = window.innerHeight || el.clientHeight;"
    "return {scroll_top: Math.round(el.scrollTop),"
    "        scroll_height: Math.round(maxH),"
    "        client_height: Math.round(viewH),"
    "        reached_bottom: (el.scrollTop + viewH) >= (maxH - 2),"
    "        reached_top: el.scrollTop <= 1};"
)

# Single-row extraction with relative sub-XPath (original extract_item).
_JS_EXTRACT_ITEM = r"""
var rowXpath = arguments[0];
var cols = arguments[1];
var row = document.evaluate(rowXpath, document, null, XPathResult.FIRST_ORDERED_NODE_TYPE, null).singleNodeValue;
if (!row) return null;
var obj = {};
for (var colName in cols) {
    try {
        var subXpath = cols[colName];
        var node = document.evaluate(subXpath, row, null, XPathResult.FIRST_ORDERED_NODE_TYPE, null);
        if (node.singleNodeValue) {
            obj[colName] = (node.singleNodeValue.textContent || '').trim().replace(/s+/g, ' ');
        } else {
            obj[colName] = '';
        }
    } catch(e) {
        obj[colName] = '';
    }
}
return obj;
"""

# --- Restored legacy constants (original MediaSpider framework surface) ---
COOLDOWN_BACKOFF_MAX_SECONDS = 7200
COOLDOWN_BACKOFF_MAX_STEPS = 8

_JS_EDGE_DELTA = r"""
const el = arguments[0];
const mode = arguments[1];
const node = el || document.scrollingElement || document.documentElement;
const max = el ? el.scrollHeight : Math.max(
  document.body ? document.body.scrollHeight : 0,
  document.documentElement.scrollHeight
);
const view = el ? el.clientHeight : (window.innerHeight || node.clientHeight || 0);
const to = mode === 'bottom' ? Math.max(0, max - view) : 0;
return to - node.scrollTop;
"""

_JS_DETECT_BLOCK = r"""
var title = (document.title || '');
var bodyText = (document.body ? document.body.innerText.slice(0, 3000) : '');
var t = title + ' ' + bodyText;
// Strong blocking phrases: safe to scan in title + visible body text.
var patterns = [
    '访问被拒绝', '拒绝访问', '访问受限', '请求过于频繁', '操作太频繁',
    '系统繁忙', '安全验证', '滑动验证', '拖动滑块', '请完成验证',
    'unusual traffic', 'Access Denied', 'Too Many Requests',
    'RGV587', 'FAIL_SYS_USER_VALIDATE'
];
for (var i = 0; i < patterns.length; i++) {
    if (t.indexOf(patterns[i]) !== -1) return patterns[i];
}
// Weak tokens ('captcha' / '验证码') often appear in normal note text or comments,
// so only match them in the title / URL, in a tiny blocked page, or inside a
// visible captcha-like container.
var weakPatterns = ['captcha', '验证码'];
var head = title + ' ' + (location.href || '');
for (var w = 0; w < weakPatterns.length; w++) {
    if (head.toLowerCase().indexOf(weakPatterns[w]) !== -1) return weakPatterns[w];
}
if (bodyText.length > 0 && bodyText.length < 200) {
    var lowerBody = bodyText.toLowerCase();
    for (var w2 = 0; w2 < weakPatterns.length; w2++) {
        if (lowerBody.indexOf(weakPatterns[w2]) !== -1) return weakPatterns[w2];
    }
}
function isVisible(el) {
    if (!el) return false;
    var style = window.getComputedStyle(el);
    if (!style) return false;
    if (style.display === 'none' || style.visibility === 'hidden' || style.opacity === '0') return false;
    var rect = el.getBoundingClientRect();
    return rect.width > 0 && rect.height > 0;
}
// 滑块/验证码常见容器（仅可见容器才算命中）
var sel = ['.nc-container', '#nc_1_n1z', '.J_MIDDLEWARE_FRAME_WIDGET',
           '.baxia-dialog', '#nocaptcha', '.captcha', 'iframe[src*="punish"]',
           '[id*="captcha" i]', '[class*="captcha" i]', 'iframe[src*="captcha"]',
           'iframe[src*="verify"]', '[class*="verify-bar" i]'];
for (var j = 0; j < sel.length; j++) {
    var nodes = document.querySelectorAll(sel[j]);
    for (var k = 0; k < nodes.length; k++) {
        if (isVisible(nodes[k])) return sel[j];
    }
}
return '';
"""

_JS_PAGE_OVERVIEW = r"""
return JSON.stringify({
  url: location.href,
  title: document.title,
  iframes: document.querySelectorAll('iframe').length,
  links: document.querySelectorAll('a').length,
  inputs: document.querySelectorAll('input,textarea').length,
  scrollHeight: Math.max(
    document.body ? document.body.scrollHeight : 0,
    document.documentElement.scrollHeight
  )
});
"""


class KEYS:
    """keyboard() 可用的按键常量（IDE 输入 KEYS. 即可补全提示可用按键）

    用法：
        spider.keyboard(KEYS.Enter)        # 回车
        spider.keyboard(KEYS.Ctrl + KEYS.C)  # 组合键（或直接写 "Ctrl+C"）
    """

    ENTER = Keys.ENTER
    Enter = Keys.ENTER
    TAB = Keys.TAB
    Tab = Keys.TAB
    ESCAPE = Keys.ESCAPE
    Esc = Keys.ESCAPE
    BACKSPACE = Keys.BACKSPACE
    Backspace = Keys.BACKSPACE
    SPACE = Keys.SPACE
    Space = Keys.SPACE
    CONTROL = Keys.CONTROL
    Ctrl = Keys.CONTROL
    ALT = Keys.ALT
    Alt = Keys.ALT
    SHIFT = Keys.SHIFT
    Shift = Keys.SHIFT
    PAGE_UP = Keys.PAGE_UP
    PageUp = Keys.PAGE_UP
    PAGE_DOWN = Keys.PAGE_DOWN
    PageDown = Keys.PAGE_DOWN
    ARROW_UP = Keys.ARROW_UP
    ArrowUp = Keys.ARROW_UP
    ARROW_DOWN = Keys.ARROW_DOWN
    ArrowDown = Keys.ARROW_DOWN
    ARROW_LEFT = Keys.ARROW_LEFT
    ArrowLeft = Keys.ARROW_LEFT
    ARROW_RIGHT = Keys.ARROW_RIGHT
    ArrowRight = Keys.ARROW_RIGHT


def _xpath_literal(text: str) -> str:
    """Safely encode arbitrary string (containing ' or \") as an XPath literal."""
    if "'" not in text:
        return f"'{text}'"
    if '"' not in text:
        return f'"{text}"'
    parts = text.split("'")
    tokens: list[str] = []
    for idx, part in enumerate(parts):
        if part:
            tokens.append(f"'{part}'")
        if idx < len(parts) - 1:
            tokens.append('"\'"')
    return f"concat({', '.join(tokens)})"


def _is_disconnect_exception(exc: Exception) -> bool:
    if isinstance(exc, (InvalidSessionIdException, NoSuchWindowException, BrowserClosedError)):
        return True
    if isinstance(exc, WebDriverException):
        msg = str(exc).lower()
        return any(marker in msg for marker in _DISCONNECT_MARKERS)
    return False


class SpiderFramework:
    """High-level scraping API with platform-injected driver and built-in anti-risk controls.

    Scripts construct this with zero arguments:
        spider = SpiderFramework()
    """

    # Global driver provider (original classmethod set_driver_provider).
    _driver_provider: Callable[[], Any] | None = None

    def __init__(self, *, anti_risk: AntiRiskConfig | None = None) -> None:
        ctx = get_spider_context()
        self._driver = ctx.driver
        if self._driver is None and type(self)._driver_provider is not None:
            self._driver = type(self)._driver_provider()
        self._browser_manager: BrowserManager | None = ctx.browser_manager
        self._stop_check = ctx.stop_check
        effective_anti_risk = anti_risk or ctx.anti_risk or AntiRiskConfig()
        self.anti_risk = AntiRiskController(effective_anti_risk)
        self._closed = False
        # Restored legacy state (original MediaSpider framework surface).
        self._log_callback: Callable[[str, str], None] | None = None
        self._global_delay: tuple[float, float] = (0.0, 0.0)
        self._scroll_count = 0
        self._last_scroll_at: float | None = None
        self._scroll_interval_range: tuple[float, float] = (2.0, 5.0)
        self._cooldown_every = 0
        self._cooldown_seconds: tuple[float, float] = (60.0, 120.0)
        self._cooldown_backoff = 0
        self._sheets: dict[str, dict[str, Any]] = {}
        self._current_sheet = "Sheet1"
        self._headers: list[str] = []
        self._current_row: dict[str, Any] = {}
        self.extracted_data: list[dict[str, Any]] = []
        self._row_index = 0

    @property
    def driver(self) -> Any:
        return self._driver

    # ------------------------------------------------------------------
    # Liveness & Fast-Abort Guards
    # ------------------------------------------------------------------
    @classmethod
    def set_driver_provider(cls, provider: Callable[[], Any] | None) -> None:
        """设置全局 driver provider - 平台启动浏览器后调用（原版 classmethod）。"""
        cls._driver_provider = provider

    def _check_stopped(self) -> None:
        """检查停止标志，已停止则抛出异常中断脚本（原版语义）。"""
        if self._stop_check is not None and self._stop_check():
            raise TaskStoppedError("执行已手动停止")
        if self._closed:
            raise BrowserClosedError("浏览器会话已关闭。")

    def _browser_alive(self) -> bool:
        """检测浏览器是否仍存活（用户可能手动关闭窗口导致 driver 失效）。"""
        if self._closed:
            return False
        if self._browser_manager is not None:
            try:
                return bool(self._browser_manager.is_alive())
            except Exception:  # noqa: BLE001 - liveness probe must never raise
                return False
        try:
            self._driver.title
            return True
        except Exception:  # noqa: BLE001
            return False

    def _sleep_interruptible(self, seconds: float) -> None:
        """分段 sleep，期间检查停止标志，实现可中断的等待（原版语义）。"""
        remaining = max(0.0, float(seconds))
        while remaining > 0:
            self._check_stopped()
            slice_seconds = min(0.2, remaining)
            self.anti_risk.interruptible_sleep(slice_seconds, self._ensure_alive)
            remaining -= slice_seconds

    def _ensure_alive(self) -> None:
        if self._stop_check is not None and self._stop_check():
            raise TaskStoppedError("用户已请求停止当前采集任务。")
        if self._closed:
            raise BrowserClosedError("浏览器会话已关闭。")
        if self._browser_manager is not None:
            self._browser_manager.ensure_alive()

    def _prepare_stealth(self) -> None:
        """Re-apply the stealth script on the active tab (best effort).

        ChromeDriver registers its own document-start script per target, so a
        tab that appeared after the session started carries the driver
        markers (cdc_*) again. The stealth script is registered per target as
        well, so it has to be prepared for the new tab too.
        """
        driver = self._driver
        if driver is None:
            return
        try:
            apply_stealth(driver)
        except Exception:
            pass

    def _call_webdriver(self, fn: Callable[[], T]) -> T:
        """Execute a WebDriver call while monitoring browser liveness to avoid long hangs."""
        self._ensure_alive()

        # When no BrowserManager process monitor is attached (e.g. unit mocks), run directly.
        if self._browser_manager is None:
            try:
                return fn()
            except Exception as exc:
                if _is_disconnect_exception(exc):
                    raise BrowserClosedError(f"浏览器连接中断: {exc}") from exc
                raise

        pool = concurrent.futures.ThreadPoolExecutor(max_workers=1)
        future = pool.submit(fn)
        poll_sec = self.anti_risk.config.liveness_poll_interval

        try:
            while True:
                try:
                    return future.result(timeout=poll_sec)
                except concurrent.futures.TimeoutError:
                    # Fast OS + CDP check while WebDriver command is in-flight.
                    if not self._browser_manager.is_alive():
                        logger.warning("WebDriver 调用期间检测到浏览器已关闭，立即中止并回收连接")
                        self._browser_manager.force_cleanup_dead()
                        raise BrowserClosedError("检测到浏览器被手动关闭，已快速中止阻塞调用。")
        except BrowserClosedError:
            raise
        except Exception as exc:
            if _is_disconnect_exception(exc) or not self._browser_manager.is_alive():
                self._browser_manager.force_cleanup_dead()
                raise BrowserClosedError(f"浏览器已关闭或失去连接: {exc}") from exc
            raise
        finally:
            pool.shutdown(wait=False, cancel_futures=True)

    # ------------------------------------------------------------------
    # Internal Element Helpers
    # ------------------------------------------------------------------
    def _find_element(self, xpath: str, timeout: float = 10.0) -> WebElement:
        deadline = time.monotonic() + max(0.0, timeout)
        while True:
            self._ensure_alive()
            elements = self._call_webdriver(lambda: self._driver.find_elements(By.XPATH, xpath))
            if elements:
                return elements[0]
            if time.monotonic() >= deadline:
                raise NoSuchElementException(f"等待元素超时 ({timeout}s): {xpath}")
            self.anti_risk.interruptible_sleep(0.15, self._ensure_alive)

    def _find_text_element(
        self,
        text: str,
        exact: bool = False,
        timeout: float = 10.0,
    ) -> WebElement:
        lit = _xpath_literal(text)
        if exact:
            # Prefer leaf/most-specific visible element whose normalized text equals text.
            xpath = (
                f"//*[not(self::script or self::style) "
                f"and normalize-space(.)={lit} "
                f"and not(.//*[normalize-space(.)={lit}])]"
            )
        else:
            xpath = (
                f"//*[not(self::script or self::style) "
                f"and contains(normalize-space(.), {lit}) "
                f"and not(.//*[contains(normalize-space(.), {lit})])]"
            )

        deadline = time.monotonic() + max(0.0, timeout)
        while True:
            self._ensure_alive()
            candidates = self._call_webdriver(lambda: self._driver.find_elements(By.XPATH, xpath))
            for el in candidates:
                try:
                    if el.is_displayed():
                        return el
                except StaleElementReferenceException:
                    continue
            if candidates:
                return candidates[0]
            if time.monotonic() >= deadline:
                raise NoSuchElementException(
                    f"未找到文本元素 (exact={exact}, timeout={timeout}s): {text!r}"
                )
            self.anti_risk.interruptible_sleep(0.15, self._ensure_alive)

    def _scroll_element_to_center(self, element: WebElement) -> None:
        self._call_webdriver(
            lambda: self._driver.execute_script(
                "arguments[0].scrollIntoView({behavior: 'smooth', block: 'center', inline: 'center'});",
                element,
            )
        )
        self.anti_risk.interruptible_sleep(0.25, self._ensure_alive)

    def _click_element_with_fallback(self, element: WebElement, label: str) -> bool:
        self._scroll_element_to_center(element)
        try:
            self._call_webdriver(element.click)
            return True
        except (
            ElementClickInterceptedException,
            ElementNotInteractableException,
            MoveTargetOutOfBoundsException,
            JavascriptException,
            WebDriverException,
        ) as exc:
            if _is_disconnect_exception(exc):
                raise BrowserClosedError(f"点击期间浏览器断开连接: {exc}") from exc
            logger.info("常规点击被遮挡或失败，切换 JS 点击兜底 | target=%s reason=%s", label, type(exc).__name__)
            self._call_webdriver(lambda: self._driver.execute_script("arguments[0].click();", element))
            return True

    # ------------------------------------------------------------------
    # Navigation & Interaction API
    # ------------------------------------------------------------------
    def goto(self, url: str, timeout: float = 30.0) -> bool:
        """Navigate to url; on page load timeout (default 30s), stop loading without raising."""
        self.anti_risk.before_action(self._ensure_alive)
        self._call_webdriver(lambda: self._driver.set_page_load_timeout(timeout))
        try:
            self._call_webdriver(lambda: self._driver.get(url))
            return True
        except TimeoutException:
            logger.warning("页面加载超时（%.1fs），执行 window.stop() 停止加载并继续: %s", timeout, url)
            try:
                self._call_webdriver(lambda: self._driver.execute_script("window.stop();"))
            except BrowserClosedError:
                raise
            except Exception:
                pass
            return False

    def click(self, xpath: str, timeout: float = 10.0) -> bool:
        """Scroll element into viewport center and click; falls back to JS click if obscured."""
        self.anti_risk.before_action(self._ensure_alive)
        element = self._find_element(xpath, timeout=timeout)
        return self._click_element_with_fallback(element, xpath)

    def click_text(self, text: str, exact: bool = False, timeout: float = 10.0) -> bool:
        """Find element by visible text, scroll to center, and click with JS fallback."""
        self.anti_risk.before_action(self._ensure_alive)
        element = self._find_text_element(text, exact=exact, timeout=timeout)
        return self._click_element_with_fallback(element, f"text:{text}")

    def input(
        self,
        xpath: str,
        text: str,
        clear: bool = True,
        timeout: float = 10.0,
    ) -> bool:
        """Input text into an element; falls back to JS value injection + events on failure."""
        self.anti_risk.before_action(self._ensure_alive)
        element = self._find_element(xpath, timeout=timeout)
        self._scroll_element_to_center(element)

        try:
            self._call_webdriver(element.click)
            if clear:
                self._call_webdriver(element.clear)
            self._call_webdriver(lambda: element.send_keys(text))

            # Verify value actually landed for standard form inputs.
            current_val = self._call_webdriver(
                lambda: self._driver.execute_script(
                    "return arguments[0].isContentEditable ? arguments[0].innerText : arguments[0].value;",
                    element,
                )
            )
            if current_val is not None and text in str(current_val):
                return True
            logger.info("常规输入后值未生效，启用 JS 注入兜底 | xpath=%s", xpath)
        except (
            ElementNotInteractableException,
            InvalidElementStateException,
            ElementClickInterceptedException,
            WebDriverException,
        ) as exc:
            if _is_disconnect_exception(exc):
                raise BrowserClosedError(f"输入期间浏览器断开连接: {exc}") from exc
            logger.info("常规输入失败，启用 JS 注入值兜底 | xpath=%s reason=%s", xpath, type(exc).__name__)

        self._call_webdriver(
            lambda: self._driver.execute_script(_JS_SET_INPUT_VALUE, element, text, clear)
        )
        return True

    def wait(self, seconds: float | tuple[float, float] = 1.0) -> None:
        """Interruptible wait (accepts fixed seconds or (min, max) random range)."""
        if isinstance(seconds, tuple):
            low, high = seconds
            duration = random.uniform(low, high)
        else:
            duration = float(seconds)
        self.anti_risk.interruptible_sleep(duration, self._ensure_alive)

    def keyboard(self, key: str, xpath: str | None = None) -> None:
        """Send a special key, key combo (e.g. 'CTRL+A'), or text to target/active element."""
        self.anti_risk.before_action(self._ensure_alive)
        target_el = self._find_element(xpath) if xpath else None
        normalized = key.strip().upper()

        if "+" in normalized:
            parts = [p.strip() for p in normalized.split("+") if p.strip()]
            modifiers = [_KEY_MAP.get(p, p.lower()) for p in parts[:-1]]
            final_key = _KEY_MAP.get(parts[-1], parts[-1].lower())

            def _send_combo() -> None:
                actions = ActionChains(self._driver)
                if target_el is not None:
                    actions.click(target_el)
                for mod in modifiers:
                    actions.key_down(mod)
                actions.send_keys(final_key)
                for mod in reversed(modifiers):
                    actions.key_up(mod)
                actions.perform()

            self._call_webdriver(_send_combo)
            return

        mapped = _KEY_MAP.get(normalized, key)

        def _send_single() -> None:
            if target_el is not None:
                target_el.send_keys(mapped)
            else:
                ActionChains(self._driver).send_keys(mapped).perform()

        self._call_webdriver(_send_single)

    def exists(self, xpath: str, timeout: float = 0.0) -> bool:
        """Return True if at least one element matching xpath exists."""
        deadline = time.monotonic() + max(0.0, timeout)
        while True:
            self._ensure_alive()
            found = self._call_webdriver(lambda: self._driver.find_elements(By.XPATH, xpath))
            if found:
                return True
            if time.monotonic() >= deadline:
                return False
            self.anti_risk.interruptible_sleep(0.15, self._ensure_alive)

    def exists_text(self, text: str, exact: bool = False, timeout: float = 0.0) -> bool:
        """Return True if visible text exists on the current page."""
        lit = _xpath_literal(text)
        if exact:
            xpath = f"//*[not(self::script or self::style) and normalize-space(.)={lit}]"
        else:
            xpath = f"//*[not(self::script or self::style) and contains(normalize-space(.), {lit})]"
        return self.exists(xpath, timeout=timeout)

    # ------------------------------------------------------------------
    # Data Extraction API
    # ------------------------------------------------------------------
    def extract(self, xpath: str, attr: str | None = None, default: str = "") -> str:
        """Extract text (or attribute) of the first element matching xpath."""
        items = self.extract_list(xpath, attr=attr)
        return items[0] if items else default

    def extract_list(self, xpath: str, attr: str | None = None) -> list[str]:
        """Batch-extract text (or attribute) of all matching elements via one JS call."""
        result = self._call_webdriver(
            lambda: self._driver.execute_script(_JS_EXTRACT_LIST, xpath, attr)
        )
        return list(result) if isinstance(result, list) else []

    def extract_table(
        self,
        row_xpath: str,
        columns: dict[str, str],
    ) -> list[dict[str, str]]:
        """Extract structured rows in a single JS call from row_xpath + {col: rel_xpath}."""
        if not columns:
            return []
        result = self._call_webdriver(
            lambda: self._driver.execute_script(_JS_EXTRACT_TABLE, row_xpath, columns)
        )
        return list(result) if isinstance(result, list) else []

    def extract_item(
        self,
        row_xpath: str,
        columns: dict[str, str],
    ) -> dict[str, str]:
        """对单个元素提取多字段，返回字典（逐条采集，不批量）。

        与 extract_table 不同，只提取第一个匹配元素的各字段，子 XPath 相对于
        该元素（以 "." 开头）。找不到元素返回空字典。
        """
        if not columns:
            return {}
        try:
            result = self._call_webdriver(
                lambda: self._driver.execute_script(_JS_EXTRACT_ITEM, row_xpath, columns)
            )
        except Exception as exc:  # noqa: BLE001 - single row extraction must not abort a run
            logger.warning("[框架] 单条提取失败: %s", exc)
            self._log(f"[单条提取] 失败: {exc}")
            return {}
        if not isinstance(result, dict) or not result:
            self._log(f"[单条提取] 未找到元素: {row_xpath}")
            return {}
        self._log(f"[单条提取] {row_xpath} → {str(result)[:60]}...")
        return dict(result)

    # ------------------------------------------------------------------
    # Anti-Risk Scrolling API (Page + Internal Container)
    # ------------------------------------------------------------------
    # ------------------------------------------------------------------
    # Scrolling (restored original MediaSpider semantics + config engine)
    # ------------------------------------------------------------------
    def _execute_anti_risk_scroll(
        self,
        target_element: WebElement | None,
        distance: int | str | None,
        direction: str,
        *,
        bump_containers: bool = False,
    ) -> dict[str, Any]:
        """Config-driven scroll engine: JS segmented smooth scroll + anti-risk pacing."""
        timing = self.anti_risk.before_scroll(self._ensure_alive)
        self._scroll_guard()
        self._maybe_cooldown()
        edge = None
        if isinstance(distance, str) and distance.strip().lower() in {"bottom", "top"}:
            edge = distance.strip().lower()
        abs_dist, segments, min_ms, max_ms = self.anti_risk.choose_scroll_params(None if edge else distance)
        if edge:
            telemetry = self._scroll_to_edge(
                target_element, edge, segments, min_ms, max_ms, bump_containers
            )
        else:
            signed_delta = -abs_dist if direction.strip().lower() == "up" else abs_dist
            telemetry = self._run_segmented_scroll(
                target_element, signed_delta, segments, min_ms, max_ms, bump_containers
            )
        post_pause = self.anti_risk.after_scroll(self._ensure_alive)

        self._scroll_count += 1
        self._mark_scrolled()
        telemetry.update(
            {
                "scroll_count": self.anti_risk.scroll_count,
                "cooldown_count": self.anti_risk.cooldown_count,
                "waited_interval_seconds": timing["interval_seconds"],
                "waited_cooldown_seconds": timing["cooldown_seconds"],
                "post_pause_seconds": post_pause,
            }
        )
        return telemetry

    def _run_segmented_scroll(
        self,
        target_element: WebElement | None,
        signed_delta: int,
        segments: int,
        min_ms: int,
        max_ms: int,
        bump_containers: bool = False,
    ) -> dict[str, Any]:
        """Run one JS segmented smooth scroll and return its telemetry."""
        result = self._call_webdriver(
            lambda: self._driver.execute_async_script(
                _JS_SEGMENTED_SMOOTH_SCROLL,
                target_element,
                signed_delta,
                segments,
                min_ms,
                max_ms,
                bump_containers,
            )
        )
        return dict(result) if isinstance(result, dict) else {}

    def _scroll_to_edge(
        self,
        target_element: WebElement | None,
        edge: str,
        segments: int,
        min_ms: int,
        max_ms: int,
        bump_containers: bool = False,
    ) -> dict[str, Any]:
        """Keep scrolling until the edge is really reached (lazy loading may grow the page)."""
        limit = max(1, int(self.anti_risk.config.legacy_scroll_edge_iterations))
        telemetry: dict[str, Any] = {}
        for _ in range(limit):
            signed_delta = self._measure_edge_delta(target_element, edge)
            if signed_delta == 0:
                break
            telemetry = self._run_segmented_scroll(
                target_element, signed_delta, segments, min_ms, max_ms, bump_containers
            )
            if edge == "bottom" and telemetry.get("reached_bottom"):
                break
            if edge == "top" and int(telemetry.get("scroll_top", 0)) <= 1:
                break
            self.anti_risk.interruptible_sleep(
                max(0.05, min_ms / 1000.0), self._ensure_alive
            )
        return telemetry

    def _measure_edge_delta(self, target_element: WebElement | None, mode: str) -> int:
        """Measure the remaining scroll distance to the page/container edge."""
        try:
            delta = self._call_webdriver(
                lambda: self._driver.execute_script(_JS_EDGE_DELTA, target_element, mode)
            )
        except Exception:  # noqa: BLE001 - fall back to a plain downward scroll
            delta = 0
        try:
            return int(delta)
        except (TypeError, ValueError):
            return 0

    def scroll_page(
        self,
        distance: int | str | None = None,
        direction: str = "down",
    ) -> dict[str, Any]:
        """Human-paced pure-JS segmented smooth scroll on the main window with built-in anti-risk."""
        return self._execute_anti_risk_scroll(None, distance=distance, direction=direction)

    @staticmethod
    def _is_xpath_selector(selector: str) -> bool:
        """True when the selector is an XPath expression instead of a CSS selector."""
        text = str(selector).strip()
        return text.startswith(("/", "(", "./")) or "//" in text

    @staticmethod
    def _container_delta(pixels: int | str | None, direction: str) -> int:
        """Signed pixel delta for a container scroll (original default: 500px)."""
        try:
            amount = 500 if pixels is None else int(pixels)
        except (TypeError, ValueError):
            amount = 500
        return -amount if str(direction).strip().lower() == "up" else amount

    def _legacy_page_scroll(self, delta: int) -> None:
        """Run the original page-scroll JS (window + every internal scrollable container)."""
        self._call_webdriver(
            lambda: self._driver.execute_script(_JS_LEGACY_PAGE_SCROLL, delta, delta, delta)
        )

    def _page_scroll_height(self) -> int:
        """Total scrollable page height (document body / element)."""
        try:
            value = self._call_webdriver(
                lambda: self._driver.execute_script(
                    "return Math.max(document.body.scrollHeight, document.documentElement.scrollHeight);"
                )
            )
            return int(value)
        except Exception:  # noqa: BLE001 - unknown height must not break the scroll
            return 0

    def _page_metrics(self) -> dict[str, Any]:
        """Current page scroll position / edge flags."""
        try:
            result = self._call_webdriver(
                lambda: self._driver.execute_script(_JS_LEGACY_PAGE_METRICS)
            )
        except Exception:  # noqa: BLE001
            return {}
        return dict(result) if isinstance(result, dict) else {}

    def _element_metrics(self, element: WebElement) -> dict[str, Any]:
        """Current scroll position / edge flags of one container element."""
        try:
            result = self._call_webdriver(
                lambda: self._driver.execute_script(
                    "var c = arguments[0];"
                    "return {scroll_top: Math.round(c.scrollTop),"
                    "        scroll_height: Math.round(c.scrollHeight),"
                    "        client_height: Math.round(c.clientHeight),"
                    "        reached_bottom: (c.scrollTop + c.clientHeight) >= (c.scrollHeight - 2)};",
                    element,
                )
            )
        except Exception:  # noqa: BLE001
            return {}
        return dict(result) if isinstance(result, dict) else {}

    def _container_metrics(self, selector: str) -> dict[str, Any]:
        """Current scroll position / edge flags of the first scrollable CSS-matched container."""
        try:
            result = self._call_webdriver(
                lambda: self._driver.execute_script(
                    _JS_LEGACY_CONTAINER_METRICS, selector
                )
            )
        except Exception:  # noqa: BLE001
            return {}
        return dict(result) if isinstance(result, dict) else {}

    def scroll(
        self,
        pixels: int | str | None = 500,
        direction: str = "down",
    ) -> dict[str, Any]:
        """滚动页面（还原原版 MediaSpider 语义）

        原版行为（依据原版 .pyc 字节码还原）：

        - scroll('bottom') / scroll('top')：按 max(400, 页面高/段数) 分段滚动，
          段间随机等待 1.0~2.5 秒，最多 30 段，直到真正到达页面边缘；
        - scroll(500)：每段 150~300px 逐段滚动，20% 概率插入一次 20~50px
          的回滚（模拟人类犹豫）；
        - 每次滚动同时作用于页面与所有内部可滚动容器（评论抽屉等）。
        """
        cfg = self.anti_risk.config
        self._apply_delay()
        self._check_stopped()
        self._scroll_guard()
        self._maybe_cooldown()
        try:
            if isinstance(pixels, str):
                pos = pixels.strip().lower()
                is_bottom = pos == "bottom"
                sign = 1 if is_bottom else -1
                max_h = self._page_scroll_height()
                segments = random.randint(5, 8)
                step = max(400, int(max_h / segments)) if segments else 400
                for _ in range(max(1, int(cfg.legacy_scroll_edge_iterations))):
                    self._check_stopped()
                    self._legacy_page_scroll(sign * step)
                    self._sleep_interruptible(
                        random.uniform(*cfg.legacy_scroll_step_delay_range)
                    )
                    metrics = self._page_metrics()
                    if is_bottom and metrics.get("reached_bottom"):
                        break
                    if not is_bottom and metrics.get("reached_top"):
                        break
                self._log(f"[滚动] 已滚到页面{'底部' if is_bottom else '顶部'}")
            else:
                going_down = str(direction).strip().lower() == "down"
                total = int(pixels) if going_down else -int(pixels)
                direction_name = "向下" if going_down else "向上"
                sign = 1 if total > 0 else -1
                remaining = abs(total)
                while remaining > 0:
                    self._check_stopped()
                    seg = random.randint(*cfg.legacy_scroll_segment_range)
                    seg = min(seg, remaining)
                    self._legacy_page_scroll(sign * seg)
                    remaining -= seg
                    self._sleep_interruptible(
                        random.uniform(*cfg.legacy_scroll_step_delay_range)
                    )
                    if (
                        random.random() < cfg.legacy_scroll_pause_probability
                        and remaining > 0
                    ):
                        back = random.randint(*cfg.legacy_scroll_back_range)
                        self._legacy_page_scroll(-sign * back)
                        self._sleep_interruptible(
                            random.uniform(*cfg.legacy_scroll_back_delay_range)
                        )
                self._log(f"[滚动] {direction_name}滚动 {total}px（分段平滑完成）")
        except (TaskStoppedError, BrowserClosedError):
            # 停止信号与浏览器断开必须向上抛出，不能被"滚动失败"吞掉。
            raise
        except Exception as exc:  # noqa: BLE001 - original behaviour: log and continue
            logger.warning("[框架] 滚动失败: %s", exc)
            self._log(f"[滚动] 滚动失败: {exc}")
        finally:
            self._mark_scrolled()
            self._sleep_interruptible(random.uniform(*cfg.legacy_scroll_settle_range))
        metrics = self._page_metrics()
        self._scroll_count += 1
        return {
            "scroll_top": int(metrics.get("scroll_top", 0)),
            "scroll_height": int(metrics.get("scroll_height", 0)),
            "client_height": int(metrics.get("client_height", 0)),
            "reached_bottom": bool(metrics.get("reached_bottom")),
            "reached_top": bool(metrics.get("reached_top")),
            "scroll_count": self._scroll_count,
        }

    def scroll_container(
        self,
        selector: str,
        pixels: int | str | None = 500,
        direction: str = "down",
        timeout: float = 10.0,
        *,
        distance: int | str | None = None,
    ) -> dict[str, Any]:
        """滚动内部可滚动容器（还原原版 MediaSpider 语义）

        - selector 同时支持 CSS 选择器（原版用法，如 '[class*="comments--"]'）
          与 XPath（当前项目配置驱动用法）；
        - pixels='bottom' 直接把容器 scrollTop 置为 scrollHeight（原版行为，
          用于触发评论列表懒加载），'top' 归零；
        - 其余情况按像素平滑滚动，direction='up' 反向。
        """
        if distance is not None:
            pixels = distance
        to_bottom = isinstance(pixels, str) and pixels.strip().lower() == "bottom"
        to_top = isinstance(pixels, str) and pixels.strip().lower() == "top"
        timing = self.anti_risk.before_scroll(self._ensure_alive)
        self._scroll_guard()
        self._maybe_cooldown()
        scrolled = False
        metrics: dict[str, Any] = {}
        before: dict[str, Any] = {}
        try:
            if self._is_xpath_selector(selector):
                element = self._find_element(selector, timeout=timeout)
                before = self._element_metrics(element)
                if to_bottom:
                    self._call_webdriver(
                        lambda: self._driver.execute_script(
                            "arguments[0].scrollTop = arguments[0].scrollHeight;", element
                        )
                    )
                elif to_top:
                    self._call_webdriver(
                        lambda: self._driver.execute_script(
                            "arguments[0].scrollTop = 0;", element
                        )
                    )
                else:
                    delta = self._container_delta(pixels, direction)
                    self._call_webdriver(
                        lambda: self._driver.execute_script(
                            "arguments[0].scrollBy({top: arguments[1], behavior: 'smooth'});",
                            element,
                            delta,
                        )
                    )
                scrolled = True
                # Let the smooth animation settle before measuring the new position.
                self.anti_risk.interruptible_sleep(0.25, self._ensure_alive)
                metrics = self._element_metrics(element)
            else:
                before = self._container_metrics(selector)
                mode = "bottom" if to_bottom else ("top" if to_top else "scroll")
                delta = 0 if mode != "scroll" else self._container_delta(pixels, direction)
                result = self._call_webdriver(
                    lambda: self._driver.execute_script(
                        _JS_LEGACY_CONTAINER_SCROLL, selector, mode, delta
                    )
                )
                scrolled = bool(result)
                if mode == "scroll":
                    self.anti_risk.interruptible_sleep(0.25, self._ensure_alive)
                metrics = self._container_metrics(selector)
        except Exception as exc:  # noqa: BLE001 - container scroll must not abort a run
            logger.warning("[框架] 容器滚动失败: %s", exc)
            self._log(f"[滚动] 容器滚动失败: {exc}")
        post_pause = self.anti_risk.after_scroll(self._ensure_alive)
        self._scroll_count += 1
        self._mark_scrolled()
        moved = int(metrics.get("scroll_top", 0)) - int(before.get("scroll_top", 0))
        telemetry = {
            "scrolled": scrolled,
            "moved": moved,
            "scroll_top": int(metrics.get("scroll_top", 0)),
            "scroll_height": int(metrics.get("scroll_height", 0)),
            "client_height": int(metrics.get("client_height", 0)),
            "reached_bottom": bool(metrics.get("reached_bottom")),
            "scroll_count": self.anti_risk.scroll_count,
            "cooldown_count": self.anti_risk.cooldown_count,
            "waited_interval_seconds": timing["interval_seconds"],
            "waited_cooldown_seconds": timing["cooldown_seconds"],
            "post_pause_seconds": post_pause,
        }
        if scrolled:
            if to_bottom:
                self._log(f"[滚动] 容器 {selector} 滚到底部")
            else:
                self._log(f"[滚动] 容器 {selector} 滚动 {telemetry['scroll_top']}px")
        else:
            self._log(f"[滚动] 未找到可滚动容器: {selector}")
        return telemetry

    # ------------------------------------------------------------------
    # Tab & Lifecycle Management API
    # ------------------------------------------------------------------
    def switch_tab(self, index: int = -1) -> str:
        """Switch to browser tab by index (default -1 = latest tab) and return its handle."""
        self.anti_risk.before_action(self._ensure_alive)
        handles = self._call_webdriver(lambda: list(self._driver.window_handles))
        if not handles:
            raise BrowserClosedError("没有可用的浏览器标签页。")
        target_handle = handles[index]
        self._call_webdriver(lambda: self._driver.switch_to.window(target_handle))
        # A tab that was opened later carries the driver markers again - the
        # stealth script is registered per target, so prepare the new one.
        self._prepare_stealth()
        return target_handle

    def close_tab(self, index: int | None = None) -> None:
        """Close the specified tab (or current tab) and switch safely to a remaining tab."""
        self.anti_risk.before_action(self._ensure_alive)
        handles = self._call_webdriver(lambda: list(self._driver.window_handles))
        if not handles:
            return

        if index is not None:
            target = handles[index]
            self._call_webdriver(lambda: self._driver.switch_to.window(target))
        else:
            target = self._call_webdriver(lambda: self._driver.current_window_handle)

        self._call_webdriver(self._driver.close)

        remaining = [h for h in handles if h != target]
        if remaining:
            self._call_webdriver(lambda: self._driver.switch_to.window(remaining[-1]))
            self._prepare_stealth()

    # ------------------------------------------------------------------
    # Restored legacy API (original MediaSpider 20261126-1425 build)
    # The original plugin scripts under backend/app/plugins/legacy/ call these
    # names directly, so their semantics are reproduced here one by one.
    # ------------------------------------------------------------------
    def _log(self, message: str) -> None:
        """Emit a framework log line to the logger and the optional callback."""
        logger.info(message)
        if self._log_callback is not None:
            try:
                self._log_callback("INFO", message)
            except Exception:  # noqa: BLE001 - logging must never break a script
                pass

    def set_log_callback(self, callback: Callable[[str, str], None] | None) -> None:
        """Route framework log lines to a callback (level, message)."""
        self._log_callback = callback

    def set_delay(self, min_delay: float, max_delay: float | None = None, unit: str = "seconds") -> None:
        """设置全局操作时延 - 每个框架操作前自动等待

        Args:
            min_delay: 最小等待时间
            max_delay: 最大等待时间（在 min~max 间随机），不传则固定等 min_delay
            unit: 'seconds'（默认）或 'ms'（毫秒）
        """
        if max_delay is None:
            max_delay = min_delay
        factor = 0.001 if str(unit).lower() == "ms" else 1.0
        low = max(0.0, float(min_delay) * factor)
        high = max(low, float(max_delay) * factor)
        self._global_delay = (low, high)
        self._log(f"[时延] 全局时延已设置: {min_delay}~{max_delay} {unit}")

    def _apply_delay(self) -> None:
        """应用全局时延（每个操作前叠加）"""
        low, high = self._global_delay
        if high <= 0:
            return
        seconds = random.uniform(low, high) if high > low else low
        self.anti_risk.interruptible_sleep(seconds, self._ensure_alive)
        logger.debug("[框架] 全局时延: %.2fs", seconds)

    def set_scroll_cooldown(self, every: int, seconds: float | tuple[float, float] | None = None) -> None:
        """设置分批长冷却：每滚动 N 次，长休眠一段时间再继续

        平台限流多按"单会话累计请求量"判定（滑动窗口），而非瞬时 QPS。
        """
        self._cooldown_every = int(every or 0)
        if seconds is None:
            self._cooldown_seconds = (60.0, 120.0)
        elif isinstance(seconds, (int, float)):
            self._cooldown_seconds = (float(seconds), float(seconds))
        else:
            low, high = float(seconds[0]), float(seconds[1])
            self._cooldown_seconds = (min(low, high), max(low, high))
        if self._cooldown_every <= 0:
            self._log("[冷却] 分批长冷却已关闭")
            return
        low, high = self._cooldown_seconds
        self._log(
            f"[冷却] 分批长冷却已启用: 每滚动 {self._cooldown_every} 次，"
            f"休眠 {low:.0f}~{high:.0f} 秒"
        )

    def _scroll_guard(self) -> None:
        """滚动防风控：保证两次滚动之间至少间隔随机 2~5 秒（不受 set_delay(0) 影响）"""
        now = time.monotonic()
        last = self._last_scroll_at
        if last is None:
            return
        elapsed = now - last
        # Follow the AntiRiskController cadence when available (default 2-5s, the
        # original SCROLL_MIN_INTERVAL; the JD profile uses a longer 3-7s).
        try:
            min_gap, max_gap = self.anti_risk.config.scroll_interval_range
        except Exception:
            min_gap, max_gap = self._scroll_interval_range
        target = random.uniform(min_gap, max_gap)
        if elapsed < target:
            wait = target - elapsed
            logger.debug("[框架] 滚动间隔防风控: 额外等待 %.2fs", wait)
            self.anti_risk.interruptible_sleep(wait, self._ensure_alive)

    def _mark_scrolled(self) -> None:
        """记录本次滚动结束时间（供下次 _scroll_guard 计算间隔）"""
        self._last_scroll_at = time.monotonic()

    def _maybe_cooldown(self) -> None:
        """滚动计数达到阈值时执行长冷却（由滚动方法自动调用）"""
        if self._cooldown_every <= 0 or self._scroll_count <= 0:
            return
        if self._scroll_count % self._cooldown_every != 0:
            return
        low, high = self._cooldown_seconds
        seconds = random.uniform(low, high) if high > low else low
        self._log(
            f"[冷却] 已连续滚动 {self._scroll_count} 次，开始长休眠 {seconds:.0f} 秒"
            "（防风控限流，可点停止中断）"
        )
        self.anti_risk.interruptible_sleep(seconds, self._ensure_alive)
        self._log("[冷却] 长休眠结束，继续采集")

    def cooldown(self, seconds: float | None = None, reason: str | None = None) -> None:
        """主动长休眠（脚本可在任意位置调用）

        Args:
            seconds: 休眠秒数；不传则使用 set_scroll_cooldown 配置的区间
            reason: 日志中的原因说明
        """
        if seconds is None:
            low, high = self._cooldown_seconds
            duration = random.uniform(low, high) if high > low else low
        else:
            duration = float(seconds)
        prefix = f"[冷却] {reason}，" if reason else "[冷却] "
        self._log(f"{prefix}休眠 {duration:.0f} 秒")
        self.anti_risk.interruptible_sleep(duration, self._ensure_alive)
        self._log("[冷却] 休眠结束")

    def raise_cooldown(self) -> None:
        """被限流后调用：冷却时长指数级翻倍，并立即执行一次长休眠"""
        self._cooldown_backoff = min(
            self._cooldown_backoff + 1,
            COOLDOWN_BACKOFF_MAX_STEPS,
        )
        low, high = self._cooldown_seconds
        base = random.uniform(low, high) if high > low else low
        duration = min(base * (2 ** (self._cooldown_backoff - 1)), COOLDOWN_BACKOFF_MAX_SECONDS)
        self._log(
            f"[冷却] 连续被限流，冷却时长升级为 {duration:.0f} 秒"
            f"（第 {self._cooldown_backoff} 次退避，×{2 ** (self._cooldown_backoff - 1)}）"
        )
        self.anti_risk.interruptible_sleep(duration, self._ensure_alive)
        self._log("[冷却] 长休眠结束，继续采集")

    def reset_cooldown_backoff(self) -> None:
        """冷却后恢复正常采集时调用：复位退避等级"""
        previous = self._cooldown_backoff
        self._cooldown_backoff = 0
        self._log(f"[冷却] 退避等级已复位（原第 {previous} 次）")

    def detect_block(self) -> bool:
        """检测当前页面是否被风控拦截（滑块/验证码/访问拒绝）

        只做 DOM 检查，不发起任何网络请求。命中时脚本应停止采集并冷却。
        """
        script = _JS_DETECT_BLOCK
        try:
            result = self._call_webdriver(
                lambda: self._driver.execute_script(script)
            )
        except Exception as exc:  # noqa: BLE001 - detection must not break a run
            logger.debug("[框架] 风控检测失败: %s", exc)
            return False
        if result:
            self._log(f"[风控] 检测到拦截特征: {result}")
            return True
        return False

    # ------------------------------------------------------------------
    # Built-in Excel output (original API)
    # ------------------------------------------------------------------
    def excel_init(self, headers: list[str]) -> None:
        """初始化 Excel 表头"""
        self._sheets = {
            self._current_sheet: {"headers": list(headers), "data": []}
        }
        self._headers = list(headers)
        self._current_row = {}
        self.extracted_data = self._sheets[self._current_sheet]["data"]
        self._row_index = 0
        self._log(f"[Excel] 表头初始化: {headers}")

    def excel_switch_sheet(self, sheet_name: str, headers: list[str] | None = None) -> None:
        """切换 Excel 工作表（不存在则创建）"""
        sheet = self._sheets.setdefault(sheet_name, {"headers": [], "data": []})
        if headers is not None:
            sheet["headers"] = list(headers)
        self._current_sheet = sheet_name
        self._headers = list(sheet["headers"])
        self.extracted_data = sheet["data"]
        self._current_row = {}
        self._row_index = len(sheet["data"])
        self._log(
            f"[Excel] 切换到 Sheet '{sheet_name}', 表头={self._headers}, 已有 {len(sheet['data'])} 行"
        )

    def push_value(self, value: Any, column: str | None = None) -> None:
        """把变量值写入 Excel 当前行

        Args:
            value: 要写入的变量（自动转字符串并去除首尾空白）
            column: 可选，指定列名。不传时按 COLUMNS 顺序自动映射。
        """
        text = "" if value is None else str(value).strip()
        if column is None:
            headers = self._headers
            index = len(self._current_row)
            column = headers[index] if index < len(headers) else f"col_{index + 1}"
        self._current_row[column] = text

    def _write_value(self, value: Any, column: str | None = None) -> None:
        """内部方法 - 把值写入当前行"""
        self.push_value(value, column=column)

    def excel_newline(self) -> None:
        """Excel 换行 - 当前行写入数据并开始新行"""
        self.extracted_data.append(dict(self._current_row))
        self._row_index += 1
        self._log(f"[Excel] 写入第 {self._row_index} 行: {self._current_row}")
        self._current_row = {}

    def get_data(self) -> list[dict[str, Any]]:
        """获取已提取的数据（供脚本读取）"""
        return list(self.extracted_data)

    def save_excel(self, path: str | Path | None = None) -> Path:
        """保存 Excel 文件（支持多 Sheet）"""
        from openpyxl import Workbook
        from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
        from openpyxl.utils import get_column_letter

        target = Path(path) if path is not None else self._default_export_path()
        target.parent.mkdir(parents=True, exist_ok=True)
        workbook = Workbook()
        workbook.remove(workbook.active)
        header_font = Font(bold=True, color="FFFFFF")
        header_fill = PatternFill(
            start_color="4472C4", end_color="4472C4", fill_type="solid"
        )
        thin = Side(style="thin")
        border = Border(left=thin, right=thin, top=thin, bottom=thin)
        alignment = Alignment(vertical="center", wrap_text=True)
        for sheet_name, sheet in self._sheets.items():
            worksheet = workbook.create_sheet(title=sheet_name[:31] or "Sheet1")
            headers = sheet["headers"]
            for column_index, header in enumerate(headers, start=1):
                cell = worksheet.cell(row=1, column=column_index, value=str(header))
                cell.font = header_font
                cell.fill = header_fill
                cell.border = border
                cell.alignment = alignment
            for row_index, row in enumerate(sheet["data"], start=2):
                for column_index, header in enumerate(headers, start=1):
                    value = row.get(header, "")
                    cell = worksheet.cell(row=row_index, column=column_index, value=str(value))
                    cell.border = border
                    cell.alignment = alignment
            if headers:
                widths = [
                    max(
                        len(str(header)),
                        max((len(str(row.get(header, ""))) for row in sheet["data"]), default=0),
                    )
                    for header in headers
                ]
                for column_index, width in enumerate(widths, start=1):
                    worksheet.column_dimensions[get_column_letter(column_index)].width = min(
                        max(12, width + 4), 60
                    )
                worksheet.freeze_panes = "A2"
        workbook.save(target)
        self._log(f"[Excel] 已保存: {target}")
        return target

    def _default_export_path(self) -> Path:
        """Default export location inside the portable runtime directory."""
        try:
            from backend.app.core.paths import resolve_app_paths

            base = resolve_app_paths().exports_dir
        except Exception:  # noqa: BLE001 - fall back to a relative path
            base = Path("exports")
        stamp = format_cst_iso().replace(":", "").replace("-", "")[:15]
        return base / f"media_spider_{stamp}.xlsx"

    # ------------------------------------------------------------------
    # Scrolling with explicit bottom/top targets
    # ------------------------------------------------------------------
    def inspect(self, xpath: str | None = None, limit: int = 5) -> str:
        """获取页面结构信息（调试用）"""
        if xpath:
            count = len(self.extract_list(xpath))
            samples = self.extract_list(xpath)[:limit]
            return f"XPath {xpath} 匹配 {count} 个元素，前 {len(samples)} 个: {samples}"
        try:
            info = self._call_webdriver(
                lambda: self._driver.execute_script(_JS_PAGE_OVERVIEW)
            )
        except Exception as exc:  # noqa: BLE001 - debug helper
            return f"页面结构读取失败: {exc}"
        return str(info)

    def set_default_headers(self, headers: dict[str, str]) -> None:
        """设置默认请求头（通过 CDP Network.setExtraHTTPHeaders）"""
        try:
            self._call_webdriver(
                lambda: self._driver.execute_cdp_cmd(
                    "Network.setExtraHTTPHeaders", {"headers": dict(headers)}
                )
            )
            self._log(f"[框架] 默认请求头已设置: {list(headers)}")
        except Exception as exc:  # noqa: BLE001 - optional capability
            logger.warning("[框架] 设置默认请求头失败: %s", exc)

    def get_current_handle(self) -> str:
        """返回当前标签页句柄"""
        return self._call_webdriver(lambda: self._driver.current_window_handle)

    def stop(self) -> None:
        """停止采集并释放浏览器（与 close 等价的显式停止入口）"""
        self.close()

    def close(self) -> None:
        """Close the entire browser session cleanly."""
        self._closed = True
        if self._browser_manager is not None:
            self._browser_manager.close()
        else:
            try:
                self._driver.quit()
            except Exception:
                pass
