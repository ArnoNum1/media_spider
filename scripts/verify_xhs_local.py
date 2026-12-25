"""Real headed Chrome local-HTML acceptance test for XhsCommentsPlugin (ZERO real Xiaohongshu visits).

Builds two local HTML pages reproducing the DOM structure used by the original
scripts/xhs_comments.py:
  - main comment : div.parent-comment > div.comment-item#comment-main-N
                   (.author a.name, .date span[1], span.location,
                    .content span.note-text)
  - replies      : div.reply-container > div.list-container > div.comment-item.comment-item-sub
  - expand link  : div.show-more inside div.reply-container:
                   first click 「展开 2 条回复」 adds one reply and changes text to
                   「展开更多回复」; a second click adds the last reply and removes the button
  - bottom mark  : div.end-container ("- THE END -")

Verifies:
  1. Phase A: page scroll('bottom') lazy-loads main comments; the last main comment is
     appended together with 「- THE END -」 and must be captured by the final extraction pass.
  2. Phase B: replies are collected per main comment (resolved by stable comment id);
     div.show-more is clicked repeatedly across 「展开 N 条回复」 and 「展开更多回复」.
  3. 类型 column 主评论 / 回复评论, 回复行的「所属主评论」= the main comment content.
  4. Built-in pacing (set_delay/set_scroll_cooldown -> batch long cooldown log) + Excel + record.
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
from backend.app.plugins.xhs_comments import XhsCommentsPlugin
from backend.app.spider.anti_risk import AntiRiskConfig
from backend.app.tasks.runner import TaskRunner

_XHS_TEMPLATE = """<!doctype html>
<html lang="zh-CN">
<head>
  <meta charset="UTF-8" />
  <title>__TITLE__</title>
  <style>
    body { font-family: "Microsoft YaHei", sans-serif; margin: 0; background: #fff; }
    #filler { height: 900px; }
    #note-comments { padding: 12px 20px; }
    .parent-comment { border-bottom: 1px solid #f0f0f0; padding: 10px 0; }
    .comment-item .author .name { font-weight: 600; color: #333; }
    .comment-item .date, .comment-item .location { color: #999; font-size: 12px; margin-right: 8px; }
    .comment-item .content { margin: 6px 0; font-size: 14px; color: #222; }
    .reply-container { margin-left: 24px; }
    .comment-item-sub { padding: 4px 0; font-size: 13px; color: #444; }
    .show-more { color: #13386c; cursor: pointer; font-size: 13px; padding: 4px 0; }
    .end-container { text-align: center; color: #999; padding: 24px 0; }
  </style>
</head>
<body>
  <div id="filler"></div>
  <div id="note-comments"></div>
  <script>
    (function () {
      const PREFIX = "__PREFIX__";
      const INITIAL = __INITIAL__;
      const MAX = __MAX__;
      const container = document.getElementById('note-comments');
      let loaded = 0;
      let pending = false;
      let endShown = false;

      function subHtml(n, k) {
        return (
          '<div id="comment-reply-' + n + '-' + k + '" class="comment-item comment-item-sub">' +
            '<div class="comment-inner-container">' +
              '<div class="author"><a class="name">' + PREFIX + '回复用户' + n + '-' + k + '</a></div>' +
              '<div class="date"><span>2026-12-02</span></div>' +
              '<div class="content"><span class="note-text">' + PREFIX + '回复内容' + n + '-' + k + '</span></div>' +
            '</div>' +
          '</div>'
        );
      }

      function showEndMarker() {
        if (endShown) return;
        endShown = true;
        const end = document.createElement('div');
        end.className = 'end-container';
        end.textContent = '- THE END -';
        container.appendChild(end);
      }

      function appendParent() {
        loaded += 1;
        const n = loaded;
        const wrap = document.createElement('div');
        wrap.innerHTML =
          '<div class="parent-comment">' +
            '<div id="comment-main-' + n + '" class="comment-item">' +
              '<div class="comment-inner-container">' +
                '<div class="author"><a class="name">' + PREFIX + '主评论用户' + n + '</a></div>' +
                '<div class="date"><span>2026-12-0' + ((n % 9) + 1) + '</span></div>' +
                '<span class="location">' + (n % 2 === 1 ? '广东' : '浙江') + '</span>' +
                '<div class="content"><span class="note-text">' + PREFIX + '主评论内容' + n + '</span></div>' +
              '</div>' +
            '</div>' +
            '<div class="reply-container">' +
              '<div class="list-container">' + subHtml(n, 1) + '</div>' +
              (n % 2 === 1 ? '<div class="show-more">展开 2 条回复</div>' : '') +
            '</div>' +
          '</div>';
        const parent = wrap.firstElementChild;
        const list = parent.querySelector('.reply-container .list-container');
        const showMore = parent.querySelector('.show-more');
        if (showMore) {
          let stage = 0;
          showMore.addEventListener('click', function () {
            stage += 1;
            if (stage === 1) {
              // Real XHS only reveals a small batch per click and keeps the button,
              // changing its text to 「展开更多回复」.
              list.insertAdjacentHTML('beforeend', subHtml(n, 2));
              showMore.textContent = '展开更多回复';
            } else {
              list.insertAdjacentHTML('beforeend', subHtml(n, 3));
              showMore.remove();
            }
          });
        }
        container.appendChild(parent);
      }

      for (let i = 0; i < INITIAL; i += 1) appendParent();

      window.addEventListener('scroll', function () {
        if (pending) return;
        const doc = document.scrollingElement || document.documentElement;
        if (window.innerHeight + window.scrollY < doc.scrollHeight - 60) return;
        pending = true;
        setTimeout(function () {
          if (loaded < MAX) {
            appendParent();
            // The final main comment is lazy-loaded together with THE END marker.
            if (loaded >= MAX) showEndMarker();
          } else {
            showEndMarker();
          }
          pending = false;
        }, 120);
      });
    })();
  </script>
</body>
</html>
"""


def _build_xhs_local_html(title: str, prefix: str, *, initial_mains: int, max_mains: int) -> str:
    return (
        _XHS_TEMPLATE.replace("__TITLE__", title)
        .replace("__PREFIX__", prefix)
        .replace("__INITIAL__", str(initial_mains))
        .replace("__MAX__", str(max_mains))
    )


def main() -> None:
    project_paths = resolve_app_paths()
    setup_logging(project_paths, Settings())
    chrome_exe = project_paths.find_chrome_binary()
    driver_exe = project_paths.find_chromedriver_binary()
    assert chrome_exe and driver_exe, "缺少内置 chrome/chromedriver"

    tmp_root = Path(tempfile.mkdtemp(prefix="verify_xhs_plugin_"))
    try:
        html_dir = tmp_root / "html"
        html_dir.mkdir(parents=True)
        p1 = html_dir / "note1.html"
        p2 = html_dir / "note2.html"
        p1.write_text(
            _build_xhs_local_html("笔记A", "笔记A-", initial_mains=2, max_mains=4),
            encoding="utf-8",
        )
        p2.write_text(
            _build_xhs_local_html("笔记B", "笔记B-", initial_mains=1, max_mains=1),
            encoding="utf-8",
        )

        iso_paths = resolve_app_paths(runtime_dir=tmp_root / "runtime")
        iso_paths.ensure_runtime_dirs()
        db = DatabaseManager(iso_paths.db_path)
        db.init_db("0.1.0")

        manager = BrowserManager(paths=iso_paths)
        manager.resolve_binaries = lambda: (chrome_exe, driver_exe)  # type: ignore[method-assign]

        # Fast test pacing; the real segmented scroll('bottom') path stays active.
        fast_risk = AntiRiskConfig(
            action_delay_range=(0.02, 0.05),
            scroll_interval_range=(0.02, 0.05),
            scroll_post_pause_range=(0.02, 0.05),
            scroll_batch_size=1000,
            scroll_cooldown_range=(0.0, 0.0),
            legacy_scroll_step_delay_range=(0.01, 0.02),
            legacy_scroll_back_delay_range=(0.01, 0.02),
            legacy_scroll_settle_range=(0.01, 0.02),
        )

        runner = TaskRunner(
            db=db,
            paths=iso_paths,
            browser_manager=manager,
            anti_risk=fast_risk,
            url_cooldown_range=(0.2, 0.4),
        )

        plugin = XhsCommentsPlugin(
            delay_range=(0.0, 0.0),
            cooldown_every=2,
            cooldown_range=(0.6, 0.8),
            max_end_wait_rounds=10,
            wait_scale=0.04,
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
        # note1: 4 mains + (3+1+3+1)=8 replies = 12 ; note2: 1 main + 3 replies = 4
        assert snap["collected_rows"] == 16, (
            f"预期 16 条（笔记A=12，笔记B=4），实际 {snap['collected_rows']}"
        )
        assert snap["export_file"], "未生成 Excel 导出文件"

        xlsx_path = iso_paths.runtime_dir / snap["export_file"]
        assert xlsx_path.is_file()
        wb = load_workbook(xlsx_path)
        ws = wb.active
        assert ws is not None
        assert ws.max_row == 17  # 1 header + 16 data rows
        header = [ws.cell(1, c).value for c in range(1, 9)]
        print("Excel 表头:", header)
        assert header == [
            "笔记链接",
            "用户名称",
            "时间",
            "地区",
            "类型",
            "评论内容",
            "所属主评论",
            "采集时间",
        ]
        first_row = [ws.cell(2, c).value for c in range(1, 9)]
        print("Excel 首行数据:", first_row)
        assert first_row[1] == "笔记A-主评论用户1"
        assert first_row[2] == "2026-12-02"
        assert first_row[3] == "广东"
        assert first_row[4] == "主评论"
        assert first_row[5] == "笔记A-主评论内容1"
        assert first_row[6] in (None, "")

        rows = [[ws.cell(r, c).value for c in range(1, 9)] for r in range(2, ws.max_row + 1)]
        main_rows = [r for r in rows if r[4] == "主评论"]
        reply_rows = [r for r in rows if r[4] == "回复评论"]
        assert len(main_rows) == 5, len(main_rows)
        assert len(reply_rows) == 11, len(reply_rows)
        # Replies of main comment 1 were expanded via the show-more click
        parent1_replies = [r for r in reply_rows if r[6] == "笔记A-主评论内容1"]
        assert [r[1] for r in parent1_replies] == [
            "笔记A-回复用户1-1",
            "笔记A-回复用户1-2",
            "笔记A-回复用户1-3",
        ]
        assert all(r[3] in (None, "") for r in reply_rows)  # reply rows have no 地区
        wb.close()

        log_text = "\n".join(log["message"] for log in all_logs)
        assert "THE END" in log_text, log_text[-1500:]
        assert "阶段A完成" in log_text
        assert "本笔记采集完成" in log_text
        assert "长休眠" in log_text
        # Last main comment loaded together with THE END must be captured in the final pass.
        assert "补充提取主评论" in log_text, log_text[-2000:]
        # Multi-batch reply expansion: 「展开 2 条回复」 -> 「展开更多回复」 -> button gone.
        assert "展开更多回复" in log_text, log_text[-2000:]

        print("\n=== XhsCommentsPlugin 本地 HTML 端到端验收全部通过！ ===")
    finally:
        try:
            manager.close()  # type: ignore[possibly-undefined]
        except Exception:
            pass
        db.dispose()
        shutil.rmtree(tmp_root, ignore_errors=True)


if __name__ == "__main__":
    main()
