from __future__ import annotations

import asyncio
from collections import deque
import json
import logging
import os
import re
import threading
import time
from dataclasses import dataclass, field
from typing import Callable, Literal, Mapping, Protocol

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, Response, StreamingResponse
from fastapi.exceptions import RequestValidationError
from starlette.exceptions import HTTPException as StarletteHTTPException
from pydantic import BaseModel, ConfigDict, Field, StrictBool

from analyzer.opener import TenantBoundOpener
from analyzer.tenant_context import tenant_for_customer

from api.backends import AuthError, ReasonedEscalationOpener, customer_display_name
from api.contract import CONTRACT_VERSION, schema as contract_schema
from api.ids import new_id
from api.live import Cancelled, LiveTap, masked_escalation_reason
from api.cancel import CancellableOpener
from api.mapping import assistant_message_text, conversation_history, outcome_parts
from api.redact import install_access_log_redaction, install_log_redaction, install_outbound_url_redaction
from api.security import (MAX_BODY_BYTES, SESSION_COOKIE, BodyLimitMiddleware, CsrfMiddleware,
                          ErrorShieldMiddleware, HeadMiddleware, SecurityHeadersMiddleware)
from api.store import DownloadRegistry, InMemoryTranscriptStore, Principal, iso_utc
from api.strands_analyzer import AnalyzerSettings, StrandsAnalyzer, build_analyzer
from api.feedback import MAX_COMMENT, check as check_feedback, record as feedback_record
from api.clarify import legacy_answers, summary as clarify_summary, validate_answers
from api.capabilities import REMOVED_RUN_OPTION_KEYS, capabilities as capabilities_body
from api.export import FORMATS as EXPORT_FORMATS, as_json as export_json, as_markdown as export_markdown, filename as export_filename
from api.sources import sources_for
from api.sql_mask import mask_event, mask_part, policy_from_env as sql_mask_policy_from_env
from api.plot import gate_parts
from api.stream_parts import emit_parts
from api.titles import title_from_parts

log = logging.getLogger("claimclarity.api")
_SAFE_KEY = re.compile(r"[A-Za-z_][A-Za-z0-9_]{0,40}")
NO_STORE = {"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"}


_ID = r"^[A-Za-z0-9][A-Za-z0-9_:.-]{0,127}$"
_SAFE_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_:.-]{0,127}")


class RenameIn(BaseModel):
    model_config = {"extra": "forbid"}
    title: str | None = Field(default=None, max_length=500)
    pinned: StrictBool | None = None
    archived: StrictBool | None = None


class FeedbackIn(BaseModel):
    rating: Literal["up", "down"]
    reasons: list[str] = Field(default_factory=list, max_length=9)
    comment: str | None = Field(default=None, max_length=MAX_COMMENT)


class SearchIn(BaseModel):
    q: str = Field(default="", max_length=200)
    cursor: str | None = Field(default=None, max_length=16)
    archived: Literal["include", "exclude", "only"] = "include"


class ChatMessageIn(BaseModel):
    id: str | None = Field(default=None, pattern=_ID)
    role: str = "user"
    text: str = Field(default="", max_length=8000)
    parentId: str | None = Field(default=None, pattern=_ID)
    editOf: str | None = Field(default=None, pattern=_ID)


class ClarifyAnswerIn(BaseModel):
    questionId: str = Field(pattern=_ID)
    choiceIds: list[str] = Field(default_factory=list, max_length=4)
    otherText: str | None = Field(default=None, max_length=500)
    skipped: bool = False


class ResumeIn(BaseModel):
    clarificationId: str = Field(pattern=_ID)
    choiceIds: list[str] = Field(default_factory=list, max_length=8)
    text: str | None = Field(default=None, max_length=2000)
    answers: list[ClarifyAnswerIn] | None = Field(default=None, max_length=4)


class RegenerateIn(BaseModel):
    messageId: str = Field(pattern=_ID)
    style: Literal["default", "concise", "detailed"] = "default"


IDENTITY_SCOPED_KEYS = frozenset(contract_schema()["$defs"]["IdentityScopedKey"]["enum"])


class ChatRequest(BaseModel):
    model_config = ConfigDict(extra="allow")
    conversationId: str | None = Field(default=None, pattern=_ID)
    messages: list[ChatMessageIn] = Field(default_factory=list)
    options: dict = Field(default_factory=dict)
    resume: ResumeIn | None = None
    regenerate: RegenerateIn | None = None
    scenario: str | None = Field(default=None, max_length=32)


def _safe_filename(name: str) -> str:
    base = re.sub(r"[^A-Za-z0-9._-]+", "_", name or "").strip("._") or "download"
    return base if base.endswith(".csv") else base + ".csv"


