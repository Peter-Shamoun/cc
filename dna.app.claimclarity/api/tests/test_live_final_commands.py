import json
import threading
import time
from types import SimpleNamespace

from api.live import COVERAGE_LABEL, FINAL_LABEL, LiveTap


def _tap():
    events = []
    return LiveTap(emit=events.append, cancelled=threading.Event(), started=time.perf_counter()), events


def test_reply_emits_no_status_or_step():
    tap, events = _tap()
    step_id = tap.tool_call_started("reply", {"text": "hello"})
    tap.tool_call_finished(step_id, "hello")
    assert events == []
    assert tap.ask_args is None and tap.refuse_args is None


def test_say_does_not_set_refuse_args():
    tap, events = _tap()
    step_id = tap.tool_call_started("say", {"text": "There were 12 denials."})
    tap.tool_call_finished(step_id, "ok")
    assert events == []
    assert tap.refuse_args is None
    assert tap.ask_args is None


def test_refuse_and_ask_set_their_own_args():
    tap, _ = _tap()
    tap.tool_call_finished(tap.tool_call_started("refuse", {"reason": "out of scope"}), "ok")
    assert tap.refuse_args == {"reason": "out of scope"}
    assert tap.ask_args is None
    tap, _ = _tap()
    tap.tool_call_finished(tap.tool_call_started("ask", {"question": "Which payer?", "questions": []}), "ok")
    assert tap.ask_args == {"question": "Which payer?"}
    assert tap.refuse_args is None


def test_coverage_shows_dates_as_profile_step():
    tap, events = _tap()
    coverage = "Claims cover 2024-01-01 to 2024-06-30."
    step_id = tap.tool_call_started("coverage", {})
    tap.tool_call_finished(step_id, json.dumps({"coverage": coverage}))
    assert events[0] == {"type": "status", "label": COVERAGE_LABEL}
    step = events[1]
    assert step["type"] == "step.explore"
    assert step["probe"] == "profile"
    assert step["target"] == "the data's date range"
    assert step["summary"] == coverage
    assert events[2] == {"type": "status", "label": "Deciding the next step"}


def test_coverage_summary_is_truncated_to_500_characters():
    tap, events = _tap()
    step_id = tap.tool_call_started("coverage", {})
    tap.tool_call_finished(step_id, json.dumps({"coverage": "x" * 600}))
    assert events[1]["summary"] == "x" * 500


def test_second_answer_finishes_the_first_with_its_own_row_count():
    tap, events = _tap()
    first = tap.tool_call_started("answer", {"sql": "select 1"})
    tap.tool_call_finished(first, json.dumps({"row_count": 3, "columns": ["a"]}))
    assert [e["type"] for e in events] == ["step.sql_running", "status"]
    second = tap.tool_call_started("answer", {"sql": "select 2"})
    tap.tool_call_finished(second, json.dumps({"row_count": 5, "columns": ["b"]}))
    types = [e["type"] for e in events]
    assert types == ["step.sql_running", "status", "step.sql_result", "step.sql_running", "status"]
    first_result = events[2]
    assert first_result["stepId"] == first and first_result["ok"] is True and first_result["rowCount"] == 3
    assert events[3]["label"] == FINAL_LABEL
    tap.finish(SimpleNamespace(kind="answer", rows=[[1]] * 5, columns=["b"], warnings=[]))
    results = [e for e in events if e["type"] == "step.sql_result"]
    assert [(e["stepId"], e["rowCount"]) for e in results] == [(first, 3), (second, 5)]
    assert events[-1]["type"] == "step.check" and events[-1]["targetStepId"] == second
