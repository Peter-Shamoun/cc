from __future__ import annotations

import threading
import time

import pytest

from analyzer.prior_result_gate import (PriorResultDecision, PriorResultGate, PriorResultGateDecision,
                                        PriorResultRejected, applied, earlier_tables, gate_user_message)
from api.mapping import conversation_history, shown_table

TABLE = {"title": "Denial rate by month", "sql": "SELECT month, denial_rate FROM t", "question": "Denial trend?",
         "columns": ["service_month", "payer_name", "denial_rate"],
         "rows": [["2026-07-01", "AETNA", 0.075], ["2026-08-01", "AETNA", 0.075], ["2026-09-01", "HUMANA", 0.086]],
         "row_count": 3, "complete": True}


class Tap:
    def __init__(self):
        self.routes = []
        self.usage = []

    def route_step(self, probe, target, summary, elapsed_ms, via):
        self.routes.append((probe, target, via))

    def record_model_usage(self, model, usage):
        self.usage.append(model)


def decision(**fields) -> PriorResultDecision:
    return PriorResultDecision(**{"uses_earlier_table": True, "table_number": 1, "text": "Here it is.",
                                  "reason": "plot", **fields})


def made(chosen: PriorResultDecision | None, tables=(TABLE,), failure=None) -> PriorResultGateDecision:
    return PriorResultGateDecision(started=time.perf_counter(), tables=list(tables), decision=chosen,
                                   usage={"input_tokens": 1}, failure=failure)


def test_plot_the_earlier_table_draws_its_rows_without_a_query():
    gate = PriorResultGate(make_model=None, model_label="haiku")
    tap = Tap()
    answer = gate.answer_from_decision(made(decision(chart={"type": "line", "x": "service_month", "y": "denial_rate"},
                                                     text="Denial rate rose to 8.6% in September.")),
                                       tap, threading.Event())
    assert answer.kind == "answer" and answer.sql == TABLE["sql"]
    assert answer.charts == [{"type": "line", "x": "service_month", "y": "denial_rate"}]
    assert answer.table["rows"] == TABLE["rows"]
    assert tap.routes == [("Earlier result", "Denial rate by month", "prior_result")]


def test_filter_sort_cut_and_columns_apply_in_that_order():
    columns, rows, chart = applied(decision(keep_rows_where_column="payer_name", keep_rows_with_values=["aetna"],
                                            sort_by="service_month", sort_descending=True, keep_first_rows=1,
                                            keep_columns=["service_month", "denial_rate"]), TABLE)
    assert columns == ["service_month", "denial_rate"]
    assert rows == [["2026-08-01", 0.075]]
    assert chart is None


@pytest.mark.parametrize("bad", [
    {"sort_by": "paid_amount"},
    {"chart": {"type": "line", "x": "service_month", "y": "payer_name"}},
    {"chart": {"type": "pie", "x": "service_month", "y": "denial_rate"}},
    {"keep_rows_where_column": "payer_name", "keep_rows_with_values": ["CIGNA"]},
])
def test_a_decision_the_table_cannot_satisfy_is_rejected(bad):
    with pytest.raises(PriorResultRejected):
        applied(decision(**bad), TABLE)


def test_a_table_cut_at_the_preview_limit_is_not_offered_to_the_gate():
    complete = {key: value for key, value in TABLE.items() if key != "question"}
    partial = {**complete, "row_count": 500, "complete": False}
    assert not PriorResultGate.applies_to([{"question": "Denial trend?", "table": partial}])
    assert PriorResultGate.applies_to([{"question": "Denial trend?", "table": complete}])
    assert earlier_tables([{"question": "a", "table": complete}, {"question": "b", "table": partial}]) == \
        [{**complete, "question": "a"}]


def test_declined_failed_or_invalid_decisions_fall_through_to_b1():
    gate = PriorResultGate(make_model=None, model_label="haiku")
    tap = Tap()
    assert gate.answer_from_decision(made(decision(uses_earlier_table=False, table_number=0)), tap,
                                     threading.Event()) is None
    assert gate.answer_from_decision(made(decision(table_number=4)), tap, threading.Event()) is None
    assert gate.answer_from_decision(made(None, failure=RuntimeError("bedrock down")), tap, threading.Event()) is None
    assert gate.answer_from_decision(made(decision(text="  ")), tap, threading.Event()) is None
    assert tap.routes == []


def test_history_carries_the_stored_table_and_the_gate_sees_only_answers_with_one():
    messages = [
        {"id": "m_1", "role": "user", "text": "Denial trend?"},
        {"id": "m_2", "role": "assistant", "parentId": "m_1", "finishReason": "stop", "parts": [
            {"type": "text", "id": "p_1", "text": "Denials rose."},
            {"type": "code", "id": "p_2", "role": "query", "code": "SELECT month, denial_rate FROM t"},
            {"type": "table", "id": "p_3", "title": "Denial rate by month", "sqlPartId": "p_2", "rowCount": 1,
             "columns": [{"key": "service_month"}, {"key": "denial_rate"}], "rows": [["2026-07-01", 0.075]]}]},
        {"id": "m_3", "role": "user", "text": "Thanks, and how many claims?", "parentId": "m_2"},
        {"id": "m_4", "role": "assistant", "parentId": "m_3", "finishReason": "stop",
         "parts": [{"type": "text", "id": "p_4", "text": "1,203 claims."}]},
    ]
    history = conversation_history(messages, "m_4")
    assert history[0]["table"] == {"title": "Denial rate by month", "sql": "SELECT month, denial_rate FROM t",
                                   "columns": ["service_month", "denial_rate"], "rows": [["2026-07-01", 0.075]],
                                   "row_count": 1, "complete": True}
    assert history[1]["table"] is None
    tables = earlier_tables(history)
    assert len(tables) == 1 and PriorResultGate.applies_to(history)
    assert '"Denial trend?"' in gate_user_message("Plot it", tables)
    assert shown_table([{"type": "text", "text": "x"}], "") is None


def test_the_gate_reads_rates_and_money_the_way_the_reply_writes_them():
    message = gate_user_message("Plot it", [{**TABLE, "columns": ["payer_name", "denial_rate", "billed_amount", "claims"],
                                             "rows": [["AVALON", 0.2232, 1234.5, 193186]]}])
    assert '["AVALON", "22.3%", "$1,234.50", "193,186"]' in message
