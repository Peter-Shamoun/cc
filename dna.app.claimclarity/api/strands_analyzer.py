from __future__ import annotations

import logging
import os
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import date, datetime
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError
from typing import Mapping

from analyzer.acknowledgment import Acknowledger
from analyzer.answer import AnalyzerAnswer
from analyzer.b1_commands import B1Run
from analyzer.clarify_gate import ClarifyGate
from analyzer.gold_schema import data_coverage_line
from analyzer.prior_result_gate import PriorResultGate
from analyzer.strands_agent import ANALYZER_TRACE_FILE_ENV, B1Abandoned, CommandHold, RunCancelled, answer_question
from analyzer.tenant_context import TenantContext

log = logging.getLogger(__name__)


def _close_unused_run(opened) -> None:
    if not opened.cancelled() and opened.exception() is None:
        opened.result().tools.session.con.close()

ANALYZER_MODEL_KINDS = ("scripted", "bedrock")
DEFAULT_STRANDS_MODEL_ID = "us.anthropic.claude-haiku-5-5"
DEFAULT_AWS_PROFILE = "apiservice"
PAID_SWITCH_ENV = "CLAIMCLARITY_API_ALLOW_PAID_API"
PAID_SWITCH_VALUE = "i-understand-this-calls-a-paid-model-api"
BEDROCK_MAX_TOKENS = 16000
ANALYZER_EFFORTS = ("low", "medium", "high")
SCRIPTED_MODEL_LABEL = "scripted"
DEFAULT_TIME_ZONE = "America/Los_Angeles"


class AnalyzerConfigurationError(RuntimeError):
    pass


def paid_api_enabled(env: Mapping[str, str] | None = None) -> bool:
    return (os.environ if env is None else env).get(PAID_SWITCH_ENV) == PAID_SWITCH_VALUE


@dataclass
class AnalyzerSettings:
    model_kind: str = field(default_factory=lambda: os.environ.get("CLAIMCLARITY_API_ANALYZER_MODEL", "bedrock"))
    strands_model_id: str = field(default_factory=lambda: os.environ.get("CLAIMCLARITY_STRANDS_MODEL_ID")
                                  or DEFAULT_STRANDS_MODEL_ID)
    aws_profile: str = field(default_factory=lambda: os.environ.get("CLAIMCLARITY_AWS_PROFILE") or DEFAULT_AWS_PROFILE)
    aws_region: str | None = field(default_factory=lambda: os.environ.get("CLAIMCLARITY_AWS_REGION") or None)
    time_zone: str = field(default_factory=lambda: os.environ.get("CLAIMCLARITY_API_TIME_ZONE") or DEFAULT_TIME_ZONE)
    paid_api_allowed: bool = field(default_factory=paid_api_enabled)
    analyzer_effort: str = field(default_factory=lambda: os.environ.get("CLAIMCLARITY_ANALYZER_EFFORT") or "high")

    @property
    def paid(self) -> bool:
        return self.model_kind == "bedrock"

    def check(self, *, signed_in_customer_data: bool) -> None:
        if self.model_kind not in ANALYZER_MODEL_KINDS:
            raise AnalyzerConfigurationError(f"CLAIMCLARITY_API_ANALYZER_MODEL={self.model_kind!r}; expected one of "
                                             f"{', '.join(ANALYZER_MODEL_KINDS)}")
        if self.analyzer_effort not in ANALYZER_EFFORTS:
            raise AnalyzerConfigurationError(f"CLAIMCLARITY_ANALYZER_EFFORT={self.analyzer_effort!r}; expected one of "
                                             f"{', '.join(ANALYZER_EFFORTS)}")
        try:
            ZoneInfo(self.time_zone)
        except (ZoneInfoNotFoundError, ValueError):
            raise AnalyzerConfigurationError(f"CLAIMCLARITY_API_TIME_ZONE={self.time_zone!r} is not an IANA time zone "
                                             "(e.g. America/Los_Angeles)") from None
        if self.model_kind != "bedrock":
            return
        if not self.paid_api_allowed:
            raise AnalyzerConfigurationError(f"CLAIMCLARITY_API_ANALYZER_MODEL=bedrock calls a paid model API: set "
                                             f"{PAID_SWITCH_ENV}={PAID_SWITCH_VALUE}")
        if not self.strands_model_id.strip():
            raise AnalyzerConfigurationError("CLAIMCLARITY_STRANDS_MODEL_ID is empty; e.g. us.anthropic.claude-haiku-5-5")
        if not signed_in_customer_data:
            raise AnalyzerConfigurationError("CLAIMCLARITY_API_ANALYZER_MODEL=bedrock runs on a signed-in customer's lake: start "
                                             "python -m api.server (StartupCustomerAuth). Demo auth's synthetic data does not "
                                             "fit B1's briefing.")


