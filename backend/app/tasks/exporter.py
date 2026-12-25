"""Excel (.xlsx) exporter for collected scraping records."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

from openpyxl import Workbook
from openpyxl.styles import Alignment, Font, PatternFill

# openpyxl refuses to write control characters matching
# [\000-\010] | [\013-\014] | [\016-\037] and raises
# "IllegalCharacterError: ... cannot be used in worksheets." for the whole workbook.
# Scraped comment text can carry such stray characters (copy/paste, HTML entities,
# emoji fallbacks ...), so every string cell is cleaned before it is written.
_ILLEGAL_XLSX_CHARS_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f]")
# Excel's hard limit for one cell.
_MAX_CELL_CHARS = 32767


def sanitize_cell_value(value: Any) -> Any:
    """Return a value that is safe to store in an Excel cell.

    * strips control characters Excel/openpyxl cannot store (tab/newline/CR kept),
    * caps strings at Excel's 32,767 character limit,
    * leaves numbers, dates, bools and None untouched.
    """
    if not isinstance(value, str):
        return value
    cleaned = _ILLEGAL_XLSX_CHARS_RE.sub("", value)
    if len(cleaned) > _MAX_CELL_CHARS:
        cleaned = cleaned[:_MAX_CELL_CHARS]
    return cleaned


def export_rows_to_excel(
    rows: list[dict[str, Any]],
    columns: tuple[tuple[str, str], ...],
    output_path: Path,
    sheet_name: str = "采集结果",
) -> Path:
    """Write structured scraping rows to a styled .xlsx workbook."""
    output_path.parent.mkdir(parents=True, exist_ok=True)
    wb = Workbook()
    ws = wb.active
    assert ws is not None
    ws.title = sheet_name[:31]

    if not columns and rows:
        columns = tuple((k, k) for k in rows[0].keys())

    header_fill = PatternFill(start_color="1664FF", end_color="1664FF", fill_type="solid")
    header_font = Font(name="Microsoft YaHei", size=11, bold=True, color="FFFFFF")
    body_font = Font(name="Microsoft YaHei", size=10)

    # Header row
    headers = [label for _, label in columns]
    ws.append(headers)
    for col_idx in range(1, len(headers) + 1):
        cell = ws.cell(row=1, column=col_idx)
        cell.fill = header_fill
        cell.font = header_font
        cell.alignment = Alignment(horizontal="center", vertical="center")
    ws.row_dimensions[1].height = 26
    ws.freeze_panes = "A2"

    # Data rows
    keys = [key for key, _ in columns]
    col_widths = [max(10, len(label) * 2 + 4) for label in headers]

    for row_data in rows:
        values = [sanitize_cell_value(row_data.get(key, "")) for key in keys]
        ws.append(values)
        current_row_idx = ws.max_row
        for idx, val in enumerate(values, start=1):
            cell = ws.cell(row=current_row_idx, column=idx)
            # Scraped text must stay text: openpyxl turns a leading "=" into a
            # formula cell and exact error codes (#N/A ...) into error cells.
            if isinstance(val, str) and cell.data_type in ("f", "e"):
                cell.data_type = "s"
            cell.font = body_font
            cell.alignment = Alignment(vertical="top", wrap_text=True)
            val_len = min(56, len(str(val or "")) + 4)
            if val_len > col_widths[idx - 1]:
                col_widths[idx - 1] = val_len

    for idx, width in enumerate(col_widths, start=1):
        col_letter = ws.cell(row=1, column=idx).column_letter
        ws.column_dimensions[col_letter].width = min(58, width)

    wb.save(output_path)
    return output_path
