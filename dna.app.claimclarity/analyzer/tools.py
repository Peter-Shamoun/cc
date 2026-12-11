from __future__ import annotations

import difflib
import os
import re
import threading
import time
from contextlib import contextmanager
from datetime import date, datetime
from decimal import Decimal
from typing import Any, Callable

from analyzer.result_cache import cached_result, result_key, store_result
from analyzer.sql_guard import (check_plan_cost, explain_statement, guard, guard_count, has_date_predicate,
                                 relations_read)

from analyzer import name_literals as name_literal_checks
from analyzer.config import AnalyzerConfig
from analyzer.opener import SessionOpener

from jobs.build_gold import GOLD_TABLES

PHI_COLUMN_NAMES = frozenset({
    "name_last_or_org", "name_first", "name_middle", "name_prefix", "name_suffix",
    "dmg_birth_date", "dmg_gender", "addr_line1", "addr_line2", "city", "postal_code",
    "id_value", "member_id", "subscriber_id", "patient_name", "ssn",
    "bpr07_sender_dfi_id", "bpr09_sender_account", "bpr13_receiver_dfi_id", "bpr15_receiver_account",
    "raw_text", "elements", "pat06_death_date", "pat08_weight", "original_filename",
})
_PHI_NAME = re.compile(
    r"(ssn|birth|dob|address|member_id|subscriber_id|patient_name|account_number|name_first|name_last)",
    re.IGNORECASE)
_RELATION = re.compile(r"^(gold|lossless)\.([A-Za-z_][A-Za-z0-9_]*)$")
MAX_TOTAL_QUERY_SECONDS_PER_SESSION = float(os.environ.get("CLAIMCLARITY_QUERY_SECONDS_PER_QUESTION", "60"))
LOOKUP_MATCHES_SHOWN = 10
CONCURRENT_QUERIES_ACROSS_QUESTIONS = int(os.environ.get("CLAIMCLARITY_CONCURRENT_QUERIES_ACROSS_QUESTIONS", "2"))
_query_slots_across_questions = threading.BoundedSemaphore(CONCURRENT_QUERIES_ACROSS_QUESTIONS)


ASK_MAX_QUESTIONS = 4
ASK_MIN_OPTIONS, ASK_MAX_OPTIONS = 2, 4
ASK_HEADER_MAX, ASK_QUESTION_MAX, ASK_LABEL_MAX, ASK_DESCRIPTION_MAX = 12, 500, 60, 200
ASK_DEFAULT_LEAD_IN = "A few quick questions first:"
RECOMMENDED_SUFFIX = " (Recommended)"


def _one_line(value) -> str:
    return " ".join(str(value if value is not None else "").split())


def clarification_request(arguments: dict) -> dict:
    lead_in = _one_line(arguments.get("question"))
    raw_questions = arguments.get("questions")
    if raw_questions in (None, "", []):
        raise ToolError("ask needs --questions: each question with 2-4 options, one marked \"recommended\": true")
    if not isinstance(raw_questions, list) or not all(isinstance(item, dict) for item in raw_questions):
        raise ToolError("questions must be a list of objects with header, question and options")
    if len(raw_questions) > ASK_MAX_QUESTIONS:
        raise ToolError(f"ask at most {ASK_MAX_QUESTIONS} questions at once")
    questions = []
    question_ids = _given_ids(raw_questions, "q")
    for question_number, raw in enumerate(raw_questions, start=1):
        header, text = _one_line(raw.get("header")), _one_line(raw.get("question"))
        where = f"question {question_number}"
        if not header or len(header) > ASK_HEADER_MAX:
            raise ToolError(f"{where}: header must be 1-{ASK_HEADER_MAX} characters (a chip label such as 'Time basis')")
        if not text or len(text) > ASK_QUESTION_MAX:
            raise ToolError(f"{where}: question must be 1-{ASK_QUESTION_MAX} characters")
        raw_options = raw.get("options") or []
        if not isinstance(raw_options, list) or not ASK_MIN_OPTIONS <= len(raw_options) <= ASK_MAX_OPTIONS:
            raise ToolError(f"{where}: give {ASK_MIN_OPTIONS}-{ASK_MAX_OPTIONS} options (the user can also type "
                            "their own answer or skip)")
        recommended = [index for index, option in enumerate(raw_options)
                       if isinstance(option, dict) and option.get("recommended") is True]
        if len(recommended) != 1:
            raise ToolError(f"{where}: mark exactly one option \"recommended\": true (the reading you would pick)")
        raw_options = [raw_options[recommended[0]]] + [option for index, option in enumerate(raw_options)
                                                       if index != recommended[0]]
        label_max = ASK_LABEL_MAX - len(RECOMMENDED_SUFFIX)
        options = []
        option_ids = _given_ids(raw_options, "o")
        for option_number, option in enumerate(raw_options, start=1):
            label = _one_line(option.get("label")) if isinstance(option, dict) else ""
            description = _one_line(option.get("description")) if isinstance(option, dict) else ""
            if not label or len(label) > label_max or not description or len(description) > ASK_DESCRIPTION_MAX:
                raise ToolError(f"{where}, option {option_number}: needs a label (at most {label_max} characters) "
                                f"and a description (at most {ASK_DESCRIPTION_MAX})")
            options.append({"id": option_ids[option_number - 1], "label": label, "description": description})
        if len({option["label"].lower() for option in options}) != len(options):
            raise ToolError(f"{where}: option labels must differ")
        options[0]["label"] += RECOMMENDED_SUFFIX
        questions.append({"id": question_ids[question_number - 1], "header": header, "question": text, "options": options,
                          **({"multiSelect": True} if raw.get("multiSelect") is True else {})})
    if len(lead_in) > ASK_QUESTION_MAX:
        raise ToolError(f"the lead-in is longer than {ASK_QUESTION_MAX} characters")
    text = lead_in or (questions[0]["question"] if len(questions) == 1 else ASK_DEFAULT_LEAD_IN)
    return {"text": text, "questions": questions}