def aws_session(profile: str, region: str | None, session_factory=None):
    if session_factory is None:
        import boto3
        session_factory = boto3.Session
    try:
        session = session_factory(profile_name=profile, region_name=region) if region else \
            session_factory(profile_name=profile)
    except Exception as exc:
        raise AnalyzerConfigurationError(f"AWS profile {profile!r} could not be loaded ({type(exc).__name__}: {exc}). "
                                         f"Configure it (aws configure sso --profile {profile}) or set "
                                         "CLAIMCLARITY_AWS_PROFILE.") from None
    if not session.region_name:
        raise AnalyzerConfigurationError(f"AWS profile {profile!r} has no region: set CLAIMCLARITY_AWS_REGION (e.g. us-east-1) "
                                         f"or `region` in the profile")
    return session


def bedrock_model_factory(settings: AnalyzerSettings, session_factory=None, effort: str | None = None):
    from strands.models import BedrockModel
    from strands.models.model import CacheConfig
    session = aws_session(settings.aws_profile, settings.aws_region, session_factory)
    request_fields = {"output_config": {"effort": effort}} if effort else {}
    if effort and os.environ.get(ANALYZER_TRACE_FILE_ENV):
        request_fields["thinking"] = {"type": "adaptive", "display": "summarized"}
    effort_fields = {"additional_request_fields": request_fields} if request_fields else {}

    def make_model(_scenario=None):
        return BedrockModel(boto_session=session, model_id=settings.strands_model_id, max_tokens=BEDROCK_MAX_TOKENS,
                            cache_config=CacheConfig(strategy="anthropic"), **effort_fields)
    return make_model


