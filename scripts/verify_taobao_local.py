"""Real headed Chrome local-HTML acceptance test for TaobaoCommentsPlugin (ZERO real Taobao visits).

Builds two local HTML pages faithfully reproducing the exact DOM structure from:
  - reference/taobao_card.txt        (ShowButton-- 查看全部评价)
  - reference/taobao_comment.txt     (comments-- overflow-y: scroll + Comment-- items + headerBtnsWrap--)
  - reference/taobao_comment_down.txt (foldInfoContent-- bottom banner)

Verifies:
  1. Opening product page #1 -> clicking 「查看全部评价」 -> scrolling container -> lazy loading
     -> extracting all 6 fields (username, time, sku, content, comment_count, like_count)
     -> stopping upon reaching bottom fold banner.
  2. Switching to product page #2 -> lazy loading without fold banner -> stopping after 8 empty scrolls.
  3. Built-in small & large anti-risk cooldown pacing + Excel export + SQLite execution record.
"""

from __future__ import annotations

import os
import shutil
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

# Local acceptance never touches the everyday (user owned) Chrome profile.
os.environ["MEDIA_SPIDER_BROWSER_PROFILE"] = "isolated"

from openpyxl import load_workbook

from backend.app.browser.manager import BrowserManager
from backend.app.core.config import Settings
from backend.app.core.logging import setup_logging
from backend.app.core.paths import resolve_app_paths
from backend.app.db.database import DatabaseManager
from backend.app.plugins.taobao_comments import TaobaoCommentsPlugin
from backend.app.spider.anti_risk import AntiRiskConfig
from backend.app.tasks.runner import TaskRunner


def _build_taobao_local_html(title: str, item_prefix: str, include_fold_banner: bool) -> str:
    fold_flag = "true" if include_fold_banner else "false"
    return f"""<!doctype html>
<html lang="zh-CN">
<head>
  <meta charset="UTF-8" />
  <title>{title}</title>
  <style>
    body {{ font-family: "Microsoft YaHei", sans-serif; margin: 20px; background: #f5f5f5; }}
    .card {{ background: #fff; padding: 16px; border-radius: 10px; margin-bottom: 16px; }}
    .ShowButton--fMu7HZNs {{
      display: inline-block; padding: 8px 16px; background: #ff5000; color: #fff;
      border-radius: 20px; cursor: pointer; font-weight: 600;
    }}
    .drawer-backdrop {{
      display: none; position: fixed; inset: 0; background: rgba(0,0,0,0.35);
      align-items: center; justify-content: center;
    }}
    .drawer-box {{
      width: 680px; background: #fff; border-radius: 12px; padding: 16px;
    }}
    .Comment--H5QmJwe9 {{
      padding: 12px 0; border-bottom: 1px solid #eee;
    }}
    .header--nYbpA78v {{ display: flex; justify-content: space-between; align-items: center; }}
    .headerBtnsWrap--GIvtH5XE {{ display: flex; gap: 12px; }}
    .headerBtnItem--u5ZDvR8X {{ display: flex; gap: 4px; font-size: 12px; color: #666; }}
    .meta--PLijz6qf {{ font-size: 12px; color: #888; margin-top: 2px; }}
    .content--uonoOhaz {{ margin-top: 8px; font-size: 14px; color: #222; }}
    .foldInfoContent--OSTog_eK {{ text-align: center; color: #999; padding: 16px 0; }}
  </style>
</head>
<body>
  <div class="card">
    <h1>{title}</h1>
    <!-- Preview container (overflow-y: hidden, matches reference/taobao_card.txt) -->
    <div class="comments--ChxC7GEN beautify-scroll-bar" style="height: auto; overflow-y: hidden; padding-bottom: 0px; padding-right: 0px;">
      <div class="Comment--H5QmJwe9 changeCommentStyle--_wUSn050">
        <div class="header--nYbpA78v">
          <div class="userInfo--jT2W9yMc">
            <div class="userName--KpyzGX2s"><span>预览用户</span></div>
            <div class="meta--PLijz6qf">2026-11-04</div>
          </div>
        </div>
        <div class="contentWrapper--cSa5gEtn">
          <div class="content--uonoOhaz f-els-2">这是商品页预览评论</div>
        </div>
      </div>
    </div>
    <div class="footer--gVLORU06">
      <div class="ShowButton--fMu7HZNs" id="view-all-btn">查看全部评价</div>
    </div>
  </div>

  <!-- All-comments drawer matching reference/taobao_comment.txt & taobao_comment_down.txt -->
  <div class="drawer-backdrop" id="drawer">
    <div class="drawer-box">
      <h3>全部评价</h3>
      <div id="drawer-comments" class="comments--ChxC7GEN beautify-scroll-bar" style="height: 260px; overflow-y: scroll; padding-bottom: 16px; padding-right: 8px;"></div>
    </div>
  </div>

  <script>
    const INCLUDE_FOLD = {fold_flag};
    const PREFIX = {item_prefix!r};
    const listEl = document.getElementById('drawer-comments');
    let loadedBatches = 0;
    const MAX_BATCHES = 2;

    function addBatch() {{
      loadedBatches += 1;
      for (let i = 1; i <= 4; i += 1) {{
        const n = (loadedBatches - 1) * 4 + i;
        const div = document.createElement('div');
        div.className = 'Comment--H5QmJwe9 ';
        div.innerHTML =
          '<div class="header--nYbpA78v">' +
            '<div class="userInfo--jT2W9yMc">' +
              '<div class="userName--KpyzGX2s"><span>' + PREFIX + '用户' + n + '</span></div>' +
              '<div class="meta--PLijz6qf">2026年11月' + (10 + n) + '日' +
                '<span style="margin:0 7px;width:1px;height:8px;display:inline-block;"></span>' +
                '已购：【极夜黑】规格' + n +
              '</div>' +
            '</div>' +
            '<div class="headerBtnsWrap--GIvtH5XE">' +
              '<div class="headerBtnItem--u5ZDvR8X "><i class="taobaowebicon icon-taobaopinglun-16px headerBtnIcon--TIApZeSn "></i><div>' + (n % 3) + '</div></div>' +
              '<div class="headerBtnItem--u5ZDvR8X "><i class="taobaowebicon icon-taobaoxianxing headerBtnIcon--TIApZeSn "></i><div>' + (n * 2) + '</div></div>' +
            '</div>' +
          '</div>' +
          '<div class="contentWrapper--cSa5gEtn">' +
            '<div class="content--uonoOhaz ">' + PREFIX + '第 ' + n + ' 条本地仿真评价内容，手感与画质都很棒</div>' +
          '</div>';
        listEl.appendChild(div);
      }}
      if (loadedBatches >= MAX_BATCHES && INCLUDE_FOLD) {{
        const fold = document.createElement('div');
        fold.className = 'foldInfoWrap--CxTZSZR4';
        fold.innerHTML = '<div class="foldInfoContent--OSTog_eK">已折叠19条对你帮助不大的评价</div>';
        listEl.appendChild(fold);
      }}
    }}

    document.getElementById('view-all-btn').addEventListener('click', () => {{
      document.getElementById('drawer').style.display = 'flex';
      if (loadedBatches === 0) addBatch();
    }});

    listEl.addEventListener('scroll', () => {{
      if (loadedBatches < MAX_BATCHES && listEl.scrollTop + listEl.clientHeight >= listEl.scrollHeight - 30) {{
        addBatch();
      }}
    }});
  </script>
</body>
</html>
"""


