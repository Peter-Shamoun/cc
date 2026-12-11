from __future__ import annotations

import json
import logging
import re
import threading
import time
from dataclasses import dataclass

from pydantic import BaseModel, Field
from strands import Agent

from analyzer.answer import AnalyzerAnswer
from analyzer.b1_commands import CHART_TYPES, checked_chart_choice
from analyzer.prompt_files import fill_prompt
from analyzer.strands_agent import CACHE_POINT, RunCancelled, run_usage
from analyzer.tools import ToolError
from analyzer.tenant_context import TenantContext

log = logging.getLogger(__name__)

PRIOR_RESULT_PROBE = "Earlier result"
MAXIMUM_EARLIER_TABLES = 3

GATE_INSTRUCTIONS = fill_prompt("gates/prior_result_gate.md", chart_types=", ".join(CHART_TYPES)) + "\n"


_RATE_COLUMN = re.compile(r"(rate|share|pct|percent|ratio)", re.IGNORECASE)
_MONEY_COLUMN = re.compile(r"(paid|billed|amount|charge|adjust|allowed|balance|revenue|responsibility|dollar|cost|"
                           r"payment|deductible|coinsurance|copay|outstanding|recover)", re.IGNORECASE)


def formatted_value(column: str, value):
    if value is None or isinstance(value, bool) or not isinstance(value, (int, float)):
        return value
    if _RATE_COLUMN.search(column) and abs(value) <= 1:
        return f"{value * 100:.1f}%"
    if _MONEY_COLUMN.search(column):
        return f"-${-value:,.2f}" if value < 0 else f"${value:,.2f}"
    return f"{value:,}" if isinstance(value, int) else f"{value:,.2f}"


class ChartChoice(BaseModel):
    type: str
    x: str
    y: str
    series: str = ""
    title: str = ""


class PriorResultDecision(BaseModel):
    uses_earlier_table: bool
    table_number: int = Field(description="the table's number as listed; 0 when uses_earlier_table is false")
    chart: ChartChoice | None = None
    sort_by: str = ""
    sort_descending: bool = True
    keep_first_rows: int = 0
    keep_columns: list[str] = Field(default_factory=list)
    keep_rows_where_column: str = ""
    keep_rows_with_values: list[str] = Field(default_factory=list)
    text: str = ""
    reason: str = Field(description="at most 12 words")


class PriorResultRejected(ValueError):
    pass


def earlier_tables(history: list[dict]) -> list[dict]:
    tables = [dict(turn["table"], question=turn["question"]) for turn in history if turn.get("table")]
    return tables[-MAXIMUM_EARLIER_TABLES:]


def gate_user_message(question: str, tables: list[dict]) -> str:
    listed = []
    for number, table in enumerate(tables, start=1):
        asked = " ".join(str(table["question"]).split())
        shown = f"{len(table['rows'])} rows" if table["complete"] else \
            f"the first {len(table['rows'])} of {table['row_count']} rows"
        listed.append(f"Table {number} (answering \"{asked}\"), title \"{table['title']}\", {shown}:\n"
                      f"columns: {json.dumps(table['columns'])}\n"
                      f"rows (values formatted as the reply writes them): "
                      f"{json.dumps([[formatted_value(c, v) for c, v in zip(table['columns'], row)] for row in table['rows']], default=str)}\n\n")
    return f"{''.join(listed)}New question: {question}\n"


def _row_text(value) -> str:
    return "" if value is None else str(value)