@dataclass
class Settings:
    analyzer: AnalyzerSettings = field(default_factory=AnalyzerSettings)
    heartbeat_seconds: float = float(os.environ.get("CLAIMCLARITY_API_HEARTBEAT_SECONDS", "15"))
    resume_seconds: float = 60.0
    disconnect_grace_seconds: float = float(os.environ.get("CLAIMCLARITY_API_DISCONNECT_GRACE_SECONDS", "10"))
    stream_delay_seconds: float = field(default_factory=lambda: float(os.environ.get("CLAIMCLARITY_API_STREAM_DELAY_SECONDS", "0")))
    stream_text_chunk_chars: int = int(os.environ.get("CLAIMCLARITY_API_STREAM_TEXT_CHUNK_CHARS", "24"))
    max_body_bytes: int = int(os.environ.get("CLAIMCLARITY_API_MAX_BODY_BYTES", str(MAX_BODY_BYTES)))
    max_concurrent_runs: int = int(os.environ.get("CLAIMCLARITY_API_MAX_CONCURRENT_RUNS", "3"))
    clarification_ttl_seconds: float = 1800.0
    sql_literal_masking: str = field(default_factory=sql_mask_policy_from_env)


AUDIT_EVENTS_KEPT_IN_MEMORY = 1000


class AuditLog:
    ALLOWED = {"customer", "interrupts", "user", "file_id", "row_count", "conversation_id", "message_id", "parts",
               "queries", "elapsed_ms", "finish", "kind", "reason", "status", "scenario", "steps",
               "pinned", "archived", "rules"}

    def __init__(self):
        self.events: deque[dict] = deque(maxlen=AUDIT_EVENTS_KEPT_IN_MEMORY)
        self._lock = threading.Lock()

    def __call__(self, event: str, **detail):
        record = {"event": event, "at": time.time(), **{k: v for k, v in detail.items() if k in self.ALLOWED}}
        with self._lock:
            self.events.append(record)
        log.info("audit %s", json.dumps(record, default=str))


@dataclass
class _Run:
    message_id: str
    principal: Principal
    events: list = field(default_factory=list)
    done: bool = False
    cancelled: threading.Event = field(default_factory=threading.Event)
    finished_at: float | None = None
    subscribers: set = field(default_factory=set)
    attached: int = 0
    grace: threading.Timer | None = None
    conversation_id: str | None = None
    discarded: threading.Event = field(default_factory=threading.Event)

    def notify(self):
        for loop, ev in list(self.subscribers):
            try:
                loop.call_soon_threadsafe(ev.set)
            except RuntimeError:
                self.subscribers.discard((loop, ev))


def _token(request: Request) -> str:
    header = request.headers.get("authorization", "")
    if header.lower().startswith("bearer "):
        return header[7:].strip()
    return request.cookies.get(SESSION_COOKIE, "")


class ScenarioHooks(Protocol):
    def fault_response(self, request_headers: Mapping[str, str]) -> JSONResponse | None:
        ...

    def scenario_for(self, question: str, requested_scenario: str | None) -> str | None:
        ...

    def stop_when(self, scenario: str | None) -> Callable[[dict], bool] | None:
        ...

    def keeps_artifact_versions(self, scenario: str | None) -> bool:
        ...

    def keeps_spec_only_charts(self) -> bool:
        ...

    def shape_parts(self, scenario: str | None, parts: list[dict], *, answer, opener, principal, downloads,
                    elapsed_ms: int, stored_messages: list[dict], parent_id: str | None, user_message_id: str,
                    regenerate_style: str | None) -> list[dict]:
        ...


