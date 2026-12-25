"""Real headed Chrome local-HTML acceptance test for JdCommentsPlugin (ZERO real JD visits).

Builds two local HTML pages faithfully reproducing the DOM structure captured in:
  - reference/jd_card.txt          (.sku-title-name, .all-btn「全部评价」, #comment-root)
  - reference/jd_comment.txt       (#rateList overlay, ._rateListContainer_, [data-virtuoso-scroller], .jdc-pc-rate-card)
  - reference/jd_comment_down.txt  (fold block 「N个用户默认评价了该商品」)

Verifies:
  1. Product page #1 -> clicking 「全部评价」 -> #rateList overlay opens -> scrolling the
     virtual list loads more cards -> the 「已为您过滤了参考价值不大的评价」 fold block is
     clicked automatically -> more cards appear -> stops on 「N个用户默认评价了该商品」.
  2. Product page #2 without any fold blocks -> stops after 8 empty scrolls.
  3. Built-in JD small & large anti-risk cooldown pacing + Excel export + SQLite record.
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
from backend.app.plugins.jd_comments import JdCommentsPlugin
from backend.app.spider.anti_risk import AntiRiskConfig
from backend.app.tasks.runner import TaskRunner


def _build_jd_local_html(
    title: str,
    item_prefix: str,
    *,
    max_batches: int,
    include_filter_fold: bool,
    include_bottom_fold: bool,
) -> str:
    return f"""<!doctype html>
