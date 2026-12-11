import threading
from datetime import date
from types import SimpleNamespace

from analyzer import clarify_gate
from analyzer.clarify_gate import ClarifyDecision, ClarifyGate, GateOption, GateQuestion
from analyzer.tenant_context import tenant_for_customer

MEASURE_QUESTION = GateQuestion(header="Measure", question="Better on which measure?", options=[
    GateOption(label="Paid dollars", description="Total paid by payment month", recommended=False),
    GateOption(label="Denial rate", description="Denied share of remitted claims", recommended=True)])


class RecordingTap:
    def record_model_usage(self, *_):
        pass


def gate_deciding(decision: ClarifyDecision, monkeypatch):
    calls = []
    monkeypatch.setattr(clarify_gate, "run_usage", lambda *_: {})

    def agent(**_):
        def call(*_a, **_k):
            calls.append(1)
            return SimpleNamespace(structured_output=decision)
        return call
    monkeypatch.setattr(clarify_gate, "Agent", agent)
    return ClarifyGate(make_model=lambda: None, model_label="haiku"), calls


def ask(gate: ClarifyGate, question: str, continues_previous_answer: bool = False, answer_style: str | None = None):
    history = [{"question": "earlier question"}] if continues_previous_answer else []
    return gate.try_ask(question, history, tenant_for_customer("brli"), RecordingTap(), threading.Event(),
                        date(2026, 10, 28), answer_style)


def test_a_question_that_needs_the_user_gets_the_gates_questions_recommended_first(monkeypatch):
    gate, _ = gate_deciding(ClarifyDecision(scope="allowed", needs_question=True, reason="no measure", questions=[MEASURE_QUESTION]),
                            monkeypatch)
    answer = ask(gate, "are we doing better?")
    assert answer.kind == "clarification" and answer.text == "Better on which measure?"
    assert [option["label"] for option in answer.questions[0]["options"]] == ["Denial rate (Recommended)",
                                                                              "Paid dollars"]


def test_a_settled_question_continues_to_b1(monkeypatch):
    gate, _ = gate_deciding(ClarifyDecision(scope="allowed", needs_question=False, reason="names the measure"), monkeypatch)
    assert ask(gate, "top 10 denial reason codes") is None


def test_questions_that_break_the_ask_contract_continue_instead_of_failing(monkeypatch):
    no_recommended = GateQuestion(header="Measure", question="Which?", options=[
        GateOption(label="A", description="a", recommended=False),
        GateOption(label="B", description="b", recommended=False)])
    gate, _ = gate_deciding(ClarifyDecision(scope="allowed", needs_question=True, reason="open", questions=[no_recommended]),
                            monkeypatch)
    assert ask(gate, "are we doing better?") is None


def test_replies_follow_ups_and_regenerates_skip_measurement_questions_but_still_check_scope(monkeypatch):
    gate, calls = gate_deciding(ClarifyDecision(scope="allowed", needs_question=True, reason="open", questions=[MEASURE_QUESTION]),
                                monkeypatch)
    assert ask(gate, "are we doing better?\nClarification: Measure: Denial rate") is None
    assert ask(gate, "just for Aetna", continues_previous_answer=True) is None
    assert ask(gate, "are we doing better?", answer_style="concise") is None
    assert calls == [1, 1, 1]