def create_app(auth, settings: Settings | None = None, store=None, analyzer: StrandsAnalyzer | None = None,
               hooks: ScenarioHooks | None = None) -> FastAPI:
    settings = settings or Settings()
    analyzer = analyzer or build_analyzer(settings.analyzer, signed_in_customer_data=auth.mode != "demo")
    audit = AuditLog()
    store = store or InMemoryTranscriptStore(audit=audit)
    downloads = DownloadRegistry()
    runs: dict[str, _Run] = {}
    runs_registration_lock = threading.Lock()
    purge_lock = threading.Lock()

    app = FastAPI(title="ClaimClarity chat API", version="0.1.0", docs_url=None, redoc_url=None, openapi_url=None)
    app.state.analyzer = analyzer
    install_log_redaction()
    install_outbound_url_redaction()
    app.add_middleware(HeadMiddleware)
    app.add_middleware(BodyLimitMiddleware, max_bytes=settings.max_body_bytes)
    app.add_middleware(CsrfMiddleware)
    app.add_middleware(ErrorShieldMiddleware)
    app.add_middleware(SecurityHeadersMiddleware)
    app.state.audit, app.state.store, app.state.downloads, app.state.runs = audit, store, downloads, runs
    app.state.settings, app.state.auth = settings, auth

    def authed(request: Request, request_id: str):
        return auth.authenticate(_token(request), request_id)

    @app.exception_handler(StarletteHTTPException)
    async def http_error(_request: Request, exc: StarletteHTTPException):
        code = {404: "not_found", 405: "method_not_allowed"}.get(exc.status_code, f"http_{exc.status_code}")
        message = {404: "Not found.", 405: "Method not allowed."}.get(exc.status_code, "Request failed.")
        return JSONResponse({"error": {"code": code, "message": message}}, exc.status_code,
                            headers={**NO_STORE, **(exc.headers or {})})

    @app.exception_handler(AuthError)
    async def auth_error(_request: Request, _exc: AuthError):
        return unauthorized()

    @app.exception_handler(RequestValidationError)
    async def validation_error(_request: Request, exc: RequestValidationError):
        fields = sorted({".".join(str(p) if isinstance(p, int) or _SAFE_KEY.fullmatch(str(p)) else "*"
                                  for p in e.get("loc", ())[1:]) for e in exc.errors()})[:10]
        msg = "Invalid request" + (f": {', '.join(f for f in fields if f)}." if any(fields) else ".")
        return error_json("validation", msg, 422)

    def forget(principal, conversation_id: str | None) -> None:
        for run in list(runs.values()):
            if run.principal == principal and (conversation_id is None or run.conversation_id == conversation_id):
                run.discarded.set()
                run.cancelled.set()
        for key, pending in list(clarifications.items()):
            if pending["principal"] == principal and (conversation_id is None
                                                      or pending["conversation_id"] == conversation_id):
                clarifications.pop(key, None)
        downloads.revoke(principal, conversation_id)

    def unauthorized():
        return JSONResponse({"error": {"code": "auth_expired", "message": "Sign in again."}}, 401, headers=NO_STORE)

    def gc_runs():
        now = time.time()
        for key in [k for k, r in list(runs.items()) if r.finished_at and (
                r.discarded.is_set() or now - r.finished_at > settings.resume_seconds)]:
            runs.pop(key, None)

    @app.get("/api/health")
    def health():
        return JSONResponse({"status": "ok", "mode": auth.mode, "analyzer": "strands",
                             "model": analyzer.model_label, "paidApis": analyzer.settings.paid}, headers=NO_STORE)

    @app.get("/api/capabilities")
    def capabilities():
        """What this server offers (no user data, so no sign-in needed). No strategy/model choice (1.24.0)."""
        return JSONResponse(capabilities_body(CONTRACT_VERSION, demo=hooks is not None,
                                              sql_literal_masking=settings.sql_literal_masking), headers=NO_STORE)

    @app.post("/api/auth/sign-out")
    def sign_out(request: Request):
        """Ends the session everywhere it can. Server side: ``auth.sign_out(token)`` (best effort, any token, even
        expired). Browser side, always: ``Clear-Site-Data: "cache", "storage"`` wipes the HTTP cache, localStorage,
        sessionStorage, IndexedDB, Cache Storage and service workers for this origin, and ``claimclarity_session`` is expired
        explicitly (not ``"cookies"``, which would clear every cookie on the registrable domain). CSRF-protected like
        every cookie-borne write, so a third-party page can't sign the user out. 204, no body."""
        token = _token(request)
        principal = None
        if token:
            try:
                principal = authed(request, new_id("r")).principal
            except AuthError:
                pass
            try:
                revoke = getattr(auth, "sign_out", None)
                if revoke:
                    revoke(token)
            except Exception as exc:  # noqa: BLE001 - sign-out must always clear the browser
                log.warning("sign_out revoke failed: %s", type(exc).__name__)
        if principal is not None:
            with purge_lock:
                forget(principal, None)
            audit("signed_out", customer=principal.customer, user=principal.user)
        resp = Response(status_code=204, headers={**NO_STORE, "Clear-Site-Data": '"cache", "storage"'})
        for path in ("/api", "/"):
            resp.delete_cookie(SESSION_COOKIE, path=path, secure=True, httponly=True, samesite="strict")
        return resp

    @app.get("/api/contract")
    def contract():
        return JSONResponse({"version": CONTRACT_VERSION, "schema": contract_schema()}, headers=NO_STORE)

    clarifications: dict[str, dict] = {}
    app.state.clarifications = clarifications

    def error_json(code: str, message: str, status: int, legacy_code: str | None = None):
        error = {"code": code, "message": message, **({"legacyCode": legacy_code} if legacy_code else {})}
        return JSONResponse({"error": error}, status, headers=NO_STORE)

    @app.post("/api/chat")
    def chat(body: ChatRequest, request: Request):
        """A plain ``def``: FastAPI runs it on the thread pool. The stream itself is async (``_stream``)."""
        runs_reserved_by_this_request: list[_Run] = []
        try:
            return start_chat(body, request, runs_reserved_by_this_request)
        finally:
            for reserved_run in runs_reserved_by_this_request:
                runs.pop(reserved_run.message_id, None)

    def start_chat(body: ChatRequest, request: Request, runs_reserved_by_this_request: list):
        gc_runs()
        last_event = request.headers.get("last-event-id")
        if last_event and ":" in last_event:
            mid, _, seq = last_event.rpartition(":")
            run = runs.get(mid)
            ctx = authed(request, new_id("r"))
            after = _last_event_sequence_number(seq)
            if run is None or run.principal != ctx.principal:
                return error_json("stream_gone", "Nothing to resume.", 404)
            return _stream(run, after, request)
        if any(key in body.options for key in REMOVED_RUN_OPTION_KEYS):
            return error_json("validation", "This server runs one analyzer configuration; options.strategy and "
                                            "options.model are not accepted.", 422)
        scoped = sorted(IDENTITY_SCOPED_KEYS & (set(body.model_extra or {}) | set(body.options)))
        if scoped:
            return error_json("validation", "The data you can query comes from your sign-in; a request can't choose it.", 422)
        users = [m for m in body.messages if m.role == "user" and m.text.strip()]
        if not users and not body.regenerate:
            return error_json("validation", "Send a question.", 422)
        message_id = new_id("m_")
        ctx = authed(request, message_id[-8:])
        conversation_id = body.conversationId or new_id("c_")
        if not _SAFE_ID.fullmatch(conversation_id) or store.owned_by_other(ctx.principal, conversation_id):
            return error_json("access_denied", "Not found.", 404)
        if hooks is not None and (fault := hooks.fault_response(request.headers)) is not None:
            return fault
        with runs_registration_lock:
            active = sum(1 for r in list(runs.values()) if r.principal == ctx.principal and not r.done)
            if active >= settings.max_concurrent_runs:
                audit("chat_rate_limited", customer=ctx.principal.customer, user=ctx.principal.user,
                      reason="concurrent_runs")
                return JSONResponse(
                    {"error": {"code": "rate_limited",
                               "message": "Too many answers in progress. Wait for one to finish."}},
                    429,
                    headers={**NO_STORE, "Retry-After": "3"},
                )
            run = _Run(message_id, ctx.principal, conversation_id=conversation_id)
            runs[message_id] = run
            runs_reserved_by_this_request.append(run)
        start_extra: dict = {}
        scenario_hint = body.scenario if hooks is not None else None
        previous_answer = ""
        if body.regenerate:
            conv = store.get_conversation(ctx.principal, conversation_id) if body.conversationId else None
            msgs = (conv or {}).get("messages", [])
            target = next((m for m in msgs if m.get("id") == body.regenerate.messageId and m.get("role") == "assistant"), None)
            parent = next((m for m in msgs if target and m.get("id") == target.get("parentId")), None)
            if parent is None:
                return error_json("not_found", "Nothing to regenerate.", 404, legacy_code="validation")
            question = parent.get("analyzerQuestion") or parent["text"]
            user_msg = parent
            start_extra["regenerateOf"] = body.regenerate.messageId
            if body.regenerate.style != "default":
                start_extra["regenerateStyle"] = body.regenerate.style
                previous_answer = assistant_message_text(target)
            scenario_hint = scenario_hint or parent.get("scenario")
        else:
            reply = users[-1].text.strip()
            question = reply
            edited = None
            if users[-1].editOf:
                conv = store.get_conversation(ctx.principal, conversation_id) if body.conversationId else None
                edited = next((m for m in (conv or {}).get("messages", [])
                               if m.get("id") == users[-1].editOf and m.get("role") == "user"), None)
                if edited is None:
                    return error_json("not_found", "Nothing to edit.", 404, legacy_code="validation")
                start_extra["editOf"] = edited["id"]
            if body.resume:
                now = time.time()
                for key in [k for k, v in clarifications.items() if v["expires"] < now]:
                    del clarifications[key]
                pending = clarifications.get(body.resume.clarificationId)
                if pending is None or pending["principal"] != ctx.principal or pending["conversation_id"] != conversation_id:
                    return error_json("clarification_expired", "That question has expired; send it as a new question.", 409)
                questions = pending["questions"]
                if body.resume.answers is not None:
                    answers = [a.model_dump(exclude_none=True) for a in body.resume.answers]
                    problem = validate_answers(questions, answers) if questions else \
                        "This question has no parts to answer; send choiceIds or text."
                    if problem:
                        return error_json("validation", problem, 422)
                elif questions:
                    answers = legacy_answers(questions, body.resume.choiceIds, body.resume.text or reply)
                del clarifications[body.resume.clarificationId]
                if questions:
                    answer_text = clarify_summary(questions, answers)
                else:
                    labels = [c["label"] for c in pending["choices"] if c["id"] in set(body.resume.choiceIds)]
                    answer_text = "; ".join(labels) or (body.resume.text or reply)
                question = f"{pending['question']}\nClarification: {answer_text}"
                start_extra["resumeOf"] = {"clarificationId": body.resume.clarificationId,
                                           "messageId": pending["message_id"]}
                scenario_hint = scenario_hint or pending.get("scenario")
            user_msg = {"id": users[-1].id or new_id("m_"), "role": "user", "text": reply,
                        "createdAt": iso_utc(time.time())}
            if users[-1].parentId:
                user_msg["parentId"] = users[-1].parentId
            if edited is not None:
                user_msg["editOf"] = edited["id"]
                user_msg.pop("parentId", None)
                if edited.get("parentId"):
                    user_msg["parentId"] = edited["parentId"]
            if question != reply:
                user_msg["analyzerQuestion"] = question
            store.append_message(ctx.principal, conversation_id, user_msg)
        scenario = hooks.scenario_for(question, scenario_hint) if hooks is not None else None
        if scenario and "scenario" not in user_msg:
            user_msg["scenario"] = scenario
        history: list[dict] = []
        stored_messages: list[dict] = []
        if body.conversationId:
            stored_messages = (store.get_conversation(ctx.principal, conversation_id) or {}).get("messages", [])
            history = conversation_history(stored_messages, user_msg.get("parentId"), user_msg.get("id"))
        started = time.perf_counter()
        sql_policy = settings.sql_literal_masking
        marks: dict = {}
        persisted_steps: list = []
        reasoning: dict = {}

        press_stop_on = hooks.stop_when(scenario) if hooks is not None else None

        def emit(payload: dict):
            payload = mask_event(payload, sql_policy)
            seq = len(run.events)
            event = {**payload, "seq": seq}
            if "first_event" not in marks:
                marks["first_event"] = int((time.perf_counter() - started) * 1000)
            t = event["type"]
            if t.startswith("step.") or t == "escalation":
                persisted_steps.append(event)
            elif t == "reasoning.delta":
                reasoning.setdefault(event["partId"], {"type": "reasoning", "id": event["partId"], "summary": ""})
                reasoning[event["partId"]]["summary"] += event["delta"]
            elif t == "reasoning.end" and event["partId"] in reasoning:
                reasoning[event["partId"]]["durationMs"] = event["durationMs"]
            elif t == "text.delta" and "first_token" not in marks:
                marks["first_token"] = int((time.perf_counter() - started) * 1000)
            run.events.append((seq, event))
            if press_stop_on is not None and not run.cancelled.is_set() and press_stop_on(event):
                run.cancelled.set()
            run.notify()

        def work():
            parts: list[dict] = []
            finish = "stop"
            emit({"type": "message.start", "messageId": message_id, "conversationId": conversation_id,
                  "contractVersion": CONTRACT_VERSION, "model": analyzer.model_label,
                  "parentId": user_msg["id"], **start_extra})
            emit({"type": "status", "label": "Thinking"})
            tap = None
            answer = None
            opener = CancellableOpener(ctx.opener, run.cancelled).start()

            def audit_data_escalation(reason: str):
                audit("data_escalation", customer=ctx.principal.customer, user=ctx.principal.user,
                      conversation_id=conversation_id, message_id=message_id,
                      reason=masked_escalation_reason(reason))

            try:
                tenant = ctx.tenant_context or tenant_for_customer(ctx.principal.customer)
                if tenant.customer_id != ctx.principal.customer:
                    raise PermissionError("analyst identity does not belong to the authenticated customer")
                session_opener = TenantBoundOpener(
                    ReasonedEscalationOpener(opener, on_escalation_granted=audit_data_escalation), tenant)
                tap = LiveTap(emit, cancelled=run.cancelled, started=started)
                answer = analyzer.answer(question, tap, run.cancelled, session_opener, scenario, history,
                                         start_extra.get("regenerateStyle"), previous_answer)
                tap.finish(answer)
                elapsed = int((time.perf_counter() - started) * 1000)
                parts, finish = outcome_parts(answer, ctx.principal, downloads.scoped(conversation_id), elapsed_ms=elapsed, question=question,
                                              ask_args=tap.ask_args, refuse_args=tap.refuse_args)
                if hooks is not None and finish == "stop":
                    parts = hooks.shape_parts(scenario, parts, answer=answer, opener=opener, principal=ctx.principal,
                                              downloads=downloads.scoped(conversation_id), elapsed_ms=elapsed,
                                              stored_messages=stored_messages, parent_id=user_msg.get("parentId"),
                                              user_message_id=user_msg.get("id"),
                                              regenerate_style=start_extra.get("regenerateStyle"))
            except Cancelled:
                finish = "aborted"
                if tap is not None:
                    tap.abort()
            except Exception as exc:  # noqa: BLE001 - never echo internals or data to the client or log
                log.warning("chat failed: %s", type(exc).__name__)
                if tap is not None:
                    tap.finish(None)
                parts = [{"type": "error", "id": new_id("p_"), "code": "internal", "title": "Something went wrong",
                          "message": "The analysis failed. Try again.", "retryable": True}]
                finish = "error"
            opener.stop()
            if run.cancelled.is_set():
                finish = "aborted"
            if tap is not None:
                tap.enter("render")
            emit({"type": "status", "label": "Writing answer" if finish == "stop" else None})
            def remember_clarification(part: dict):
                if part["type"] == "clarification" and not run.discarded.is_set():
                    clarifications[part["clarificationId"]] = {
                        "principal": ctx.principal, "conversation_id": conversation_id, "question": question,
                        "message_id": message_id, "choices": part.get("choices", []), "scenario": scenario,
                        "questions": part.get("questions", []),
                        "expires": time.time() + settings.clarification_ttl_seconds}

            parts = [mask_part(p, sql_policy) for p in parts]
            parts, dropped = gate_parts(parts, keep_spec_only_charts=hooks is not None and hooks.keeps_spec_only_charts())
            for rules in dropped:
                audit("chart_dropped", customer=ctx.principal.customer, user=ctx.principal.user,
                      message_id=message_id, rules=",".join(rules))
            if not emit_parts(parts, emit, cancelled=run.cancelled, delay=settings.stream_delay_seconds,
                              text_chunk_chars=settings.stream_text_chunk_chars, on_part=remember_clarification):
                finish = "aborted"
            elapsed = int((time.perf_counter() - started) * 1000)
            emit({"type": "status", "label": None})
            usage = (tap.usage(elapsed, marks.get("first_event"), marks.get("first_token")) if tap is not None
                     else {"queries": 0, "elapsedMs": elapsed})
            end = {"type": "message.end", "messageId": message_id, "finishReason": finish, "usage": usage}
            sources = sources_for(parts, persisted_steps) if finish != "aborted" else []
            if sources:
                end["sources"] = sources
            title = title_from_parts(parts) if finish == "stop" else None
            if title and conversation_id:
                try:
                    if store.auto_title(ctx.principal, conversation_id, title):
                        end["conversationTitle"] = title
                except Exception as exc:  # noqa: BLE001 - a title must never break the stream
                    log.warning("auto title failed: %s", type(exc).__name__)
            emit(end)
            kept = list(reasoning.values()) + parts if finish != "aborted" else []
            record = {"id": message_id, "role": "assistant", "parts": kept, "createdAt": iso_utc(time.time()),
                      "parentId": user_msg["id"], "finishReason": finish, "usage": usage,
                      "steps": persisted_steps if finish != "aborted" else []}
            if sources:
                record["sources"] = sources
            if start_extra.get("regenerateOf"):
                record["regenerateOf"] = start_extra["regenerateOf"]
            if start_extra.get("regenerateStyle"):
                record["regenerateStyle"] = start_extra["regenerateStyle"]
            try:
                with purge_lock:
                    if not run.discarded.is_set():
                        store.append_message(ctx.principal, conversation_id, record, create_if_missing=False)
            except Exception as exc:  # noqa: BLE001 - a history write must not hang the stream
                log.warning("transcript append failed: %s", type(exc).__name__)
            audit("chat_message", customer=ctx.principal.customer, user=ctx.principal.user,
                  conversation_id=conversation_id, message_id=message_id, parts=len(parts), queries=usage["queries"],
                  elapsed_ms=elapsed, finish=finish, scenario=scenario, steps=len(persisted_steps),
                  **({"interrupts": opener.interrupts} if opener.interrupts else {}))
            run.finished_at = time.time()
            run.done = True
            run.notify()

        threading.Thread(target=work, name=f"chat-{message_id}", daemon=True).start()
        runs_reserved_by_this_request.clear()

        return _stream(run, -1, request)

    def _detach(run: _Run):
        run.attached -= 1
        if run.attached > 0 or run.done:
            return
        if settings.disconnect_grace_seconds <= 0:
            run.cancelled.set()
            return

        def expire():
            run.grace = None
            if run.attached == 0 and not run.done:
                run.cancelled.set()
        if run.grace is None:
            run.grace = threading.Timer(settings.disconnect_grace_seconds, expire)
            run.grace.daemon = True
            run.grace.start()

    def _stream(run: _Run, after: int, request: Request):
        async def gen():
            wake = asyncio.Event()
            sub = (asyncio.get_running_loop(), wake)
            run.subscribers.add(sub)
            run.attached += 1
            if run.grace is not None:
                run.grace.cancel()
                run.grace = None
            sent = after
            try:
                while True:
                    wake.clear()
                    for seq, payload in run.events[sent + 1:]:
                        yield _sse(f"{run.message_id}:{seq}", payload)
                        sent = seq
                    if run.done and sent >= len(run.events) - 1:
                        return
                    try:
                        await asyncio.wait_for(wake.wait(), timeout=settings.heartbeat_seconds)
                    except asyncio.TimeoutError:
                        if await request.is_disconnected():
                            return
                        yield _sse(None, {"type": "heartbeat", "at": iso_utc(time.time())})
            finally:
                run.subscribers.discard(sub)
                _detach(run)

        return StreamingResponse(gen(), media_type="text/event-stream",
                                 headers={**NO_STORE, "X-Accel-Buffering": "no"})

    @app.get("/api/chat/{message_id}/stream")
    def resume_stream(message_id: str, request: Request):
        """EventSource-friendly resume: replays events after ``Last-Event-ID`` (or all), then follows live."""
        gc_runs()
        ctx = authed(request, new_id("r"))
        run = runs.get(message_id)
        last_event = request.headers.get("last-event-id") or ""
        mid, _, seq = last_event.rpartition(":")
        after = _last_event_sequence_number(seq) if mid == message_id else -1
        if run is None or run.principal != ctx.principal:
            return error_json("stream_gone", "Nothing to resume.", 404)
        return _stream(run, after, request)

    @app.post("/api/chat/{message_id}/stop")
    def stop(message_id: str, request: Request):
        ctx = authed(request, new_id("r"))
        run = runs.get(message_id)
        if run is None or run.principal != ctx.principal:
            return JSONResponse({"stopped": False, "error": {"code": "not_found", "message": "Nothing to stop."}}, 404,
                                headers=NO_STORE)
        run.cancelled.set()
        return JSONResponse({"stopped": True}, headers=NO_STORE)

    @app.get("/api/download/{download_id}")
    def download(download_id: str, request: Request):
        ctx = authed(request, new_id("r"))
        item = downloads.get(ctx.principal, download_id)
        if item is None:
            audit("download_denied", customer=ctx.principal.customer, user=ctx.principal.user, file_id=download_id)
            return JSONResponse({"error": {"code": "access_denied", "message": "Not found or expired."}}, 404,
                                headers=NO_STORE)
        data = item.csv_bytes()
        audit("download", customer=ctx.principal.customer, user=ctx.principal.user, file_id=item.id,
              row_count=len(item.rows))
        return Response(data, media_type="text/csv; charset=utf-8", headers={
            **NO_STORE, "Content-Disposition": f'attachment; filename="{_safe_filename(item.name)}"'})

    def not_found():
        return JSONResponse({"error": {"code": "not_found", "message": "Not found."}}, 404, headers=NO_STORE)

    @app.get("/api/me")
    def signed_in_identity(request: Request):
        """1.25.0: who is signed in and the one customer this session reads (SignedInIdentity), for display."""
        ctx = authed(request, new_id("r"))
        customer = ctx.principal.customer
        return JSONResponse({"customer": {"id": customer, "name": customer_display_name(customer)},
                             "user": {"email": ctx.email, "role": ctx.role}}, headers=NO_STORE)

    @app.get("/api/conversations")
    def conversations(request: Request, cursor: str | None = None,
                      archived: Literal["include", "exclude", "only"] = "include"):
        ctx = authed(request, new_id("r"))
        return JSONResponse(store.list_conversations(ctx.principal, cursor, archived=archived), headers=NO_STORE)

    @app.post("/api/conversations/search")
    def search_conversations(body: SearchIn, request: Request):
        """POST, not GET: the search text can be PHI and must never sit in a URL (contract section 10)."""
        ctx = authed(request, new_id("r"))
        query = body.q.strip()
        if not query:
            return JSONResponse({"items": []}, headers=NO_STORE)
        return JSONResponse(store.list_conversations(ctx.principal, body.cursor, query, archived=body.archived),
                            headers=NO_STORE)

    @app.get("/api/conversations/{conversation_id}")
    def conversation(conversation_id: str, request: Request):
        ctx = authed(request, new_id("r"))
        conv = store.get_conversation(ctx.principal, conversation_id)
        if conv is None:
            return not_found()
        return JSONResponse(conv, headers=NO_STORE)

    @app.patch("/api/conversations/{conversation_id}")
    def update_conversation(conversation_id: str, body: RenameIn, request: Request):
        ctx = authed(request, new_id("r"))
        if body.title is None and body.pinned is None and body.archived is None:
            return error_json("validation", "Send title, pinned or archived.", 422)
        if body.pinned and body.archived:
            return error_json("validation", "A chat can't be pinned and archived at once.", 422)
        try:
            out = store.update_conversation(ctx.principal, conversation_id, title=body.title, pinned=body.pinned,
                                            archived=body.archived)
        except ValueError:
            return JSONResponse({"error": {"code": "invalid_title", "message": "Use a single line of text."}}, 422,
                                headers=NO_STORE)
        if out is None:
            return not_found()
        if body.title is not None:
            audit("conversation_renamed", customer=ctx.principal.customer, user=ctx.principal.user,
                  conversation_id=conversation_id)
        if body.pinned is not None or body.archived is not None:
            audit("conversation_flags", customer=ctx.principal.customer, user=ctx.principal.user,
                  conversation_id=conversation_id, pinned=out["pinned"], archived=out["archived"])
        return JSONResponse(out, headers=NO_STORE)

    @app.get("/api/conversations/{conversation_id}/export")
    def export_conversation(conversation_id: str, request: Request, format: str = "markdown"):
        """Download the conversation as Markdown or JSON (contract 1.8.0, §15). Your own transcript only."""
        ctx = authed(request, new_id("r"))
        if format not in EXPORT_FORMATS:
            return error_json("validation", "Use format=markdown or format=json.", 422)
        conv = store.get_conversation(ctx.principal, conversation_id) if _SAFE_ID.fullmatch(conversation_id) else None
        if conv is None:
            return not_found()
        now = iso_utc(time.time())
        if format == "json":
            body = json.dumps(export_json(conv, CONTRACT_VERSION, now), ensure_ascii=False, default=str)
        else:
            body = export_markdown(conv, now)
        audit("conversation_exported", customer=ctx.principal.customer, user=ctx.principal.user,
              conversation_id=conversation_id, kind=format)
        mime = EXPORT_FORMATS[format][0]
        return Response(body.encode(), media_type=mime, headers={
            **NO_STORE, "Content-Disposition": f'attachment; filename="{export_filename(format)}"'})

    @app.put("/api/conversations/{conversation_id}/messages/{message_id}/feedback")
    def put_feedback(conversation_id: str, message_id: str, body: FeedbackIn, request: Request):
        """Thumbs up/down on an assistant answer (contract 1.7.0, §13). Replaces any earlier feedback."""
        return _feedback(conversation_id, message_id, body, request)

    @app.delete("/api/conversations/{conversation_id}/messages/{message_id}/feedback")
    def delete_feedback(conversation_id: str, message_id: str, request: Request):
        return _feedback(conversation_id, message_id, None, request)

    def _feedback(conversation_id: str, message_id: str, body: FeedbackIn | None, request: Request):
        ctx = authed(request, new_id("r"))
        if not (_SAFE_ID.fullmatch(conversation_id) and _SAFE_ID.fullmatch(message_id)):
            return not_found()
        record = None
        if body is not None:
            problem = check_feedback(body.rating, body.reasons)
            if problem:
                return error_json("validation", problem, 422)
            record = feedback_record(body.rating, body.reasons, body.comment)
        result = store.set_feedback(ctx.principal, conversation_id, message_id, record)
        if result == "missing":
            return not_found()
        if result == "not_assistant":
            return error_json("validation", "Feedback is for answers, not questions.", 422)
        audit("answer_feedback", customer=ctx.principal.customer, user=ctx.principal.user,
              conversation_id=conversation_id, message_id=message_id,
              kind=record["rating"] if record else "cleared", reason=",".join(record["reasons"]) if record else "")
        if record is None:
            return JSONResponse({"cleared": True}, headers=NO_STORE)
        return JSONResponse({"messageId": message_id, **record}, headers=NO_STORE)

    @app.delete("/api/conversations/{conversation_id}")
    def delete_conversation(conversation_id: str, request: Request):
        ctx = authed(request, new_id("r"))
        with purge_lock:
            forget(ctx.principal, conversation_id)
            ok = store.delete_conversation(ctx.principal, conversation_id)
        if not ok:
            return JSONResponse({"deleted": False, "error": {"code": "not_found", "message": "Not found."}}, 404,
                                headers=NO_STORE)
        return JSONResponse({"deleted": ok}, headers=NO_STORE)

    install_access_log_redaction(app.routes)
    return app


MAX_LAST_EVENT_SEQUENCE_DIGITS = 18


def _last_event_sequence_number(text: str) -> int:
    if text.isascii() and text.isdigit() and len(text) <= MAX_LAST_EVENT_SEQUENCE_DIGITS:
        return int(text)
    return -1


def _sse(event_id: str | None, payload: dict) -> str:
    head = f"id: {event_id}\n" if event_id else ""
    return f"{head}data: {json.dumps(payload, default=str, separators=(',', ':'))}\n\n"
