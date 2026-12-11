from __future__ import annotations

import difflib
import threading

import sqlglot
from sqlglot import exp

from analyzer import tools as tool_layer

NAME_COLUMN_SOURCES = {"n1_pr_payer_name": "gold.payment_835", "nm1_pr_payer_name": "gold.claim_837"}
SIMILAR_VALUES_CONSIDERED = 8
CANDIDATES_SHOWN = 10

_stored_values: dict[tuple[str, str, str], dict[str, int] | None] = {}
_stored_values_lock = threading.Lock()


def name_literals(sql: str) -> list[tuple[str, str, bool]]:
    found = []
    for statement in sqlglot.parse(sql, read="duckdb"):
        for comparison in statement.find_all(exp.EQ, exp.In):
            if isinstance(comparison.parent, exp.Not):
                continue
            sides = ([(comparison.this, comparison.expression), (comparison.expression, comparison.this)]
                     if isinstance(comparison, exp.EQ)
                     else [(comparison.this, item) for item in comparison.expressions])
            for column_side, literal_side in sides:
                named = _name_column(column_side)
                if named and isinstance(literal_side, exp.Literal) and literal_side.is_string:
                    found.append((named[0], literal_side.this, named[1]))
    return found


def _name_column(node) -> tuple[str, bool] | None:
    case_insensitive = False
    while isinstance(node, (exp.Upper, exp.Lower, exp.Trim)):
        case_insensitive = case_insensitive or not isinstance(node, exp.Trim)
        node = node.this
    if isinstance(node, exp.Column) and node.name in NAME_COLUMN_SOURCES:
        return node.name, case_insensitive
    return None


def stored_values(tools: tool_layer.ToolLayer, column: str) -> dict[str, int] | None:
    key = (str(tools.session.customer), str(tools.session.version), column)
    with _stored_values_lock:
        if key not in _stored_values:
            _stored_values[key] = _read_stored_values(tools, column)
        return _stored_values[key]


def _read_stored_values(tools: tool_layer.ToolLayer, column: str) -> dict[str, int] | None:
    relation = NAME_COLUMN_SOURCES[column]
    if relation not in tools.list_relations(charge=False) or column not in tools.columns_of(relation):
        return None
    with tools._borrowed_connection() as connection:
        rows = tool_layer.execute_with_time_limit(
            connection, f"SELECT {column}, count(*) FROM {relation} WHERE {column} IS NOT NULL GROUP BY 1",
            tools.config.time_limit_seconds).fetchall()
    return {str(value): rows_count for value, rows_count in rows}


def unknown_name_message(column: str, literal: str, values: dict[str, int], *,
                         case_insensitive: bool = False) -> str | None:
    folded = literal.strip().lower()
    if literal in values or (case_insensitive and literal.lower() in {value.lower() for value in values}):
        return None
    candidates = [value for value in values if folded in value.lower()]
    label = "Stored values that contain it"
    if not candidates:
        close = set(difflib.get_close_matches(folded, {value.lower() for value in values}, n=SIMILAR_VALUES_CONSIDERED))
        candidates = [value for value in values if value.lower() in close]
        label = "Closest stored values"
    candidates.sort(key=lambda value: (-values[value], value))
    listed = ", ".join(f"'{value}' ({values[value]} rows)" for value in candidates[:CANDIDATES_SHOWN]) or "none"
    if len(candidates) > CANDIDATES_SHOWN:
        listed += f" and {len(candidates) - CANDIDATES_SHOWN} more"
    return (f"no {column} equals '{literal}'. {label}: {listed}. "
            "These are different stored spellings, each with its own rows: "
            f"run lookup {column} \"{literal}\" for the full list, filter on every value that fits, and say which you used.")
