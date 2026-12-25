"""Local acceptance for the restored legacy framework surface (ZERO real websites).

Exercises the original MediaSpider framework APIs on a local file:// fixture with the real
bundled Chrome: scroll('bottom'), scroll_container(css, 'bottom'), extract_item(),
detect_block(), Excel output, delay and batch cooldown.

Everything runs against file:// fixtures and the local bundled Chrome/chromedriver.
No real website is ever contacted.
"""

from __future__ import annotations

import shutil
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from backend.app.browser.manager import BrowserConfig, BrowserManager
from backend.app.core.config import Settings
from backend.app.core.logging import setup_logging
from backend.app.core.paths import resolve_app_paths
from backend.app.spider.anti_risk import AntiRiskConfig
from backend.app.spider.context import spider_runtime
from backend.app.spider.framework import SpiderFramework

NORMAL_HTML = """<!doctype html>
<html><head><meta charset="UTF-8"><title>本地正常页</title></head>
<body style="margin:0">
  <div style="height:3000px">顶部内容</div>
  <div id="bottom">底部标记</div>
</body></html>"""

CONTAINER_HTML = """<!doctype html>
<html><head><meta charset="UTF-8"><title>本地容器页</title></head>
<body style="margin:0">
  <div class="comments--demo" style="height:200px;overflow-y:scroll;border:1px solid #999">
    <div style="height:1500px">评论列表</div>
  </div>
</body></html>"""

BLOCKED_HTML = """<!doctype html>
<html><head><meta charset="UTF-8"><title>访问被拒绝</title></head>
<body><div>RGV587 访问被拒绝</div></body></html>"""

CONTAINER_SELECTOR = '[class*="comments--"]'


def fast_risk() -> AntiRiskConfig:
    """Anti-risk timings shrunk to keep the local acceptance fast (same shape as production)."""
    return AntiRiskConfig(
        action_delay_range=(0.01, 0.02),
        scroll_interval_range=(0.02, 0.05),
        scroll_post_pause_range=(0.01, 0.02),
        scroll_batch_size=1000,
        scroll_cooldown_range=(0.02, 0.05),
        liveness_poll_interval=0.01,
        legacy_scroll_step_delay_range=(0.01, 0.03),
        legacy_scroll_back_delay_range=(0.01, 0.02),
        legacy_scroll_settle_range=(0.01, 0.02),
    )


def main() -> None:
    paths = resolve_app_paths()
    setup_logging(paths, Settings())
    chrome_exe = paths.find_chrome_binary()
    driver_exe = paths.find_chromedriver_binary()
    assert chrome_exe and driver_exe, "缺少内置 chrome/chromedriver"

    tmp_root = Path(tempfile.mkdtemp(prefix="verify_legacy_framework_"))
    manager = None
    try:
        normal = tmp_root / "normal.html"
        normal.write_text(NORMAL_HTML, encoding="utf-8")
        container = tmp_root / "container.html"
        container.write_text(CONTAINER_HTML, encoding="utf-8")
        blocked = tmp_root / "blocked.html"
        blocked.write_text(BLOCKED_HTML, encoding="utf-8")

        iso_paths = resolve_app_paths(runtime_dir=tmp_root / "runtime")
        iso_paths.ensure_runtime_dirs()
        manager = BrowserManager(paths=iso_paths)
        manager.resolve_binaries = lambda: (chrome_exe, driver_exe)  # type: ignore[method-assign]
        driver = manager.start(BrowserConfig(profile_mode="isolated"))

        with spider_runtime(driver, anti_risk=fast_risk()):
            spider = SpiderFramework()

            spider.set_delay(0.01, 0.02)
            spider.set_scroll_cooldown(2, (0.05, 0.1))
            spider.excel_switch_sheet("评论", ["用户名称", "评论内容"])
            spider.push_value("用户A", column="用户名称")
            spider.push_value("很好用", column="评论内容")
            spider.excel_newline()

            # --- 原版 scroll('bottom')：必须真正滚到页面底部 ------------------------
            spider.goto(normal.as_uri())
            assert spider.detect_block() is False, "正常页不应判定为风控拦截"
            result = spider.scroll("bottom")
            at_bottom = driver.execute_script(
                "const el = document.scrollingElement || document.documentElement;"
                "return el.scrollTop + el.clientHeight >= el.scrollHeight - 20;"
            )
            print("scroll('bottom') reached bottom:", at_bottom, result)
            assert at_bottom is True, "scroll('bottom') 未滚动到底部"
            assert result["reached_bottom"] is True, "scroll('bottom') 未报告到达底部"

            # 原版 scroll(500)：像素分段滚动
            spider.scroll(500)
            spider.scroll(500)
            print("legacy scroll count:", spider._scroll_count)
            assert spider._scroll_count >= 3

            # --- 原版 scroll_container(css, 'bottom')：CSS 选择器容器滚到底 ------------
            spider.goto(container.as_uri())
            telemetry = spider.scroll_container(CONTAINER_SELECTOR, "bottom")
            print("scroll_container telemetry:", telemetry)
            assert telemetry["scrolled"] is True, "CSS 容器未被识别为可滚动容器"
            container_at_bottom = driver.execute_script(
                "const c = document.querySelector(arguments[0]);"
                "return c.scrollTop + c.clientHeight >= c.scrollHeight - 5;",
                CONTAINER_SELECTOR,
            )
            assert container_at_bottom is True, "scroll_container('bottom') 未滚到容器底部"

            # XPath 容器同样可用（当前项目配置驱动用法）
            xpath_telemetry = spider.scroll_container(
                "//div[contains(@class,'comments--')]", "bottom"
            )
            assert xpath_telemetry["scrolled"] is True, "XPath 容器滚动失败"

            # --- 原版 extract_item：逐条提取 ----------------------------------------
            spider.goto(normal.as_uri())
            item = spider.extract_item(
                "//div[@id='bottom']",
                {"标记": ".", "文本": "./text()"},
            )
            print("extract_item:", item)
            assert item.get("文本") == "底部标记", f"extract_item 取值错误: {item}"

            # --- 原版 detect_block：DOM 命中拦截特征 --------------------------------
            spider.goto(blocked.as_uri())
            assert spider.detect_block() is True, "含拦截特征的页面应被判定为风控拦截"

            rows = spider.get_data()
            print("excel rows:", rows)
            assert len(rows) == 1 and rows[0]["用户名称"] == "用户A"

            export = tmp_root / "legacy.xlsx"
            spider.save_excel(export)
            assert export.is_file()
            print("OK: 原版框架能力本地验收通过（零外网）")
    finally:
        if manager is not None:
            try:
                manager.close()
            except Exception:
                pass
        shutil.rmtree(tmp_root, ignore_errors=True)


if __name__ == "__main__":
    main()
