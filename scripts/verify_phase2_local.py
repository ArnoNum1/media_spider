"""Phase 2 end-to-end acceptance script using ONLY local HTML files (zero external websites).

Verifies:
1. Bundled portable chrome/chromedriver launch (headed mode only).
2. Shared persistent user data directory + pre-launch session restore cleanup preserving Cookies/localStorage.
3. Single-browser exclusivity (second start raises BrowserAlreadyRunningError).
4. CDP stealth injection: native fingerprint preserved - webdriver=false (same as a
   manually launched browser), languages / plugins / mimeTypes untouched.
5. SpiderFramework() zero-arg construction via platform driver injection.
6. Navigation & interaction: goto, click (with obscured-element JS fallback), click_text,
   input (normal + JS injection fallback), keyboard, wait, exists, exists_text.
7. Extraction: extract, extract_list, extract_table (single JS call with text + /@attr).
8. Built-in anti-risk scrolling: scroll_page (2-5s interval) + scroll_container (lazy-load in
   independent container that window scroll does NOT trigger) + batch cooldown.
9. Tab management: switch_tab & close_tab.
10. Fast manual-close detection: killing Chrome mid-wait raises BrowserClosedError in < 2s.
"""

from __future__ import annotations

import shutil
import sys
import tempfile
import threading
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import psutil

from backend.app.browser.exceptions import BrowserAlreadyRunningError, BrowserClosedError
from backend.app.browser.manager import BrowserConfig, BrowserManager
from backend.app.core.config import Settings
from backend.app.core.logging import setup_logging
from backend.app.core.paths import resolve_app_paths
from backend.app.spider.anti_risk import AntiRiskConfig
from backend.app.spider.context import spider_runtime
from backend.app.spider.framework import SpiderFramework

MAIN_HTML = r"""<!doctype html>
<html lang="zh-CN">
<head>
  <meta charset="UTF-8" />
  <title>Phase 2 本地验收页</title>
  <style>
    body { font-family: "Microsoft YaHei", sans-serif; margin: 24px; height: 2600px; background: #f8fafc; }
    .card { background: #fff; border: 1px solid #e2e8f0; border-radius: 10px; padding: 16px; margin-bottom: 20px; }
    .blocked-wrap { position: relative; display: inline-block; }
    #blocked-overlay { position: absolute; inset: 0; background: rgba(0, 0, 0, 0.15); z-index: 10; }
    #comment-container {
      height: 240px;
      overflow-y: auto;
      border: 2px solid #2563eb;
      border-radius: 8px;
      padding: 12px;
      background: #eff6ff;
    }
    .comment-item { padding: 10px; margin-bottom: 8px; background: #fff; border-radius: 6px; border: 1px solid #dbeafe; }
    .spacer { height: 700px; }
  </style>
</head>
<body>
  <h1 id="page-title">舆情采集框架本地验收页</h1>

  <div class="card">
    <h3>1. 反自动化指纹检测</h3>
    <pre id="stealth-report"></pre>
  </div>

  <div class="card">
    <h3>2. 交互与兜底测试</h3>
    <button id="normal-btn" onclick="document.getElementById('click-log').textContent='normal_clicked'">普通按钮</button>
    <button id="text-btn" onclick="document.getElementById('text-log').textContent='text_clicked'">加载更多评论</button>
    <div class="blocked-wrap">
      <button id="blocked-btn" onclick="document.getElementById('blocked-log').textContent='js_fallback_clicked'">被遮挡按钮</button>
      <div id="blocked-overlay"></div>
    </div>
    <div>
      <span id="click-log"></span> |
      <span id="text-log"></span> |
      <span id="blocked-log"></span>
    </div>

    <div style="margin-top: 12px;">
      <input id="normal-input" type="text" placeholder="普通输入框" />
      <input id="readonly-input" type="text" readonly placeholder="只读输入框（触发JS注入兜底）" />
      <div id="kbd-log"></div>
    </div>

    <div style="margin-top: 12px;">
      <a id="open-tab-link" href="tab2.html" target="_blank">打开第二个本地标签页</a>
    </div>
  </div>

  <div class="card">
    <h3>3. 独立滚动评论容器（滚 window 不触发懒加载，必须滚容器）</h3>
    <div id="container-status">已加载批次: 1</div>
    <div id="comment-container"></div>
  </div>

  <div class="spacer"></div>
  <div class="card" id="bottom-anchor">页面底部区域（验证 click 自动滚动到视口中央 + scroll_page）</div>

  <script>
    // Expose stealth check results
    const langs = Array.from(navigator.languages || []);
    const firstPluginMimeTypes =
      navigator.plugins && navigator.plugins[0] ? navigator.plugins[0].mimeTypes : null;
    const stealthInfo = {
      webdriver: navigator.webdriver === undefined ? 'undefined' : String(navigator.webdriver),
      languages: langs,
      language: navigator.language,
      languages_match_language: langs.length > 0 && langs[0] === navigator.language,
      plugins_length: navigator.plugins ? navigator.plugins.length : 0,
      plugin0_mimetypes_length: firstPluginMimeTypes ? firstPluginMimeTypes.length : -1,
      mime_types_length: navigator.mimeTypes ? navigator.mimeTypes.length : 0,
      has_chrome: Boolean(window.chrome)
    };
    document.getElementById('stealth-report').textContent = JSON.stringify(stealthInfo);

    // Keyboard listener
    document.getElementById('normal-input').addEventListener('keydown', (e) => {
      if (e.key === 'Enter') {
        document.getElementById('kbd-log').textContent = 'enter_pressed:' + e.target.value;
      }
    });

    // Independent comment scroll container with lazy loading
    const container = document.getElementById('comment-container');
    let batch = 0;
    function appendBatch() {
      batch += 1;
      for (let i = 1; i <= 5; i += 1) {
        const idx = (batch - 1) * 5 + i;
        const item = document.createElement('div');
        item.className = 'comment-item';
        item.setAttribute('data-id', 'c-' + idx);
        item.innerHTML =
          '<span class="author">用户' + idx + '</span>' +
          '<p class="content">这是第 ' + idx + ' 条本地模拟评论内容</p>' +
          '<span class="likes" data-count="' + (idx * 3) + '">' + (idx * 3) + '</span>';
        container.appendChild(item);
      }
      document.getElementById('container-status').textContent = '已加载批次: ' + batch;
    }
    appendBatch();

    container.addEventListener('scroll', () => {
      if (batch < 4 && container.scrollTop + container.clientHeight >= container.scrollHeight - 20) {
        appendBatch();
      }
    });
  </script>
</body>
</html>
"""