_GIVEN_ID = re.compile(r"[a-z][a-z0-9_]{0,31}")


def _given_ids(items: list, prefix: str) -> list[str]:
    given = [item.get("id") if isinstance(item, dict) else None for item in items]
    if all(isinstance(value, str) and _GIVEN_ID.fullmatch(value) for value in given) and len(set(given)) == len(given):
        return given
    return [f"{prefix}{number}" for number in range(1, len(items) + 1)]


class ToolError(ValueError):
    pass


class QueryTimeout(TimeoutError):
    still_unwinding: threading.Thread | None = None


def is_phi_column(name: str) -> bool:
    return name.lower() in PHI_COLUMN_NAMES or bool(_PHI_NAME.search(name))


def jsonable(value: Any) -> Any:
    if isinstance(value, (date, datetime)):
        return value.isoformat()
    if isinstance(value, Decimal):
        return float(value)
    if isinstance(value, bytes):
        return value.decode("utf-8", "replace")
    if isinstance(value, (list, tuple)):
        return [jsonable(item) for item in value]
    if isinstance(value, dict):
        return {str(key): jsonable(item) for key, item in value.items()}
    return value


def execute_with_time_limit(connection, sql: str, timeout_seconds: float):
    if timeout_seconds is None or timeout_seconds <= 0:
        return connection.execute(sql)
    outcome: dict = {}

    def run():
        try:
            outcome["result"] = connection.execute(sql)
        except Exception as exc:  # noqa: BLE001 - re-raised on the calling thread
            outcome["error"] = exc

    thread = threading.Thread(target=run, name="analyzer-query", daemon=True)
    thread.start()
    thread.join(timeout_seconds)
    if not thread.is_alive():
        if "error" in outcome:
            raise outcome["error"]
        return outcome["result"]
    connection.interrupt()
    timeout = QueryTimeout(f"query exceeded the {timeout_seconds:g}s time limit")
    timeout.still_unwinding = thread
    raise timeout


class _ThreadCharge(threading.local):
    charged = False


