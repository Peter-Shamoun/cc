import threading

from analyzer import acknowledgment
from analyzer.acknowledgment import Acknowledger, RunningAcknowledgment
from analyzer.tenant_context import tenant_for_customer


class RecordingTap:
    def __init__(self):
        self.acknowledgments = []
        self.usage_recorded = 0

    def acknowledgment(self, text, _duration_ms):
        self.acknowledgments.append(text)

    def record_model_usage(self, *_):
        self.usage_recorded += 1


def acknowledger_replying(text: str, monkeypatch, reply_allowed: threading.Event | None = None):
    def agent(**_):
        def call(*_a, **_k):
            if reply_allowed is not None:
                reply_allowed.wait(5)
            return text
        return call
    monkeypatch.setattr(acknowledgment, "Agent", agent)
    monkeypatch.setattr(acknowledgment, "run_usage", lambda *_: {})
    return Acknowledger(make_model=lambda: None, model_label="haiku")


def acknowledged(acknowledger: Acknowledger, tap: RecordingTap, question: str) -> None:
    acknowledger._acknowledge(RunningAcknowledgment(), question, [], tap, threading.Event(), tenant_for_customer("brli"))


def test_a_data_question_is_acknowledged_in_one_line(monkeypatch):
    tap = RecordingTap()
    acknowledged(acknowledger_replying("  Looking into denial rates\nfor Cigna in August ", monkeypatch), tap,
                 "denial rate for Cigna in August?")
    assert tap.acknowledgments == ["Looking into denial rates for Cigna in August"]
    assert tap.usage_recorded == 1


def test_an_empty_reply_shows_nothing_but_its_usage_counts(monkeypatch):
    tap = RecordingTap()
    acknowledged(acknowledger_replying("", monkeypatch), tap, "hello")
    assert tap.acknowledgments == []
    assert tap.usage_recorded == 1


def test_a_reply_longer_than_one_line_is_dropped(monkeypatch):
    tap = RecordingTap()
    acknowledged(acknowledger_replying("word " * 100, monkeypatch), tap, "denials?")
    assert tap.acknowledgments == []


def test_a_reply_after_the_run_closed_is_never_shown(monkeypatch):
    reply_allowed = threading.Event()
    tap = RecordingTap()
    running = acknowledger_replying("Looking into denials", monkeypatch, reply_allowed).start(
        "denials?", [], tap, threading.Event(), tenant_for_customer("brli"))
    running.close()
    reply_allowed.set()
    for thread in threading.enumerate():
        if thread.name == "acknowledgment":
            thread.join(5)
    assert tap.acknowledgments == [] and tap.usage_recorded == 0


def test_a_failed_call_is_dropped_without_raising(monkeypatch):
    def failing_agent(**_):
        raise RuntimeError("throttled")
    monkeypatch.setattr(acknowledgment, "Agent", failing_agent)
    tap = RecordingTap()
    acknowledged(Acknowledger(make_model=lambda: None, model_label="haiku"), tap, "denials?")
    assert tap.acknowledgments == []


def test_the_prompt_sees_the_last_three_earlier_questions_only():
    history = [{"question": f"q{number}"} for number in range(5)]
    message = acknowledgment.acknowledgment_message("and for Cigna?", history)
    assert "q1" not in message and all(f'"q{number}"' in message for number in (2, 3, 4))