def applied(decision: PriorResultDecision, table: dict) -> tuple[list[str], list[list], dict | None]:
    columns = list(table["columns"])
    rows = [list(row) for row in table["rows"]]
    changes_rows = decision.keep_rows_where_column or decision.sort_by or decision.keep_first_rows
    if not table["complete"] and changes_rows:
        raise PriorResultRejected("the earlier table holds only its first rows; filtering, sorting or cutting them "
                                  "would not cover the whole result")

    def index_of(column: str, what: str) -> int:
        if column not in columns:
            raise PriorResultRejected(f"{what} {column!r} is not a column of the earlier table")
        return columns.index(column)

    if decision.keep_rows_where_column:
        position = index_of(decision.keep_rows_where_column, "filter column")
        wanted = {value.casefold() for value in decision.keep_rows_with_values}
        rows = [row for row in rows if _row_text(row[position]).casefold() in wanted]
        if not rows:
            raise PriorResultRejected("no earlier row has those values")
    if decision.sort_by:
        position = index_of(decision.sort_by, "sort column")
        present = [row for row in rows if row[position] is not None]
        missing = [row for row in rows if row[position] is None]
        try:
            rows = sorted(present, key=lambda row: row[position], reverse=decision.sort_descending) + missing
        except TypeError:
            raise PriorResultRejected(f"sort column {decision.sort_by!r} mixes kinds of values") from None
    if decision.keep_first_rows < 0:
        raise PriorResultRejected("keep_first_rows is negative")
    if decision.keep_first_rows:
        rows = rows[:decision.keep_first_rows]
    if decision.keep_columns:
        positions = [index_of(column, "column") for column in decision.keep_columns]
        columns = [columns[position] for position in positions]
        rows = [[row[position] for position in positions] for row in rows]
    chart = None
    if decision.chart is not None:
        choice = {key: value for key, value in decision.chart.model_dump().items() if value not in ("", None)}
        try:
            chart = checked_chart_choice(choice, columns, rows)
        except ToolError as exc:
            raise PriorResultRejected(f"chart: {exc}") from None
    return columns, rows, chart


@dataclass
class PriorResultGateDecision:
    started: float
    tables: list[dict]
    decision: PriorResultDecision | None = None
    usage: dict | None = None
    failure: Exception | None = None


class PriorResultGate:
    def __init__(self, make_model, model_label: str):
        self.make_model = make_model
        self.model_label = model_label

    @staticmethod
    def applies_to(history: list[dict]) -> bool:
        return bool(earlier_tables(history))

    def decide(self, question: str, history: list[dict], cancelled: threading.Event,
               tenant: TenantContext) -> PriorResultGateDecision:
        made = PriorResultGateDecision(started=time.perf_counter(), tables=earlier_tables(history))
        try:
            gate = Agent(model=self.make_model(), tools=[], callback_handler=None,
                         system_prompt=[{"text": GATE_INSTRUCTIONS}, CACHE_POINT, tenant.system_block()])
            result = gate(gate_user_message(question, made.tables), structured_output_model=PriorResultDecision,
                          cancel_signal=cancelled)
            made.usage = run_usage(result, time.perf_counter() - made.started)
            made.decision = result.structured_output
        except Exception as exc:  # noqa: BLE001 - answer_from_decision routes every failure to B1
            made.failure = exc
        return made

    def answer_from_decision(self, made: PriorResultGateDecision, tap, cancelled: threading.Event,
                             audit: list | None = None) -> AnalyzerAnswer | None:
        decision = made.decision
        try:
            if made.usage is not None:
                tap.record_model_usage(self.model_label, made.usage)
            if cancelled.is_set():
                raise RunCancelled()
            if made.failure is not None:
                raise made.failure
            if decision is None:
                raise PriorResultRejected("no structured output")
            log.info("prior result gate: uses_earlier_table=%s table=%d reason=%s latency_ms=%d",
                     decision.uses_earlier_table, decision.table_number, decision.reason,
                     int((time.perf_counter() - made.started) * 1000))
            if not decision.uses_earlier_table:
                return None
            if not 1 <= decision.table_number <= len(made.tables):
                raise PriorResultRejected(f"no earlier table {decision.table_number}")
            table = made.tables[decision.table_number - 1]
            columns, rows, chart = applied(decision, table)
            text = " ".join(decision.text.split())
            if not text:
                raise PriorResultRejected("no reply text")
        except RunCancelled:
            raise
        except Exception as exc:  # noqa: BLE001 - every gate failure falls through to B1; the user never sees it
            if cancelled.is_set():
                raise RunCancelled() from None
            log.info("prior result gate: path=b1 rejected: %s: %s", type(exc).__name__, str(exc).splitlines()[0][:300]
                     if str(exc) else "")
            return None
        elapsed_ms = int((time.perf_counter() - made.started) * 1000)
        tap.route_step(PRIOR_RESULT_PROBE, table["title"], "Answered from a table shown earlier in this chat; no new "
                       "query was needed.", elapsed_ms, "prior_result")
        log.info("prior result gate: path=prior_result rows=%d chart=%s total_ms=%d", len(rows),
                 chart["type"] if chart else "-", elapsed_ms)
        title = (chart or {}).get("title") or table["title"]
        return AnalyzerAnswer(kind="answer", text=text, sql=table["sql"], rows=rows, columns=columns,
                              model=self.model_label, audit=list(audit or []), charts=[chart] if chart else [],
                              table={"title": title, "sql": table["sql"], "columns": columns, "rows": rows})
