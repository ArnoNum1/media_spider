"""Local end-to-end acceptance for the restored configuration-driven layer (ZERO real websites).

Runs the restored Taobao comments flow (configs/platforms/taobao/comments.json) against a local
file:// fixture that reproduces the classic Taobao comment DOM, driving the real bundled Chrome
through SpiderFramework + StepExecutor. No request ever leaves the machine.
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
from backend.app.engine.config_loader import ConfigLoader
from backend.app.engine.step_executor import StepExecutor
from backend.app.spider.anti_risk import AntiRiskConfig
from backend.app.spider.context import spider_runtime
from backend.app.spider.framework import SpiderFramework

COMMENTS = [
    ("用户A", "本地仿真评价内容A，手感不错", "黑色;标准版", "3"),
    ("用户B", "本地仿真评价内容B，发货很快", "白色;豪华版", "5"),
    ("用户C", "本地仿真评价内容C，包装完好", "黑色;豪华版", "1"),
]


def _build_fixture() -> str:
    items = []
    for index, (user, content, sku, likes) in enumerate(COMMENTS, start=1):
        items.append(
            f"""
        <div class="rate-item">
          <div class="rate-user-pic"><img src="avatar{index}.png" alt=""></div>
          <div class="rate-user-name">{user}</div>
          <div class="rate-time">2026-11-2{index} 10:00:00</div>
          <div class="rate-content">{content}</div>
          <div class="rate-like"><span>{likes}</span></div>
          <div class="rate-sku">{sku}</div>
        </div>"""
        )
    return f"""<!doctype html>
<html lang="zh-CN">
<head>
  <meta charset="UTF-8" />
  <title>本地仿真商品页</title>
  <style>
    body {{ font-family: "Microsoft YaHei", sans-serif; margin: 20px; }}
    .rate-grid {{ max-height: 420px; overflow-y: auto; border: 1px solid #ddd; padding: 8px; }}
    .rate-item {{ border-bottom: 1px solid #eee; padding: 8px; }}
  </style>
</head>
<body>
  <div class="tb-detail-hd"><h1>本地仿真商品标题</h1></div>
  <div class="tb-rmb-num">129.00</div>
  <div class="tm-ind-reviewCount"><span class="tm-count">{len(COMMENTS)}</span></div>
  <div class="J_TabBarBox"><ul><li>宝贝详情</li><li>累计评价 ({len(COMMENTS)})</li></ul></div>
  <div class="rate-grid">{''.join(items)}
  </div>
  <div class="rate-end">此用户没有填写评价</div>
</body>
</html>
"""


def main() -> None:
    project_paths = resolve_app_paths()
    setup_logging(project_paths, Settings())
    chrome_exe = project_paths.find_chrome_binary()
    driver_exe = project_paths.find_chromedriver_binary()
    assert chrome_exe and driver_exe, "缺少内置 chrome/chromedriver"

    tmp_root = Path(tempfile.mkdtemp(prefix="verify_config_local_"))
    manager = None
    try:
        page = tmp_root / "item.html"
        page.write_text(_build_fixture(), encoding="utf-8")

        iso_paths = resolve_app_paths(runtime_dir=tmp_root / "runtime")
        iso_paths.ensure_runtime_dirs()
        manager = BrowserManager(paths=iso_paths)
        manager.resolve_binaries = lambda: (chrome_exe, driver_exe)  # type: ignore[method-assign]
        driver = manager.start(BrowserConfig(profile_mode="isolated"))

        loader = ConfigLoader(project_paths.bundle_dir / "configs")
        page_config = loader.load_page_config("taobao", "comments")
        steps = page_config["steps"]
        print("Restored steps:", [step["id"] for step in steps])

        fast_risk = AntiRiskConfig(
            action_delay_range=(0.05, 0.1),
            scroll_interval_range=(0.2, 0.3),
            scroll_post_pause_range=(0.1, 0.2),
            scroll_batch_size=4,
            scroll_cooldown_range=(0.5, 0.7),
        )

        with spider_runtime(driver, anti_risk=fast_risk):
            spider = SpiderFramework()
            executor = StepExecutor(
                spider,
                config_loader=loader,
                log_callback=lambda level, message: print(f"  [{level:<7}] {message}"),
            )
            rows = executor.execute_steps(steps, variables={"url": page.as_uri()})

        print("Collected rows:")
        for row in rows:
            print("   ", row)

        assert len(rows) == len(COMMENTS), f"预期 {len(COMMENTS)} 行评论，实际 {len(rows)}"
        first = rows[0]
        assert first["商品标题"] == "本地仿真商品标题", first
        assert first["评论内容"] == COMMENTS[0][1], first
        assert first["用户昵称"] == COMMENTS[0][0], first
        assert first["点赞数"] == COMMENTS[0][3], first
        assert first["规格信息"] == COMMENTS[0][2], first
        assert first["评论时间"] == "2026-11-21 10:00:00", first
        print("OK: 配置驱动采集链路本地验收通过（零外网）")
    finally:
        if manager is not None:
            try:
                manager.close()
            except Exception:
                pass
        shutil.rmtree(tmp_root, ignore_errors=True)


if __name__ == "__main__":
    main()
