"""Tests for the full target URL list exposed by /api/records."""

from __future__ import annotations

import json
import sys
from pathlib import Path

from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from backend.app.core.config import Settings
from backend.app.core.paths import resolve_app_paths
from backend.app.core.timezone import format_cst_iso, now_cst
from backend.app.db.database import ExecutionRecord
from backend.app.main import create_app


def _add_record(db, *, target_url: str, target_urls: str | None = None, log_file: str | None = None) -> int:
    now = format_cst_iso(now_cst())
    with db.session_factory() as session:
        record = ExecutionRecord(
            plugin_name="淘宝商品评论采集",
            target_url=target_url,
            target_urls=target_urls,
            status="success",
            collected_rows=1,
            duration_seconds=1.0,
            log_file=log_file,
            started_at=now,
            created_at=now,
        )
        session.add(record)
        session.commit()
        session.refresh(record)
        return int(record.id)


def test_init_db_adds_target_urls_column_to_old_database(tmp_path: Path) -> None:
    """Old databases need the additive migration for execution_records.target_urls."""
    import sqlite3

    from backend.app.db.database import DatabaseManager

    db_path = tmp_path / "old.db"
    con = sqlite3.connect(db_path)
    con.execute(
        "CREATE TABLE execution_records ("
        "id INTEGER PRIMARY KEY AUTOINCREMENT, plugin_name VARCHAR(64) NOT NULL, "
        "target_url TEXT NOT NULL, status VARCHAR(20) NOT NULL, "
        "collected_rows INTEGER NOT NULL DEFAULT 0, duration_seconds FLOAT NOT NULL DEFAULT 0, "
        "log_file VARCHAR(255), export_file VARCHAR(255), error_message TEXT, "
        "started_at VARCHAR(40) NOT NULL, finished_at VARCHAR(40), created_at VARCHAR(40) NOT NULL)"
    )
    con.commit()
    con.close()

    db = DatabaseManager(db_path)
    db.init_db("0.1.0")
    con = sqlite3.connect(db_path)
    columns = {row[1] for row in con.execute("PRAGMA table_info(execution_records)")}
    con.close()
    db.dispose()
    assert "target_urls" in columns


def test_records_api_exposes_full_target_url_list(tmp_path: Path) -> None:
    paths = resolve_app_paths(runtime_dir=tmp_path)
    app = create_app(paths=paths, settings=Settings())
    try:
        with TestClient(app) as client:
            db = app.state.db

            # 1) New record: full list persisted as JSON, summary kept in target_url
            rid_new = _add_record(
                db,
                target_url="https://detail.tmall.com/item.htm?id=1 等 2 条链接",
                target_urls=json.dumps(
                    ["https://detail.tmall.com/item.htm?id=1", "https://item.taobao.com/item.htm?id=2"],
                    ensure_ascii=False,
                ),
            )

            # 2) Legacy record: only a summary + task log with the visited URLs
            log_rel = "logs/tasks/task_legacy.log"
            log_path = paths.runtime_dir / log_rel
            log_path.parent.mkdir(parents=True, exist_ok=True)
            log_path.write_text(
                "2026-12-15 17:32:57 +0800 | INFO    | [1/2] 正在访问商品页面: https://x.example/1\n"
                "2026-12-15 17:33:30 +0800 | INFO    | [2/2] 正在访问商品页面: https://y.example/2\n",
                encoding="utf-8",
            )
            rid_legacy_log = _add_record(
                db,
                target_url="https://x.example/1 等 2 条链接",
                log_file=log_rel,
            )

            # 3) Legacy note-style log line (Xiaohongshu plugin wording)
            note_log_rel = "logs/tasks/task_note.log"
            note_log_path = paths.runtime_dir / note_log_rel
            note_log_path.write_text(
                "2026-12-15 18:00:00 +0800 | INFO    | [1/1] 正在访问笔记页面: https://www.xiaohongshu.com/explore/abc\n",
                encoding="utf-8",
            )
            rid_note_log = _add_record(
                db,
                target_url="https://www.xiaohongshu.com/explore/abc",
                log_file=note_log_rel,
            )

            # 4) Legacy record without any log: falls back to the stored summary
            rid_plain = _add_record(db, target_url="https://only.example/item")

            res = client.get("/api/records")
            assert res.status_code == 200
            items = {item["id"]: item for item in res.json()["records"]}

            assert items[rid_new]["target_urls"] == [
                "https://detail.tmall.com/item.htm?id=1",
                "https://item.taobao.com/item.htm?id=2",
            ]
            assert items[rid_new]["target_url"].endswith("等 2 条链接")

            assert items[rid_legacy_log]["target_urls"] == [
                "https://x.example/1",
                "https://y.example/2",
            ]
            assert items[rid_note_log]["target_urls"] == [
                "https://www.xiaohongshu.com/explore/abc",
            ]
            assert items[rid_plain]["target_urls"] == ["https://only.example/item"]
    finally:
        import logging

        root_logger = logging.getLogger()
        for handler in list(root_logger.handlers):
            root_logger.removeHandler(handler)
            handler.close()