TAB2_HTML = r"""<!doctype html>
<html lang="zh-CN">
<head>
  <meta charset="UTF-8" />
  <title>第二个本地标签页</title>
</head>
<body>
  <h2 id="tab2-title">欢迎来到第二个本地标签页</h2>
</body>
</html>
"""


def run_acceptance() -> None:
    project_paths = resolve_app_paths()
    setup_logging(project_paths, Settings())

    chrome_exe = project_paths.find_chrome_binary()
    driver_exe = project_paths.find_chromedriver_binary()
    assert chrome_exe is not None and driver_exe is not None, (
        "请先运行 scripts/download_chrome.py 准备内置 chrome 与 chromedriver"
    )

    tmp_root = Path(tempfile.mkdtemp(prefix="media_spider_p2_verify_"))
    try:
        # Prepare local HTML fixtures (strictly NO real website visits!)
        html_dir = tmp_root / "html"
        html_dir.mkdir(parents=True)
        main_html = html_dir / "index.html"
        tab2_html = html_dir / "tab2.html"
        main_html.write_text(MAIN_HTML, encoding="utf-8")
        tab2_html.write_text(TAB2_HTML, encoding="utf-8")
        main_url = main_html.as_uri()

        # Isolate runtime_dir in tmp_root while pointing to bundled chrome/ inside project_paths
        isolated_paths = resolve_app_paths(runtime_dir=tmp_root / "runtime")
        isolated_paths.ensure_runtime_dirs()
        # Use project's bundled chrome/ directly via subclass/override for zero copy overhead
        manager = BrowserManager(
            paths=isolated_paths,
            config=BrowserConfig(page_load_timeout=30.0, profile_mode="isolated"),
        )
        manager.resolve_binaries = lambda: (chrome_exe, driver_exe)  # type: ignore[method-assign]

        print("== [1] 启动内置有头 Chrome + 独占锁验证 ==")
        driver = manager.start()
        try:
            # Verify initial page is blank
            assert driver.current_url in {"about:blank", "data:,"}, f"unexpected url: {driver.current_url}"

            # Verify single-browser constraint
            try:
                manager.start()
                raise AssertionError("预期抛出 BrowserAlreadyRunningError")
            except BrowserAlreadyRunningError:
                print("  OK: 同一时刻只允许一个浏览器（重复启动被拦截）")

            # Use real 2.0-2.3s scroll interval to verify anti-risk gap without waiting 2 minutes for batch cooldown
            # (batch_size=3 with 1.0-1.2s cooldown proves batch cooldown fires on real browser too)
            verify_risk = AntiRiskConfig(
                action_delay_range=(0.1, 0.2),
                scroll_interval_range=(2.0, 2.3),
                scroll_post_pause_range=(0.2, 0.35),
                scroll_batch_size=3,
                scroll_cooldown_range=(1.0, 1.2),
            )

            with spider_runtime(driver, browser_manager=manager, anti_risk=verify_risk):
                # Zero-arg construction!
                spider = SpiderFramework()

                print("== [2] 打开本地 HTML + 反自动化 CDP 验证 ==")
                assert spider.goto(main_url) is True
                assert spider.exists("//h1[@id='page-title']", timeout=5)
                assert spider.exists_text("舆情采集框架本地验收页", exact=True)

                stealth_json = spider.extract("//pre[@id='stealth-report']")
                print(f"  Stealth report: {stealth_json}")
                # Native Chrome reports navigator.webdriver === false (same as a
                # manually launched browser); the old script forced it to
                # "undefined", which was itself a fingerprint deviation.
                assert '"webdriver":"false"' in stealth_json
                assert '"languages_match_language":true' in stealth_json
                assert '"plugins_length":5' in stealth_json
                # Native Chrome exposes exactly 2 mime types (the forged value
                # was 6) and does not expose Plugin.mimeTypes at all.
                # NOTE: these numbers are native-Chrome facts, so a Chrome
                # upgrade may legitimately change them and fail this check.
                assert '"mime_types_length":2' in stealth_json
                assert '"plugin0_mimetypes_length":-1' in stealth_json
                assert '"has_chrome":true' in stealth_json

                # Persist marker in localStorage to verify retention after restart & session cleanup
                driver.execute_script("localStorage.setItem('persist_login_check', 'ok_token_123');")

                print("== [3] 交互验证: click / click_text / JS遮挡兜底 / input / JS注入兜底 / keyboard ==")
                spider.click("//button[@id='normal-btn']")
                assert spider.extract("//span[@id='click-log']") == "normal_clicked"

                spider.click_text("加载更多评论", exact=True)
                assert spider.extract("//span[@id='text-log']") == "text_clicked"

                # Obscured button -> JS click fallback
                spider.click("//button[@id='blocked-btn']")
                assert spider.extract("//span[@id='blocked-log']") == "js_fallback_clicked"

                # Normal input + ENTER keyboard
                spider.input("//input[@id='normal-input']", "测试关键词")
                spider.keyboard("ENTER", xpath="//input[@id='normal-input']")
                assert spider.extract("//div[@id='kbd-log']") == "enter_pressed:测试关键词"

                # Readonly input -> JS value injection fallback
                spider.input("//input[@id='readonly-input']", "JS注入成功")
                injected_val = driver.execute_script("return document.getElementById('readonly-input').value;")
                assert injected_val == "JS注入成功"
                print("  OK: 所有交互与 JS 兜底验证通过")

                print("== [4] 提取验证: extract / extract_list / extract_table (一次JS拿所有行) ==")
                authors = spider.extract_list("//div[@class='comment-item']//span[@class='author']")
                assert len(authors) == 5 and authors[0] == "用户1"

                table = spider.extract_table(
                    "//div[@class='comment-item']",
                    {
                        "id": "./@data-id",
                        "author": ".//span[@class='author']",
                        "content": ".//p[@class='content']",
                        "likes": ".//span[@class='likes']/@data-count",
                    },
                )
                assert len(table) == 5
                assert table[0] == {
                    "id": "c-1",
                    "author": "用户1",
                    "content": "这是第 1 条本地模拟评论内容",
                    "likes": "3",
                }
                print(f"  OK: extract_table 一次 JS 提取 {len(table)} 行，首行={table[0]}")

                print("== [5] 防风控滚动验证: scroll_page + scroll_container + 2-5秒间隔 + 分批冷却 ==")
                # Scroll window first -> container should NOT lazy load yet
                res1 = spider.scroll_page(distance=450)
                assert res1["moved"] > 0 and res1["segments_executed"] >= 5
                assert spider.extract("//div[@id='container-status']") == "已加载批次: 1"

                # Scroll internal container (scroll #2 -> enforces >= 2.0s interval)
                t_before_s2 = time.monotonic()
                res2 = spider.scroll_container("//div[@id='comment-container']", distance=500)
                gap_s2 = time.monotonic() - t_before_s2
                assert gap_s2 >= 2.0, f"两次滚动间隔应 >= 2s，实际 {gap_s2:.2f}s"
                assert res2["moved"] > 0

                # Scroll internal container again (scroll #3)
                res3 = spider.scroll_container("//div[@id='comment-container']", distance=600)
                assert res3["scroll_count"] == 3

                # Scroll #4 (after batch_size=3 -> triggers batch long cooldown!)
                res4 = spider.scroll_container("//div[@id='comment-container']", distance=600)
                assert res4["cooldown_count"] == 1
                assert res4["waited_cooldown_seconds"] >= 1.0

                loaded_after = spider.extract_list("//div[@class='comment-item']//span[@class='author']")
                assert len(loaded_after) > 5, f"内部容器滚动应触发懒加载，实际仅 {len(loaded_after)} 条"
                print(
                    f"  OK: 页面滚动与容器滚动均生效，懒加载后共 {len(loaded_after)} 条，"
                    f"间隔={gap_s2:.2f}s，冷却触发={res4['cooldown_count']} 次"
                )

                print("== [6] 标签页管理: switch_tab / close_tab ==")
                spider.click("//a[@id='open-tab-link']")
                spider.wait(0.5)
                spider.switch_tab(-1)
                assert spider.extract("//h2[@id='tab2-title']") == "欢迎来到第二个本地标签页"
                spider.close_tab()
                assert spider.extract("//h1[@id='page-title']") == "舆情采集框架本地验收页"
                print("  OK: 标签页切换与关闭恢复主标签页通过")

                spider.close()
        finally:
            manager.close()

        print("== [7] 会话恢复清理 + 持久化登录态保留验证 ==")
        profile_default = isolated_paths.chrome_user_data_dir / "Default"
        (profile_default / "Last Session").write_bytes(b"fake-last-session")
        (profile_default / "Sessions").mkdir(parents=True, exist_ok=True)
        (profile_default / "Sessions" / "Session_999").write_bytes(b"fake-session-file")

        driver2 = manager.start()
        try:
            assert not (profile_default / "Last Session").exists()
            assert not (profile_default / "Sessions" / "Session_999").exists()
            assert driver2.current_url in {"about:blank", "data:,"}
            driver2.get(main_url)
            persisted = driver2.execute_script("return localStorage.getItem('persist_login_check');")
            assert persisted == "ok_token_123", f"持久化数据丢失: {persisted!r}"
            print("  OK: 重启前清理了会话恢复文件、空白页启动，且持久化登录态完好保留")

            print("== [8] 浏览器被手动关闭时快速中断验证 (< 2s) ==")
            chrome_pid = manager._chrome_pid
            assert chrome_pid is not None

            def _kill_browser_soon() -> None:
                time.sleep(0.4)
                try:
                    psutil.Process(chrome_pid).terminate()
                except Exception:
                    pass

            with spider_runtime(driver2, browser_manager=manager):
                spider2 = SpiderFramework()
                threading.Thread(target=_kill_browser_soon, daemon=True).start()
                t0 = time.monotonic()
                try:
                    spider2.wait(30.0)
                    raise AssertionError("预期在浏览器关闭后抛出 BrowserClosedError")
                except BrowserClosedError:
                    elapsed = time.monotonic() - t0
                    assert elapsed < 2.0, f"中断耗时过长: {elapsed:.2f}s"
                    print(f"  OK: 浏览器被外部关闭后 {elapsed:.2f}s 内快速检测并抛出 BrowserClosedError")
        finally:
            manager.close()

        print("\n=== Phase 2 本地 HTML 全项验收通过！ ===")
    finally:
        shutil.rmtree(tmp_root, ignore_errors=True)


if __name__ == "__main__":
    run_acceptance()