def main() -> None:
    project_paths = resolve_app_paths()
    setup_logging(project_paths, Settings())
    chrome_exe = project_paths.find_chrome_binary()
    driver_exe = project_paths.find_chromedriver_binary()
    assert chrome_exe and driver_exe, "缺少内置 chrome/chromedriver"

    tmp_root = Path(tempfile.mkdtemp(prefix="verify_taobao_plugin_"))
    try:
        html_dir = tmp_root / "html"
        html_dir.mkdir(parents=True)
        p1 = html_dir / "product1.html"
        p2 = html_dir / "product2.html"
        p1.write_text(_build_taobao_local_html("本地仿真商品A", "商品A-", True), encoding="utf-8")
        p2.write_text(_build_taobao_local_html("本地仿真商品B", "商品B-", False), encoding="utf-8")

        iso_paths = resolve_app_paths(runtime_dir=tmp_root / "runtime")
        iso_paths.ensure_runtime_dirs()
        db = DatabaseManager(iso_paths.db_path)
        db.init_db("0.1.0")

        manager = BrowserManager(paths=iso_paths)
        manager.resolve_binaries = lambda: (chrome_exe, driver_exe)  # type: ignore[method-assign]

        # Fast test pacing (keeps real pure-JS segmented scroll + batch cooldown active!)
        fast_risk = AntiRiskConfig(
            action_delay_range=(0.05, 0.1),
            scroll_interval_range=(0.25, 0.35),
            scroll_post_pause_range=(0.15, 0.25),
            scroll_batch_size=4,
            scroll_cooldown_range=(0.6, 0.8),
        )

        runner = TaskRunner(
            db=db,
            paths=iso_paths,
            browser_manager=manager,
            anti_risk=fast_risk,
            url_cooldown_range=(0.3, 0.5),
        )

        plugin = TaobaoCommentsPlugin(
            max_no_new_scrolls=8,
            delay_range=(0.0, 0.0),
            cooldown_every=4,
            cooldown_range=(0.6, 0.8),
            empty_wait=0.05,
            wait_scale=0.05,
        )
        started = runner.start_task(plugin, [p1.as_uri(), p2.as_uri()])
        print("Started task:", started)

        seq = 0
        all_logs: list[dict] = []
        while True:
            snap = runner.get_snapshot(after_seq=seq)
            for log in snap["logs"]:
                print(f"  [{log['time']}] {log['level']:<7} | {log['message']}")
                all_logs.append(log)
            seq = snap["last_seq"]
            if snap["status"] != "running":
                break
            time.sleep(0.3)

        assert snap["status"] == "success", f"任务未成功: {snap}"
        assert snap["collected_rows"] == 16, f"预期 16 条评论（2个商品各8条），实际 {snap['collected_rows']}"
        assert snap["export_file"], "未生成 Excel 导出文件"

        xlsx_path = iso_paths.runtime_dir / snap["export_file"]
        assert xlsx_path.is_file()
        wb = load_workbook(xlsx_path)
        ws = wb.active
        assert ws is not None
        assert ws.max_row == 17  # 1 header + 16 data rows
        first_row = [ws.cell(2, c).value for c in range(1, 9)]
        print("Excel 首行数据:", first_row)
        assert first_row[0] == "本地仿真商品A"
        assert first_row[2] == "商品A-用户1"
        assert first_row[3] == "2026年11月11日"
        assert first_row[4] == "【极夜黑】规格1"
        assert first_row[6] == 1
        assert first_row[7] == 2
        wb.close()

        log_text = "\n".join(log["message"] for log in all_logs)
        assert "先冷却确认是否被限流" in log_text, log_text[-1500:]
        assert "确认评论已到底部" in log_text
        assert "底部折叠提示" in log_text
        assert "长休眠" in log_text

        print("\n=== TaobaoCommentsPlugin 本地 HTML 端到端验收全部通过！ ===")
    finally:
        db.dispose()
        shutil.rmtree(tmp_root, ignore_errors=True)


if __name__ == "__main__":
    main()