class ToolLayer:
    def __init__(self, opener: SessionOpener, config: AnalyzerConfig | None = None, *,
                 audit_sink: Callable[[dict], None] | None = None):
        self.opener = opener
        self.config = config or AnalyzerConfig()
        self.audit_sink = audit_sink
        self.audit: list[dict] = []
        self.escalated = False
        self._tool_calls_used = 0
        self.query_seconds_used = 0.0
        self.last_query_stopped_on_time_limit = False
        self._timed_out_relations: set[str] = set()
        self._counters_lock = threading.Lock()
        self._charged_on_this_thread = _ThreadCharge()
        self._connections_changed = threading.Condition()
        self._idle_connections: list = []
        self._connection_count = 0
        self._lent_connections = 0
        self.session = opener.open(False)
        self._use_session_connections()
        self._audit("session_open")

    def _use_session_connections(self) -> None:
        with self._connections_changed:
            self._idle_connections, self._connection_count = [self.session.con], 1

    @contextmanager
    def _borrowed_connection(self):
        with self._connections_changed:
            while not self._idle_connections and self._connection_count >= self.config.concurrent_queries_per_question:
                self._connections_changed.wait()
            if self._idle_connections:
                connection = self._idle_connections.pop()
            else:
                connection = self.session.con.cursor()
                self._connection_count += 1
            self._lent_connections += 1

        def release(after_unwinding: threading.Thread | None = None) -> None:
            if after_unwinding is not None:
                after_unwinding.join()
            with self._connections_changed:
                self._idle_connections.append(connection)
                self._lent_connections -= 1
                self._connections_changed.notify_all()
            _query_slots_across_questions.release()

        _query_slots_across_questions.acquire()
        unwinding = None
        try:
            yield connection
        except QueryTimeout as exc:
            unwinding = exc.still_unwinding
            raise
        finally:
            if unwinding is None:
                release()
            else:
                threading.Thread(target=release, args=(unwinding,), name="analyzer-query-unwinding",
                                 daemon=True).start()

    def columns_of(self, relation: str) -> set[str]:
        with self._borrowed_connection() as connection:
            return {name for (name,) in connection.execute(
                "SELECT column_name FROM information_schema.columns WHERE table_schema || '.' || table_name = ?",
                [relation]).fetchall()}

    def list_relations(self, *, charge: bool = True) -> list[str]:
        if charge:
            self._spend("list_relations")
        allowed = {"gold", "lossless"} if self.escalated else {"gold"}
        with self._borrowed_connection() as connection:
            rows = connection.execute(
                "SELECT table_schema, table_name FROM information_schema.tables "
                "WHERE table_schema IN ('gold', 'lossless') ORDER BY 1, 2").fetchall()
        return [f"{schema}.{name}" for schema, name in rows if schema in allowed]

    def describe_relation(self, relation: str, *, charge: bool = True) -> dict:
        if charge:
            self._spend("describe_relation")
        relation = self._check_relation(relation)
        with self._borrowed_connection() as connection:
            described = connection.execute(f"DESCRIBE {relation}").fetchall()
        columns = [{"name": row[0], "type": row[1], "identifier": is_phi_column(row[0])} for row in described]
        return {"relation": relation, "columns": columns}

    def run_sql(self, sql: str, *, charge: bool = True, include_all_rows: bool = False,
                is_final_answer_rerun: bool = False) -> dict:
        if charge:
            self._spend("run_sql")
        return self._execute_guarded(sql, audit_event="sql", include_all_rows=include_all_rows,
                                     is_final_answer_rerun=is_final_answer_rerun)

    def request_escalation(self, reason: str, *, charge: bool = True) -> dict:
        reason = (reason or "").strip()
        if not reason:
            raise ToolError("escalate requires a reason")
        if charge:
            self._spend("request_escalation")
        self._audit("escalation_requested", reason=reason)
        if self.escalated:
            self._audit("escalation_already_active", reason=reason)
            return {"escalated": True, "already": True, "relations": self.list_relations(charge=False)}
        open_escalated = getattr(self.opener, "open_escalated", None)
        try:
            opened = open_escalated(reason) if open_escalated is not None else self.opener.open(True)
        except Exception as exc:
            self._audit("escalation_failed", reason=reason, error=str(exc)[:300])
            raise ToolError(f"escalation failed: {str(exc)[:300]}") from None
        with self._connections_changed:
            while self._lent_connections:
                self._connections_changed.wait()
            previous = self.session
            self.session = opened
            self.escalated = True
        self._use_session_connections()
        self._audit("escalation_granted", reason=reason, version=opened.version)
        if previous.con is not opened.con:
            previous.con.close()
        return {"escalated": True, "already": False, "customer": opened.customer,
                "relations": self.list_relations(charge=False)}

    def lookup_values(self, column: str, search: str, *, charge: bool = True) -> dict:
        if charge:
            self._spend("lookup_values")
        try:
            with self._borrowed_connection() as connection:
                return self._looked_up_values(connection, column, search)
        except ToolError:
            raise
        except Exception as exc:
            raise ToolError(str(exc)[:600]) from None

    @staticmethod
    def _looked_up_values(connection, column: str, search: str) -> dict:
        view_types = dict(connection.execute(
            "SELECT table_schema || '.' || table_name, data_type FROM information_schema.columns "
            "WHERE table_schema = 'gold' AND column_name = ?", [column]).fetchall())
        if not view_types:
            known = [name for (name,) in connection.execute(
                "SELECT DISTINCT column_name FROM information_schema.columns WHERE table_schema = 'gold'").fetchall()]
            close = difflib.get_close_matches(column, known, n=3, cutoff=0.5)
            hint = f" Did you mean: {', '.join(close)}?" if close else ""
            raise ToolError(f"Unknown column '{column}'.{hint}")
        view = next((view for view in (f"gold.{table}" for table in GOLD_TABLES) if view in view_types),
                    next(iter(view_types)))
        if view_types[view].endswith("[]"):
            raise ToolError(f"'{column}' is a list column; look up its scalar counterpart instead.")
        rows = connection.execute(f"""
            WITH scored AS (
                SELECT {column} AS value, COUNT(*) AS rows,
                       GREATEST(jaro_winkler_similarity(lower({column}::VARCHAR), lower(?)),
                                CASE WHEN {column}::VARCHAR ILIKE ? THEN 0.95 ELSE 0 END) AS score
                FROM {view} WHERE {column} IS NOT NULL GROUP BY 1)
            SELECT value, rows, score, count(*) FILTER (WHERE score >= 0.95) OVER () AS close_matches
            FROM scored ORDER BY score DESC, rows DESC LIMIT {LOOKUP_MATCHES_SHOWN}""",
            [search, f"%{search}%"]).fetchall()
        close_matches = rows[0][3] if rows else 0
        shown_close_matches = sum(1 for row in rows if row[2] >= 0.95)
        return {"column": column, "view": view,
                "matches": [{"value": jsonable(value), "rows": count, "score": round(score, 3)}
                            for value, count, score, _ in rows],
                "close_matches_not_shown": close_matches - shown_close_matches}

    def _execute_guarded(self, sql: str, *, audit_event: str, relation: str | None = None,
                         include_all_rows: bool = False,
                         is_final_answer_rerun: bool = False) -> dict:
        remaining_seconds = MAX_TOTAL_QUERY_SECONDS_PER_SESSION - self.query_seconds_used
        if remaining_seconds <= 0:
            message = (f"the {MAX_TOTAL_QUERY_SECONDS_PER_SESSION:g} s of query time for this question are used up "
                       f"({self.query_seconds_used:.1f} s spent), so no more SQL will run. Refuse, saying the "
                       "queries took longer than this question's time allows; do not promise that a narrower "
                       "date range would be faster.")
            self._audit(audit_event, ok=False, sql=sql[:500], error=message, relation=relation,
                        escalated=self.escalated, seconds=0.0)
            self.last_query_stopped_on_time_limit = True
            raise ToolError(message)
        time_limit_seconds = min(self.config.time_limit_seconds, remaining_seconds)
        row_limit = self.config.final_row_limit if is_final_answer_rerun else self.config.row_limit
        total_row_count = None
        started = time.perf_counter()
        reused = cached_result(self._result_key(row_limit, sql))
        try:
            safe = guard(sql, row_limit, self.escalated, for_final_answer=is_final_answer_rerun)
            unknown_names = [message for column, literal, case_insensitive in name_literal_checks.name_literals(sql)
                             if (values := name_literal_checks.stored_values(self, column)) is not None
                             and (message := name_literal_checks.unknown_name_message(
                                 column, literal, values, case_insensitive=case_insensitive))]
            if unknown_names:
                raise ToolError(" ".join(unknown_names))
            if reused is not None:
                columns, fetched, total_row_count = reused
            else:
                timed_out_relations = sorted(relations_read(sql) & self._timed_out_relations)
                if timed_out_relations and not has_date_predicate(sql):
                    raise ToolError(f"an earlier query over {timed_out_relations[0]} ran out of time, and this one also "
                                    "reads all of it. Add a date range (run coverage for the dates) covering at most "
                                    "12 months, or read a smaller table.")
                with self._borrowed_connection() as connection:
                    started = time.perf_counter()
                    check_plan_cost(execute_with_time_limit(connection, explain_statement(safe),
                                                            time_limit_seconds).fetchall()[0][1])
                    cursor = execute_with_time_limit(connection, safe, time_limit_seconds)
                    columns = [item[0] for item in cursor.description]
                    fetched = cursor.fetchall()
                    if is_final_answer_rerun and len(fetched) == row_limit:
                        total_row_count = execute_with_time_limit(connection, guard_count(sql, self.escalated),
                                                                  time_limit_seconds).fetchall()[0][0]
                store_result(self._result_key(row_limit, sql), columns, fetched, total_row_count)
                if not is_final_answer_rerun and len(fetched) < row_limit:
                    store_result(self._result_key(self.config.final_row_limit, sql), columns, fetched, None)
        except Exception as exc:  # noqa: BLE001 - the model sees the message
            if isinstance(exc, QueryTimeout):
                self._timed_out_relations |= relations_read(sql)
            elapsed = self._charge_query_seconds(started)
            self.last_query_stopped_on_time_limit = isinstance(exc, QueryTimeout)
            message = (str(exc) if isinstance(exc, ToolError)
                       else str(exc).splitlines()[0][:500] if str(exc) else type(exc).__name__)
            self._audit(audit_event, ok=False, sql=sql[:500], error=message, relation=relation,
                        escalated=self.escalated, seconds=elapsed)
            raise ToolError(message) from None
        elapsed = 0.0 if reused is not None else self._charge_query_seconds(started)
        self.last_query_stopped_on_time_limit = False
        full_rows = [jsonable(row) for row in fetched]
        shown = full_rows[:self.config.rows_shown_to_model]
        self._audit(audit_event, ok=True, sql=sql[:500], row_count=len(fetched), relation=relation,
                    escalated=self.escalated, seconds=elapsed,
                    **({"reused_earlier_result": True} if reused is not None else {}))
        digest = {"columns": columns, "rows": shown, "row_count": len(fetched),
                  "truncated": len(fetched) > self.config.rows_shown_to_model,
                  "row_limit": row_limit, "time_seconds": elapsed}
        if len(fetched) == row_limit:
            digest["hit_row_limit"] = True
        if total_row_count is not None:
            digest["total_row_count"] = total_row_count
        if include_all_rows:
            digest["all_rows"] = full_rows
        return digest

    def _result_key(self, row_limit: int, sql: str) -> tuple:
        return result_key(self.session.customer, self.session.version, self.escalated, row_limit, sql)

    def _charge_query_seconds(self, started: float) -> float:
        elapsed = round(time.perf_counter() - started, 4)
        with self._counters_lock:
            self.query_seconds_used += elapsed
        return elapsed

    def _guarded_profile(self, sql: str):
        safe = guard(sql, self.config.row_limit, self.escalated)
        with self._borrowed_connection() as connection:
            return execute_with_time_limit(connection, safe, self.config.time_limit_seconds).fetchall()

    def _check_relation(self, name: str) -> str:
        if not isinstance(name, str) or not _RELATION.fullmatch(name.strip()):
            raise ToolError(f"relation {name!r} must be a schema-qualified identifier such as gold.claim_835")
        name = name.strip()
        schema = name.split(".", 1)[0]
        allowed = {"gold", "lossless"} if self.escalated else {"gold"}
        if schema not in allowed:
            raise ToolError(
                f"relation {name} is not available in this session. "
                "Call escalate with a reason to read lossless.*")
        if name not in self.list_relations(charge=False):
            available = ", ".join(self.list_relations(charge=False)) or "(none)"
            raise ToolError(f"relation {name} is not in this session. Available: {available}")
        return name

    def _spend(self, name: str):
        with self._counters_lock:
            if self._tool_calls_used >= self.config.max_tool_calls:
                raise ToolError(f"tool-call budget of {self.config.max_tool_calls} is used up: "
                                "submit answer, refuse, or ask")
            self._tool_calls_used += 1
        self._charged_on_this_thread.charged = True

    def charge_on_this_thread_reset(self) -> None:
        self._charged_on_this_thread.charged = False

    def refund_this_threads_charge(self) -> None:
        if self._charged_on_this_thread.charged:
            with self._counters_lock:
                self._tool_calls_used -= 1
            self._charged_on_this_thread.charged = False

    def _audit(self, event: str, **detail):
        detail = {key: value for key, value in detail.items() if value is not None}
        record = {
            "event": event,
            "customer": self.session.customer,
            "user": self.session.user,
            "version": self.session.version,
            "escalated": self.escalated,
            **detail,
        }
        self.audit.append(record)
        if self.audit_sink is not None:
            self.audit_sink(record)