class StrandsAnalyzer:
    def __init__(self, settings: AnalyzerSettings, make_model, model_label: str,
                 clarify_gate: ClarifyGate | None = None, acknowledger: Acknowledger | None = None, prior_result_gate: PriorResultGate | None = None):
        self.settings = settings
        self.make_model = make_model
        self.model_label = model_label
        self.clarify_gate = clarify_gate
        self.acknowledger = acknowledger
        self.prior_result_gate = prior_result_gate

    def today(self) -> date:
        return datetime.now(ZoneInfo(self.settings.time_zone)).date()

    def answer(self, question: str, tap, cancelled: threading.Event, opener, scenario: str | None = None,
               history: list[dict] = (), answer_style: str | None = None, previous_answer: str = "") -> AnalyzerAnswer:
        if cancelled.is_set():
            raise RunCancelled()
        tenant = getattr(opener, "tenant_context", None)
        if not isinstance(tenant, TenantContext):
            raise ValueError("trusted customer context is required")
        def open_run() -> B1Run:
            return B1Run(opener, previous_turn=history[-1] if history else None, question=question)

        run_opening = clarify_deciding = acknowledgment = None
        if self.clarify_gate is not None:
            opening = ThreadPoolExecutor(max_workers=2, thread_name_prefix="session-open")
            run_opening = opening.submit(open_run)
            clarify_deciding = opening.submit(self.clarify_gate.try_ask, question, list(history), tenant, tap,
                                              cancelled, self.today(), answer_style)
            opening.shutdown(wait=False)

        def clarified() -> AnalyzerAnswer | None:
            nonlocal acknowledgment
            try:
                scope_or_question = clarify_deciding.result() if clarify_deciding is not None else None
            except BaseException:
                run_opening.add_done_callback(_close_unused_run)
                raise
            if scope_or_question is not None:
                run_opening.add_done_callback(_close_unused_run)
            elif self.acknowledger is not None:
                acknowledgment = self.acknowledger.start(question, list(history), tap, cancelled, tenant)
            return scope_or_question

        try:
            try:
                run = run_opening.result() if run_opening is not None else open_run()
            except Exception:
                scope_or_question = clarified()
                if scope_or_question is not None:
                    return scope_or_question
                raise
            return self._answer(question, tap, cancelled, opener, scenario, history, answer_style, previous_answer,
                                run, clarified)
        finally:
            if acknowledgment is not None:
                acknowledgment.close()

    def _answer(self, question: str, tap, cancelled: threading.Event, opener, scenario: str | None,
                history: list[dict], answer_style: str | None, previous_answer: str, run: B1Run,
                clarified) -> AnalyzerAnswer:
        today = self.today()

        def run_b1(command_hold: CommandHold | None = None) -> AnalyzerAnswer:
            return answer_question(question, opener=opener, model=self.make_model(scenario),
                                   model_label=self.model_label, observer=tap, cancelled=cancelled, today=today,
                                   history=history, run=run, answer_style=answer_style,
                                   previous_answer=previous_answer, command_hold=command_hold)

        if self.clarify_gate is None and self.prior_result_gate is None:
            return clarified() or self._recorded(run_b1(), tap)
        if not self._prepared_for_parallel_start(run):
            answer = clarified() or self._gate_answer(question, history, run, tap, cancelled, answer_style,
                                                      prior_decision=None)
            return answer if answer is not None else self._recorded(run_b1(), tap)
        command_hold = CommandHold()
        workers = ThreadPoolExecutor(max_workers=2, thread_name_prefix="beside-gates")
        prior_decision = (workers.submit(self.prior_result_gate.decide, question, list(history), cancelled,
                                        run.tenant_context)
                          if self._prior_result_gate_applies(history) else None)
        b1_running = workers.submit(run_b1, command_hold)
        workers.shutdown(wait=False)
        b1_running.add_done_callback(lambda finished: self._record_abandoned_b1(finished, command_hold, tap))
        try:
            answer = clarified() or self._gate_answer(question, history, run, tap, cancelled, answer_style,
                                                      prior_decision)
            if answer is not None:
                return answer
            command_hold.release()
        finally:
            command_hold.abandon()
        return self._recorded(b1_running.result(), tap)

    def warm_up(self, opener) -> None:
        if self.clarify_gate is None:
            return
        run = B1Run(opener)
        try:
            self._prepared_for_parallel_start(run)
        finally:
            run.tools.session.con.close()

    def _prepared_for_parallel_start(self, run: B1Run) -> bool:
        milestones = [("start", time.perf_counter())]
        try:
            data_coverage_line(run.tools)
            milestones.append(("coverage", time.perf_counter()))
        except Exception as exc:  # noqa: BLE001
            log.info("gates: not run in parallel: %s", type(exc).__name__)
            return False
        log.info("gates: session prepared in %d ms (%s)", (milestones[-1][1] - milestones[0][1]) * 1000,
                 ", ".join(f"{name} {(at - before) * 1000:.0f} ms"
                           for (_, before), (name, at) in zip(milestones, milestones[1:])))
        return True

    def _gate_answer(self, question: str, history: list[dict], run: B1Run, tap, cancelled: threading.Event,
                     answer_style: str | None, prior_decision) -> AnalyzerAnswer | None:
        if not self._prior_result_gate_applies(history) or answer_style:
            return None
        made = (prior_decision.result() if prior_decision is not None
                else self.prior_result_gate.decide(question, list(history), cancelled, run.tenant_context))
        return self.prior_result_gate.answer_from_decision(made, tap, cancelled, run.tools.audit)

    def _prior_result_gate_applies(self, history: list[dict]) -> bool:
        return self.prior_result_gate is not None and self.prior_result_gate.applies_to(list(history))

    def _recorded(self, answer: AnalyzerAnswer, tap) -> AnalyzerAnswer:
        tap.record_model_usage(self.model_label, answer.usage)
        return answer

    def _record_abandoned_b1(self, finished, command_hold: CommandHold, tap) -> None:
        if not command_hold.abandoned:
            return
        failure = finished.exception()
        if isinstance(failure, B1Abandoned):
            tap.record_model_usage(self.model_label, failure.args[0])
        elif failure is not None:
            log.info("abandoned B1 ended with %s", type(failure).__name__)


def build_analyzer(settings: AnalyzerSettings, *, signed_in_customer_data: bool, scripted_model_factory=None,
                   session_factory=None) -> StrandsAnalyzer:
    settings.check(signed_in_customer_data=signed_in_customer_data)
    if settings.model_kind == "bedrock":
        make_model = bedrock_model_factory(settings, session_factory)
        make_analyzer_model = bedrock_model_factory(settings, session_factory, effort=settings.analyzer_effort)
        return StrandsAnalyzer(settings, make_analyzer_model, settings.strands_model_id,
                               clarify_gate=ClarifyGate(make_model, settings.strands_model_id),
                               acknowledger=Acknowledger(make_model, settings.strands_model_id),
                               prior_result_gate=PriorResultGate(make_model, settings.strands_model_id))
    if scripted_model_factory is None:
        raise AnalyzerConfigurationError("CLAIMCLARITY_API_ANALYZER_MODEL=scripted needs a scripted model factory; the offline "
                                         "demo (python -m demo.api) provides one")
    return StrandsAnalyzer(settings, scripted_model_factory, SCRIPTED_MODEL_LABEL)
