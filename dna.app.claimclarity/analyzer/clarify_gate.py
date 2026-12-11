from __future__ import annotations

import logging
import threading
import time
from datetime import date
from typing import Literal

from pydantic import BaseModel, Field
from strands import Agent

from analyzer.answer import AnalyzerAnswer
from analyzer.b1_commands import continues_previous_answer
from analyzer.prompt_files import fill_prompt, load_prompt
from analyzer.tenant_context import TenantContext
from analyzer.strands_agent import CACHE_POINT, RunCancelled, run_usage
from analyzer.tools import ASK_MAX_QUESTIONS, clarification_request

log = logging.getLogger(__name__)

CLARIFICATION_REPLY_MARKER = "Clarification:"


class GateOption(BaseModel):
    label: str
    description: str
    recommended: bool


class GateQuestion(BaseModel):
    header: str
    question: str
    options: list[GateOption]


class ClarifyDecision(BaseModel):
    scope: Literal["allowed", "other_customer", "unclear"]
    needs_question: bool
    reason: str = Field(description="at most 12 words: what is open, or why nothing is")
    questions: list[GateQuestion] = Field(default_factory=list, max_length=ASK_MAX_QUESTIONS,
                                          description="the questions for the user; [] when needs_question is false")


def gate_system_prompt() -> str:
    return fill_prompt("gates/clarify_gate.md", business_definitions=load_prompt("shared/business_definitions.md")) + "\n"


def gate_user_message(question: str, history: list[dict], today: date, allow_clarification: bool) -> str:
    earlier = "".join(f"- \"{' '.join(str(turn['question']).split())}\"\n" for turn in history) or "- none\n"
    return fill_prompt("gates/clarify_message.md", today=today.isoformat(), earlier=earlier.strip(),
                       allow_clarification=str(allow_clarification).lower(), question=question)


def gate_is_skipped(question: str, history: list[dict], answer_style: str | None) -> str:
    if CLARIFICATION_REPLY_MARKER in question:
        return "a reply to earlier questions"
    if history and continues_previous_answer(question):
        return "continues the previous answer"
    if answer_style:
        return "a regenerate"
    return ""


class ClarifyGate:
    def __init__(self, make_model, model_label: str):
        self.make_model = make_model
        self.model_label = model_label
        self.ask_measurements = True

    def try_ask(self, question: str, history: list[dict], tenant: TenantContext, tap, cancelled: threading.Event,
                today: date, answer_style: str | None = None) -> AnalyzerAnswer | None:
        skipped_because = gate_is_skipped(question, history, answer_style)
        allow_clarification = self.ask_measurements and not skipped_because
        if skipped_because:
            log.info("clarify gate: measurement clarification skipped, %s", skipped_because)
        started = time.perf_counter()
        try:
            gate = Agent(model=self.make_model(), tools=[], callback_handler=None,
                         system_prompt=[{"text": gate_system_prompt()}, CACHE_POINT, tenant.system_block()])
            result = gate(gate_user_message(question, history, today, allow_clarification),
                          structured_output_model=ClarifyDecision, cancel_signal=cancelled)
            tap.record_model_usage(self.model_label, run_usage(result, time.perf_counter() - started))
            if cancelled.is_set():
                raise RunCancelled()
            decision = result.structured_output
            gate_ms = int((time.perf_counter() - started) * 1000)
            if decision is None:
                raise ValueError("no customer scope decision")
            decision = ClarifyDecision.model_validate(decision)
            log.info("clarify gate: customer=%s scope=%s needs_question=%s questions=%d latency_ms=%d",
                     tenant.customer_id, decision.scope, decision.needs_question, len(decision.questions), gate_ms)
            if decision.scope == "other_customer":
                return AnalyzerAnswer(kind="refusal", refused=True, refusal_category="out_of_scope",
                                      text=fill_prompt("shared/tenant_refusal.md", customer_name=tenant.customer_name),
                                      model=self.model_label)
            if decision.scope == "unclear":
                return AnalyzerAnswer(kind="reply",
                                      text=fill_prompt("shared/tenant_unclear.md", customer_name=tenant.customer_name),
                                      model=self.model_label)
            if not decision.needs_question or not allow_clarification:
                return None
        except RunCancelled:
            raise
        except Exception as exc:  # noqa: BLE001
            if cancelled.is_set():
                raise RunCancelled() from None
            log.info("clarify gate: customer=%s scope check failed: %s", tenant.customer_id, type(exc).__name__)
            return AnalyzerAnswer(kind="refusal", refused=True, refusal_category="data_unavailable",
                                  text=fill_prompt("shared/tenant_check_failed.md", customer_name=tenant.customer_name),
                                  model=self.model_label)
        try:
            request = clarification_request({"questions": [item.model_dump() for item in decision.questions]})
        except Exception as exc:  # noqa: BLE001
            log.info("clarify gate: invalid measurement questions: %s", type(exc).__name__)
            return None
        return AnalyzerAnswer(kind="clarification", text=request["text"], questions=request["questions"],
                              model=self.model_label)
