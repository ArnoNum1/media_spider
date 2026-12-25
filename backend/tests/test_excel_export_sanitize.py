"""Tests for Excel export sanitising (control characters / formula-like text)."""

from __future__ import annotations

import sys
from pathlib import Path

from openpyxl import load_workbook

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from backend.app.tasks.exporter import (
    _MAX_CELL_CHARS,
    export_rows_to_excel,
    sanitize_cell_value,
)

COLUMNS = (
    ("username", "用户名"),
    ("content", "评论内容"),
)


def test_sanitize_cell_value_strips_illegal_controls() -> None:
    assert sanitize_cell_value("直播间描述\x08与商品\x0b严重不符\x01。") == "直播间描述与商品严重不符。"
    # tab / newline / carriage return are valid in xlsx cells and must be kept
    assert sanitize_cell_value("第一行\t带制表\r\n第二行") == "第一行\t带制表\r\n第二行"
    # non-string values pass through untouched
    assert sanitize_cell_value(12) == 12
    assert sanitize_cell_value(None) is None
    assert sanitize_cell_value(3.5) == 3.5
    # Excel hard limit per cell
    long_text = "评" * (_MAX_CELL_CHARS + 10)
    assert len(sanitize_cell_value(long_text)) == _MAX_CELL_CHARS


def test_export_handles_illegal_control_characters(tmp_path: Path) -> None:
    """A comment with C0 control chars must not fail the whole workbook export."""
    out_xlsx = tmp_path / "exports" / "sanitized.xlsx"
    dirty = (
        "直播间描述\x08与商品严重不符。\x0b直播间说商品有7天考虑期，期间激活都可以。"
        "\x0c结果下单后直接激活。\x1f客服态度极差。"
    )
    rows = [
        {"username": "用户A", "content": dirty},
        {"username": "用户B", "content": "=SUM(A1:A2)"},   # formula-like text stays text
        {"username": "用户C", "content": "#N/A"},          # error-code-like text stays text
        {"username": "用户D", "content": "正常评论\n带换行"},
    ]
    export_rows_to_excel(rows, columns=COLUMNS, output_path=out_xlsx, sheet_name="评论")
    assert out_xlsx.is_file()

    wb = load_workbook(out_xlsx)
    ws = wb.active
    assert ws is not None
    assert ws.cell(2, 2).value == (
        "直播间描述与商品严重不符。直播间说商品有7天考虑期，期间激活都可以。"
        "结果下单后直接激活。客服态度极差。"
    )
    formula_like = ws.cell(3, 2)
    assert formula_like.value == "=SUM(A1:A2)"
    assert formula_like.data_type == "s"
    error_like = ws.cell(4, 2)
    assert error_like.value == "#N/A"
    assert error_like.data_type == "s"
    assert ws.cell(5, 2).value == "正常评论\n带换行"
    wb.close()
