from __future__ import annotations

import re
from datetime import date

DATE_LIKE = re.compile(r"^\d{4}-\d{2}(-\d{2})?")


def is_number(value) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def numeric_columns(columns: list[str], rows: list) -> list[int]:
    return [index for index in range(len(columns))
            if all(is_number(row[index]) for row in rows if row[index] is not None)
            and any(row[index] is not None for row in rows)]


def integer_columns(columns: list[str], rows: list) -> list[int]:
    return [index for index in numeric_columns(columns, rows)
            if all(isinstance(row[index], int) for row in rows if row[index] is not None)]


def row_objects(columns: list[str], rows: list) -> list[dict]:
    return [dict(zip(columns, row)) for row in rows]


def row_label(columns: list[str], row, numeric: list[int]) -> dict:
    return {column: row[index] for index, column in enumerate(columns) if index not in numeric}


def column_facts(columns: list[str], rows: list) -> dict:
    numeric = numeric_columns(columns, rows)
    facts = {}
    for index in numeric:
        present = [row for row in rows if row[index] is not None]
        total = sum(row[index] for row in present)
        highest = max(present, key=lambda row: row[index])
        lowest = min(present, key=lambda row: row[index])
        facts[columns[index]] = {
            "sum": round(total, 10) if isinstance(total, float) else total,
            "highest": {"value": highest[index], "row": row_label(columns, highest, numeric)},
            "lowest": {"value": lowest[index], "row": row_label(columns, lowest, numeric)}}
    return facts


def sorted_by(columns: list[str], rows: list) -> str:
    numeric = numeric_columns(columns, rows)
    for index, column in enumerate(columns):
        values = [row[index] for row in rows]
        if len(values) < 2 or None in values or len(set(values)) == 1:
            continue
        if index not in numeric and not all(isinstance(value, str) and DATE_LIKE.match(value) for value in values):
            continue
        pairs = list(zip(values, values[1:]))
        if all(first <= second for first, second in pairs):
            return f"{column} ascending"
        if all(first >= second for first, second in pairs):
            return f"{column} descending"
    return "no column"


def ascending_date_column(columns: list[str], all_rows: list) -> str | None:
    for index, column in enumerate(columns):
        values = [row[index] for row in all_rows if row[index] is not None]
        if not all(isinstance(value, date) or isinstance(value, str) and DATE_LIKE.match(value) for value in values):
            continue
        if len(set(values)) >= 2 and all(first <= second for first, second in zip(values, values[1:])):
            return column
    return None