<html lang="zh-CN">
<head>
  <meta charset="UTF-8" />
  <title>{title}</title>
  <style>
    body {{ font-family: "Microsoft YaHei", sans-serif; margin: 0; background: #f5f5f5; }}
    .page {{ padding: 20px; }}
    .sku-title {{ display: flex; justify-content: space-between; color: #000; }}
    .sku-title-name {{ font-size: 18px; font-weight: 700; }}
    .all-btn {{
      display: inline-flex; align-items: center; gap: 4px; margin-top: 12px;
      padding: 6px 14px; border: 1px solid #ddd; border-radius: 16px; cursor: pointer;
    }}
    #rateList {{
      position: fixed; inset: 0; background: rgba(0, 0, 0, 0.4);
      display: flex; align-items: center; justify-content: center; z-index: 100;
    }}
    ._rateListBox_1ygkr_1 {{
      width: 760px; height: 620px; background: #fff; border-radius: 10px;
      display: flex; flex-direction: column; overflow: hidden;
    }}
    ._title_1ygkr_22 {{
      flex: 0 0 56px; display: flex; align-items: center; justify-content: space-between;
      padding: 0 20px; border-bottom: 1px solid #eee; font-weight: 600;
    }}
    ._rateListContainer_1ygkr_45 {{ flex: 1; overflow-y: auto; }}
    ._list_1ygkr_67 {{ padding: 0; background: #fff; }}
    ._listItem_1ygkr_73 {{ padding: 0; }}
    [data-virtuoso-scroller="true"] {{
      height: 480px; overflow-y: auto; position: relative;
    }}
    .jdc-pc-rate-card {{ padding: 14px 18px; border-bottom: 1px solid #f0f0f0; }}
    .jdc-pc-rate-card-user {{ display: flex; align-items: center; gap: 8px; }}
    .jdc-pc-rate-card-nick {{ font-weight: 600; }}
    .jd-content-pc-tag {{ font-size: 12px; color: #999; }}
    .jdc-pc-rate-card-info-left {{ display: flex; align-items: center; gap: 6px; font-size: 12px; color: #999; }}
    .jdc-pc-rate-card-main-desc {{ display: block; margin: 6px 0; font-size: 14px; color: #222; }}
    .jdc-pc-rate-card-reply {{ font-size: 13px; color: #666; background: #fafafa; padding: 6px 8px; }}
    .jdc-pc-rate-card-info-right {{ display: flex; justify-content: flex-end; gap: 14px; font-size: 12px; color: #999; }}
    ._foldComment_1ygkr_104 {{ display: flex; justify-content: center; padding: 16px 0; }}
    ._content_1ygkr_91, ._hoverContent_1ygkr_111 {{ font-size: 15px; color: #888b94; }}
    ._hoverContent_1ygkr_111 {{ cursor: pointer; }}
  </style>
</head>
<body>
  <div class="page">
    <div class="card">
      <div class="sku-title">
        <span class="sku-title-text"><span class="sku-title-name">{title}</span></span>
      </div>
      <div id="comment-root" class="comment-root">
        <div class="top-block">
          <div id="comment-title" class="comment-title">买家评价(500+)</div>
        </div>
        <ul class="list">
          <li class="item"><div class="comment-user"><div class="nickname">预览用户</div></div>
            <div class="info text-ellipsis-2">这是商品页评价预览</div></li>
        </ul>
        <div class="all-btn" id="view-all-btn"><div>全部评价</div></div>
      </div>
    </div>
  </div>
  <script>
    (function () {{
      const PREFIX = {item_prefix!r};
      const MAX_BATCHES = {max_batches};
      const INCLUDE_FILTER = {str(include_filter_fold).lower()};
      const INCLUDE_BOTTOM = {str(include_bottom_fold).lower()};
      const BATCH_SIZE = 4;

      let loadedBatches = 0;
      let filterShown = false;
      let filterUsed = false;
      let bottomShown = false;
      let scroller = null;
      let listEl = null;

      function cardHtml(n) {{
        const replyText = (n % 3 === 0) ? '回复' : String(n);
        const tag = (n === 1) ? '该店铺购买≥2次' : '';
        const reply = (n % 2 === 0)
          ? '<div class="jdc-pc-rate-card-reply"><b>商家：</b><span>' + PREFIX + '商家回复' + n + '</span></div>'
          : '';
        return (
          '<div data-index="' + (n - 1) + '" data-item-index="' + (n - 1) + '" class="_listItem_1ygkr_73">' +
            '<div class="jdc-pc-rate-card">' +
              '<div class="jdc-pc-rate-card-user">' +
                '<div class="jdc-avatar" style="width:32px;height:32px;"><img alt="avatar" src="data:image/gif;base64,R0lGODlhAQABAAAAACw="></div>' +
                '<span class="jdc-pc-rate-card-nick">' + PREFIX + '用户' + n + '</span>' +
                '<div class="jd-content-pc-tag">' + tag + '</div>' +
              '</div>' +
              '<div class="jdc-pc-rate-card-content">' +
                '<div class="jdc-pc-rate-card-info top">' +
                  '<div class="jdc-pc-rate-card-info-left">' +
                    '<div class="jdc-pc-icon-star-good mr star-good-1"></div>' +
                    '<img alt="star" src="data:image/gif;base64,R0lGODlhAQABAAAAACw=">' +
                    '<span class="seperate"></span>' +
                    '<span class="date list">12-08</span>' +
                    '<span class="info">规格' + n + '</span>' +
                  '</div>' +
                '</div>' +
                '<div class="jdc-pc-rate-card-main"><span class="jdc-pc-rate-card-main-desc">' +
                  PREFIX + '第 ' + n + ' 条本地仿真评价内容，物流很快体验很好' +
                '</span></div>' +
                reply +
                '<div class="jdc-pc-rate-card-info">' +
                  '<div class="jdc-pc-rate-card-info-left"></div>' +
                  '<div class="jdc-pc-rate-card-info-right">' +
                    '<div class="jdc-pc-rate-card-info-right-item"><span class="jdc-count">' + replyText + '</span></div>' +
                    '<div class="jdc-pc-rate-card-info-right-item"><span class="jdc-count">有用</span></div>' +
                  '</div>' +
                '</div>' +
              '</div>' +
            '</div>' +
          '</div>'
        );
      }}

      function appendBatch() {{
        const start = loadedBatches * BATCH_SIZE;
        for (let i = 1; i <= BATCH_SIZE; i += 1) {{
          listEl.insertAdjacentHTML('beforeend', cardHtml(start + i));
        }}
        loadedBatches += 1;
      }}

      function appendFold(contentClass, text) {{
        const fold = document.createElement('div');
        fold.className = 'fold-block';
        fold.innerHTML =
          '<div class="_foldComment_1ygkr_104">' +
            '<div class="' + contentClass + '">' + text + '</div>' +
          '</div>';
        listEl.appendChild(fold);
        return fold;
      }}

      function addFilterFold() {{
        filterShown = true;
        const fold = appendFold('_hoverContent_1ygkr_111', '已为您过滤了参考价值不大的评价');
        fold.querySelector('._hoverContent_1ygkr_111').addEventListener('click', function () {{
          if (filterUsed) return;
          filterUsed = true;
          fold.remove();
          appendBatch();
        }});
      }}

      function onReachBottom() {{
        if (loadedBatches < MAX_BATCHES) {{
          appendBatch();
        }}
        if (INCLUDE_FILTER && !filterShown && loadedBatches >= MAX_BATCHES) {{
          addFilterFold();
          return;
        }}
        if (
          INCLUDE_BOTTOM &&
          !bottomShown &&
          loadedBatches >= MAX_BATCHES &&
          (!INCLUDE_FILTER || filterUsed)
        ) {{
          bottomShown = true;
          appendFold('_content_1ygkr_91', '500个用户默认评价了该商品');
        }}
      }}

      function buildOverlay() {{
        const overlay = document.createElement('div');
        overlay.id = 'rateList';
        overlay.innerHTML =
          '<div class="jdc-page-overlay _rateListBox_1ygkr_1">' +
            '<div class="_title_1ygkr_22">' +
              '<div class="_titleName_1ygkr_31">商品评价</div>' +
              '<div class="_closeIcon_1ygkr_39"></div>' +
            '</div>' +
            '<div class="_rateListContainer_1ygkr_45">' +
              '<div class="_listHeader_19gj1_1"><div class="_filter_19gj1_15">' +
                '<div class="_sort_19gj1_22">最新</div><div class="_skuSelect_19gj1_28">当前商品</div>' +
              '</div></div>' +
              '<div class="_list_1ygkr_67"><div>' +
                '<div data-virtuoso-scroller="true">' +
                  '<div data-viewport-type="window" style="height:100%;">' +
                    '<div data-testid="virtuoso-item-list"></div>' +
                  '</div>' +
                '</div>' +
              '</div></div>' +
            '</div>' +
          '</div>';
        document.body.appendChild(overlay);
        scroller = overlay.querySelector('[data-virtuoso-scroller="true"]');
        listEl = overlay.querySelector('[data-testid="virtuoso-item-list"]');
        appendBatch();
        scroller.addEventListener('scroll', function () {{
          if (scroller.scrollTop + scroller.clientHeight >= scroller.scrollHeight - 30) {{
            onReachBottom();
          }}
        }});
      }}

      document.getElementById('view-all-btn').addEventListener('click', function () {{
        if (!document.getElementById('rateList')) buildOverlay();
      }});
    }})();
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

    tmp_root = Path(tempfile.mkdtemp(prefix="verify_jd_plugin_"))
    try:
        html_dir = tmp_root / "html"
        html_dir.mkdir(parents=True)
        p1 = html_dir / "product1.html"
        p2 = html_dir / "product2.html"
        p1.write_text(
            _build_jd_local_html(
                "本地仿真京东商品A",
                "商品A-",
                max_batches=2,
                include_filter_fold=True,
                include_bottom_fold=True,
            ),
            encoding="utf-8",
        )
        p2.write_text(
            _build_jd_local_html(
                "本地仿真京东商品B",
                "商品B-",
                max_batches=2,
                include_filter_fold=False,
                include_bottom_fold=False,
            ),
            encoding="utf-8",
        )

        iso_paths = resolve_app_paths(runtime_dir=tmp_root / "runtime")
        iso_paths.ensure_runtime_dirs()
        db = DatabaseManager(iso_paths.db_path)
        db.init_db("0.1.0")

        manager = BrowserManager(paths=iso_paths)
        manager.resolve_binaries = lambda: (chrome_exe, driver_exe)  # type: ignore[method-assign]

        # Fast test pacing; the real pure-JS scroll + batch cooldown stay active.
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
            url_cooldown_range=(0.2, 0.4),
        )

        plugin = JdCommentsPlugin(
            max_no_new_scrolls=8,
            anti_risk_config=fast_risk,
            delay_range=(0.0, 0.0),
            cooldown_every=4,
            cooldown_range=(0.6, 0.8),
            url_cooldown_range=(0.2, 0.4),
            max_fold_clicks=4,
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
        # p1: 2 batches (8 cards) + 1 batch unlocked by the filter fold (4 cards) = 12
        # p2: 2 batches (8 cards)
        assert snap["collected_rows"] == 20, (
            f"预期 20 条评论（p1=12, p2=8），实际 {snap['collected_rows']}"
        )
        assert snap["export_file"], "未生成 Excel 导出文件"

        xlsx_path = iso_paths.runtime_dir / snap["export_file"]
        assert xlsx_path.is_file()
        wb = load_workbook(xlsx_path)
        ws = wb.active
        assert ws is not None
        assert ws.max_row == 21  # 1 header + 20 data rows
        header = [ws.cell(1, c).value for c in range(1, 12)]
        print("Excel 表头:", header)
        assert header == [
            "商品标题",
            "商品链接",
            "用户昵称",
            "购买标识",
            "评论时间",
            "购买规格",
            "评论内容",
            "商家回复",
            "回复数",
            "有用数",
            "采集时间",
        ]
        first_row = [ws.cell(2, c).value for c in range(1, 12)]
        print("Excel 首行数据:", first_row)
        assert first_row[0] == "本地仿真京东商品A"
        assert first_row[2] == "商品A-用户1"
        assert first_row[3] == "该店铺购买≥2次"
        assert first_row[4] == "12-08"
        assert first_row[5] == "规格1"
        assert "商品A-第 1 条本地仿真评价内容" in first_row[6]
        assert first_row[8] == 1  # reply count
        assert first_row[9] == 0  # 有用 label -> 0
        wb.close()

        log_text = "\n".join(log["message"] for log in all_logs)
        assert "过滤了参考价值不大的评价" in log_text, log_text[-1500:]
        assert "判定已滚动到评论底部" in log_text
        assert "长休眠" in log_text
        assert "先冷却确认是否被限流" in log_text
        assert "确认评论已到底部" in log_text

        print("\n=== JdCommentsPlugin 本地 HTML 端到端验收全部通过！ ===")
    finally:
        try:
            manager.close()  # type: ignore[possibly-undefined]
        except Exception:
            pass
        db.dispose()
        shutil.rmtree(tmp_root, ignore_errors=True)


if __name__ == "__main__":
    main()
