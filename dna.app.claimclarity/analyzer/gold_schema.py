from __future__ import annotations

import threading

from analyzer.tools import ToolLayer
from jobs.build_gold import GOLD_FAMILIES, gold_context

_coverage_lines: dict[tuple[str, str], str] = {}
_coverage_lines_lock = threading.Lock()
COVERAGE_DATE_COLUMNS = (("gold.claim_835", "bpr16_effective_date", "payment date"),
                         ("gold.claim_837", "bht04_date", "submission date"),
                         ("gold.status_277", "stc02_status_effective_date", "277 status date"),
                         ("gold.message_hl7", "msh_07_message_at", "HL7 message date"))


def gold_schema_block(tools: ToolLayer) -> str:
    relations = set(tools.list_relations(charge=False))
    return gold_context([family for family, tables in GOLD_FAMILIES.items()
                         if any(f"gold.{table}" in relations for table in tables)])


def data_coverage_line(tools: ToolLayer) -> str:
    key = (str(tools.session.customer), str(tools.session.version))
    with _coverage_lines_lock:
        line = _coverage_lines.get(key)
        if line is None:
            line = _coverage_lines[key] = _coverage(tools)
        return line


def _coverage(tools: ToolLayer) -> str:
    readable = set(tools.list_relations(charge=False))
    spans = []
    for relation, column, label in COVERAGE_DATE_COLUMNS:
        if relation in readable and column in tools.columns_of(relation):
            earliest, latest = tools._guarded_profile(
                f"SELECT CAST(min({column}) AS DATE), CAST(max({column}) AS DATE) FROM {relation}")[0]
            if earliest is not None:
                spans.append(f"{earliest} to {latest} (by {label})")
    line = f"This customer's data covers {'; '.join(spans)}." if spans else "This customer's data has no dated rows."
    row_counts = [f"{table} {tools._guarded_profile(f'SELECT count(*) FROM gold.{table}')[0][0]:,}"
                  for tables in GOLD_FAMILIES.values() for table in tables if f"gold.{table}" in readable]
    return f"{line} Rows: {'; '.join(row_counts)}." if row_counts else line
