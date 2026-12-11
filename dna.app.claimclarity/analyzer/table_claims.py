from __future__ import annotations

import re

from analyzer.config import TABLE_PREVIEW_ROWS

WHOLE_TABLE_CLAIM = re.compile(
    r"\b(full|complete|entire) (list|table|breakdown)\b"
    r"|\btable (lists|shows|has|includes|contains) (each|every|all)\b"
    r"|\b(each|every|all) .{0,40}\b(is|are) (in|listed in|shown in) the table\b", re.IGNORECASE)


def table_row(columns: list, row: list) -> dict:
    return dict(zip(columns, row))


def table_shows(shown: dict) -> dict:
    if shown["row_count"] <= TABLE_PREVIEW_ROWS:
        return {"rows": f"all {shown['row_count']}", "csv_attached": False}
    return {"rows": f"1-{TABLE_PREVIEW_ROWS} of {shown['row_count']}",
            "first_row": table_row(shown["columns"], shown["all_rows"][0]),
            "last_row": table_row(shown["columns"], shown["all_rows"][TABLE_PREVIEW_ROWS - 1]),
            "csv_attached": True}


def whole_table_claim_rejected(shown: dict) -> str:
    last_row = table_row(shown["columns"], shown["all_rows"][TABLE_PREVIEW_ROWS - 1])
    summary = ", ".join(f"{column}={value}" for column, value in last_row.items())
    return (f"the table shows only rows 1-{TABLE_PREVIEW_ROWS} of {shown['row_count']}; say the table shows the "
            f"first {TABLE_PREVIEW_ROWS} and the CSV has all {shown['row_count']}, and do not point to the table "
            f"for rows after {summary}")
