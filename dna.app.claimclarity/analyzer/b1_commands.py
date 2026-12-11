from __future__ import annotations

import re
import threading
from dataclasses import dataclass, field, replace

from analyzer.sql_guard import GuardError

from analyzer.answer import AnalyzerAnswer
from analyzer.config import TABLE_PREVIEW_ROWS, AnalyzerConfig
from analyzer.gold_schema import data_coverage_line
from analyzer.prompt_files import fill_prompt, load_prompt
from analyzer.table_claims import WHOLE_TABLE_CLAIM, table_shows, whole_table_claim_rejected
from analyzer.result_facts import ascending_date_column, column_facts, row_objects, sorted_by
from analyzer.say_check import unsupported_statements
from analyzer.tools import ToolError, ToolLayer, clarification_request

B1_CONFIG = AnalyzerConfig()

FINAL_COMMANDS = ("say", "refuse", "ask", "reply")
QUERY_TIME_LIMIT_CATEGORY = "query_time_limit"
CHARGED_COMMANDS = ("sql", "lookup", "escalate", "list", "describe", "coverage")
CHART_TYPES = ("line", "bar", "area", "point")
CHART_KEYS = ("type", "x", "y", "series", "title")
CHART_MAX_POINTS, CHART_MAX_SERIES, CHART_TITLE_MAX, CHART_MAX_PER_ANSWER = 2000, 10, 120, 2
TABLE_RESULT = "result"
TABLE_TITLE_MAX = 120
SAY_CHECKS_BEFORE_ACCEPTING = 2
SINGLE_VALUE_TABLE_DROPPED = "not shown: one row and one column only repeats the text"
FINAL_ROW_LIMIT_NOTE = load_prompt("agent/tool_result_final_row_limit_note.md")
LOOKUP_NOTE = load_prompt("agent/tool_result_lookup_note.md")
ANSWER_NOTE = load_prompt("agent/tool_result_answer_note.md")
RATE_COLUMN_NAME = re.compile(r"(?:^|_)(rate|share|pct|percent|percentage|ratio)(?:_|$)", re.IGNORECASE)
_CONTINUATION_START = re.compile(
    r"^\s*(and|but|also|now|then|ok(ay)?|so|just|only|same|instead|what about|how about|drill|break|split|filter|"
    r"narrow|sort|rank|order|exclude|include|without|compare|show (me )?(only|just|the same|those|them|it))\b",
    re.IGNORECASE)
_CONTINUATION_REFERENCE = re.compile(
    r"\b(those|these|them|that one|this one|the (top|bottom|first|last|second) one|the same|same (thing|measure|query)|"
    r"instead|previous|above|the last (one|answer|result)|of (it|that)|for (it|that)|drill)\b", re.IGNORECASE)


def continues_previous_answer(question: str) -> bool:
    return bool(_CONTINUATION_START.search(question or "") or _CONTINUATION_REFERENCE.search(question or ""))


def follow_up_ask_rejected(previous_question: str) -> str:
    return fill_prompt("agent/tool_result_follow_up_ask_rejected.md",
                       previous_question=' '.join(str(previous_question).split())[:200])


class AnswerAlreadyRecorded(ToolError):
    pass


@dataclass
class FinalRecord:
    kind: str
    text: str
    sql: str | None = None
    questions: list | None = None
    result_warnings: list | None = None
    charts: list[dict] = field(default_factory=list)
    table_sql: str | None = None
    table_title: str | None = None
    refusal_category: str | None = None
    digest: dict | None = None
    shown_digest: dict | None = None


class B1Run:
    def __init__(self, opener, config: AnalyzerConfig = B1_CONFIG, *, previous_turn: dict | None = None,
                 question: str = ""):
        self.config = config
        self.tools = ToolLayer(opener, config)
        self.tenant_context = opener.tenant_context
        if self.tools.session.customer != self.tenant_context.customer_id:
            self.tools.session.con.close()
            raise PermissionError("query session does not belong to the authenticated customer")
        self.final: FinalRecord | None = None
        self.drafted_answer: FinalRecord | None = None
        self._final_command_lock = threading.Lock()
        self.rejected_say_count = 0
        self.previous_turn = previous_turn
        self.continues_previous_answer = previous_turn is not None and continues_previous_answer(question)

    def run_command(self, command: str, arguments: dict) -> dict:
        if command not in CHARGED_COMMANDS + ("answer",) + FINAL_COMMANDS:
            raise ToolError(f"unknown command {command}")
        handler = getattr(self, f"command_{command}")
        self.tools.charge_on_this_thread_reset()
        try:
            if command in ("answer",) + FINAL_COMMANDS:
                with self._final_command_lock:
                    return handler(**arguments)
            return handler(**arguments)
        except (ToolError, GuardError):
            self.tools.refund_this_threads_charge()
            raise

    def command_coverage(self) -> dict:
        return {"coverage": data_coverage_line(self.tools)}

    def command_list(self) -> dict:
        self._require_escalated("list")
        return {"relations": lossless_relations(self.tools.list_relations())}

    def command_describe(self, relation: str) -> dict:
        self._require_escalated("describe")
        if not str(relation).strip().startswith("lossless."):
            raise ToolError("describe is for lossless.* relations; the gold.* tables and their columns are in your "
                            "instructions")
        return self.tools.describe_relation(relation)

    def command_sql(self, sql: str, why: str | None = None) -> dict:
        return self.tools.run_sql(sql)

    def command_lookup(self, dimension: str, text: str) -> dict:
        return {**self.tools.lookup_values(dimension, text), "note": LOOKUP_NOTE}

    def command_escalate(self, reason: str) -> dict:
        result = self.tools.request_escalation(reason)
        return {**result, "relations": lossless_relations(result["relations"])}

    def command_answer(self, sql: str, chart: dict | list | None = None, table: str | None = None,
                       table_sql: str | None = None, table_title: str | None = None) -> dict:
        self._require_no_final()
        if not (sql or "").strip():
            raise ToolError("answer needs the SQL that computes the answer")
        if table is not None and table != TABLE_RESULT:
            raise ToolError(f"--table takes only {TABLE_RESULT!r} (show the final SQL's result); to show a "
                            "different table use --table-sql \"SELECT ...\"")
        if table is not None and table_sql is not None:
            raise ToolError("give --table result or --table-sql, not both")
        if table_sql is not None and not table_sql.strip():
            raise ToolError("--table-sql is empty: give the SELECT whose result to show, or drop it")
        if table is None and table_sql is None and (chart is not None or table_title is not None):
            table = TABLE_RESULT
        shown_sql = sql if table == TABLE_RESULT else table_sql
        title = " ".join(str(table_title or "").split())
        if len(title) > TABLE_TITLE_MAX:
            raise ToolError(f"--table-title is longer than {TABLE_TITLE_MAX} characters")
        try:
            digest = self.tools.run_sql(sql, charge=False, include_all_rows=True, is_final_answer_rerun=True)
        except (ToolError, GuardError) as exc:
            raise ToolError(f"final SQL failed: {exc}") from None
        if (not is_single_value(digest["columns"], digest["row_count"])
                and rate_without_its_counts(digest["columns"], digest["all_rows"])):
            raise ToolError("a rate needs its two counts beside it: select the numerator and the denominator as their "
                            "own columns, each named for exactly what it counts (denied_lines, "
                            "all_lines_of_the_code, denial_rate), then describe the rate with those two names")
        shown = digest if shown_sql == sql else None
        if table_sql is not None:
            try:
                shown = self.tools.run_sql(table_sql, charge=False, include_all_rows=True, is_final_answer_rerun=True)
            except (ToolError, GuardError) as exc:
                raise ToolError(f"table SQL failed: {exc}") from None
        if shown is not None and is_single_value(shown["columns"], shown["row_count"]):
            shown_sql, shown, chart = None, None, None
        trend_column = (ascending_date_column(shown["columns"], shown["all_rows"])
                        if shown is not None and shown["row_count"] > TABLE_PREVIEW_ROWS else None)
        if trend_column is not None:
            raise ToolError(f"this trend has {shown['row_count']} rows ordered by {trend_column} ascending and the table "
                            f"shows only the first {TABLE_PREVIEW_ROWS}, which hides the latest ones. Order it by "
                            f"{trend_column} DESC so the table shows the latest {TABLE_PREVIEW_ROWS} (a chart still runs "
                            "oldest to newest, and the CSV has every row), or group to fewer rows (quarters or years).")
        charts = checked_chart_choices(chart, shown["columns"], shown["all_rows"]) if chart is not None else []
        warnings = list(digest.get("warnings") or [])
        self.drafted_answer = FinalRecord("answer", "", sql=sql, result_warnings=warnings, charts=charts,
                                          table_sql=shown_sql, table_title=title or None, digest=digest,
                                          shown_digest=shown)
        table_note = ({"rows": shown["row_count"], "columns": shown["columns"]} if shown is not None
                      else SINGLE_VALUE_TABLE_DROPPED if table is not None or table_sql is not None else "none")
        seen = shown or digest
        rows_the_user_sees = row_objects(seen["columns"], seen["all_rows"][:TABLE_PREVIEW_ROWS])
        row_count = true_row_count(seen)
        return {"rows_the_user_sees": rows_the_user_sees, "row_count": row_count,
                "rows_not_shown_here": row_count - len(rows_the_user_sees),
                "column_facts": column_facts(seen["columns"], seen["all_rows"]),
                "sorted_by": sorted_by(seen["columns"], seen["all_rows"]),
                "warnings": warnings, "table": table_note,
                "note": ANSWER_NOTE + (" " + FINAL_ROW_LIMIT_NOTE if digest.get("hit_row_limit") else ""),
                **({"hit_row_limit": True, "total_row_count": digest.get("total_row_count")}
                   if digest.get("hit_row_limit") else {}),
                **({"charts": [choice["type"] for choice in charts]} if charts else {}),
                **({"table_shows": table_shows(shown)} if shown is not None else {})}

    def command_say(self, text: str) -> dict:
        self._require_no_final()
        if self.drafted_answer is None:
            raise ToolError("say needs a result: run answer --sql \"SELECT ...\" first")
        if not text.strip():
            raise ToolError("say needs the answer text to show the user")
        shown = self.drafted_answer.shown_digest
        problems = ([whole_table_claim_rejected(shown)] if shown is not None and shown["row_count"] > TABLE_PREVIEW_ROWS
                    and WHOLE_TABLE_CLAIM.search(text) else [])
        if self.rejected_say_count < SAY_CHECKS_BEFORE_ACCEPTING:
            problems += unsupported_statements(text, *checked_table(self.drafted_answer))
            if problems:
                self.rejected_say_count += 1
        if problems:
            raise ToolError("rewrite the answer: these statements are not supported by the result:\n- "
                            + "\n- ".join(problems))
        self.final = replace(self.drafted_answer, text=text)
        return {"recorded": True}

    def command_refuse(self, reason: str) -> dict:
        self._require_no_final()
        category = QUERY_TIME_LIMIT_CATEGORY if self.tools.last_query_stopped_on_time_limit else None
        self.final = FinalRecord("refusal", reason, refusal_category=category)
        self.tools._audit("refusal", reason=reason, category=category)
        return {"recorded": True}

    def command_reply(self, text: str) -> dict:
        self._require_no_final()
        if not text.strip():
            raise ToolError("reply needs the text to show the user")
        self.final = FinalRecord("reply", text)
        return {"recorded": True}

    def command_ask(self, question: str | None = None, questions: list | None = None) -> dict:
        self._require_no_final()
        if self.continues_previous_answer:
            raise ToolError(follow_up_ask_rejected(self.previous_turn["question"]))
        request = clarification_request({"question": question, "questions": questions})
        self.final = FinalRecord("clarification", request["text"], questions=request["questions"])
        return {"recorded": True, "questions": len(request["questions"])}

    def _require_escalated(self, command: str) -> None:
        if not self.tools.escalated:
            raise ToolError(f"{command} is for lossless.* relations after escalate; the gold.* tables and their "
                            "columns are in your instructions")

    def _require_no_final(self) -> None:
        if self.final is not None:
            raise AnswerAlreadyRecorded("an answer was already submitted")

    def final_answer(self, model_label: str) -> AnalyzerAnswer:
        final = self.final
        if final is None:
            raise AnalyzerRunFailed("the agent ended without an answer, refusal, question or reply")
        if final.kind == "refusal":
            return AnalyzerAnswer(kind="refusal", text=final.text, refused=True, model=model_label,
                                  refusal_category=final.refusal_category)
        if final.kind == "reply":
            return AnalyzerAnswer(kind="reply", text=final.text, model=model_label)
        if final.kind == "clarification":
            return AnalyzerAnswer(kind="clarification", text=final.text, questions=list(final.questions),
                                  model=model_label)
        digest = final.digest
        table = None
        if final.table_sql is not None:
            shown = final.shown_digest
            if not is_single_value(shown["columns"], len(shown["all_rows"])):
                table = {"title": final.table_title, "sql": final.table_sql, "columns": shown["columns"],
                         "rows": shown["all_rows"],
                         **({"total_row_count": shown["total_row_count"]} if "total_row_count" in shown else {})}
        lanes = (final.sql + " " + (final.table_sql or "")).lower()
        return AnalyzerAnswer(kind="answer", text=final.text, sql=final.sql, rows=digest["all_rows"],
                              columns=digest["columns"], warnings=list(final.result_warnings),
                              lane="lossless" if "lossless." in lanes else "gold", model=model_label,
                              audit=list(self.tools.audit), charts=final.charts if table else [], table=table)


def checked_chart_choices(chart, columns: list[str], rows: list) -> list[dict]:
    choices = chart if isinstance(chart, list) else [chart]
    if not 1 <= len(choices) <= CHART_MAX_PER_ANSWER:
        raise ToolError(f"--chart takes one chart object or a list of at most {CHART_MAX_PER_ANSWER} charts")
    checked = [checked_chart_choice(choice, columns, rows) for choice in choices]
    if len({choice["y"] for choice in checked}) != len(checked):
        raise ToolError("--chart charts must have different y columns: one chart per measure")
    return checked


def true_row_count(digest: dict) -> int:
    return digest.get("total_row_count", digest["row_count"])


def checked_table(drafted: FinalRecord) -> tuple[list[str], list, int]:
    digest, shown = drafted.digest, drafted.shown_digest
    if shown is None or shown is digest:
        return digest["columns"], digest["all_rows"], true_row_count(digest)
    digest_columns = [column if column not in shown["columns"] else f"{column} (final SQL)"
                      for column in digest["columns"]]
    blank_shown, blank_digest = [None] * len(shown["columns"]), [None] * len(digest_columns)
    rows = [list(row) + blank_digest for row in shown["all_rows"]] + [blank_shown + list(row)
                                                                      for row in digest["all_rows"]]
    return shown["columns"] + digest_columns, rows, true_row_count(shown)


def checked_chart_choice(chart, columns: list[str], rows: list) -> dict:
    if not isinstance(chart, dict):
        raise ToolError('--chart must be a JSON object such as {"type": "line", "x": "<column>", "y": "<column>"}')
    unknown = sorted(set(chart) - set(CHART_KEYS))
    if unknown:
        raise ToolError(f"--chart has unknown keys {', '.join(unknown)}; allowed: {', '.join(CHART_KEYS)}")
    if chart.get("type") not in CHART_TYPES:
        raise ToolError(f"--chart type must be one of {', '.join(CHART_TYPES)}")
    roles = [role for role in ("x", "y", "series") if chart.get(role) is not None]
    if "x" not in roles or "y" not in roles:
        raise ToolError("--chart needs x and y: columns of the final SQL result")
    for role in roles:
        if chart[role] not in columns:
            raise ToolError(f"--chart {role} {chart[role]!r} is not a column of the final SQL result "
                            f"(columns: {', '.join(columns)})")
    if len({chart[role] for role in roles}) != len(roles):
        raise ToolError("--chart x, y and series must be different columns")
    if not 1 <= len(rows) <= CHART_MAX_POINTS:
        raise ToolError(f"--chart needs 1-{CHART_MAX_POINTS} result rows; this result has {len(rows)}")
    index = {name: position for position, name in enumerate(columns)}
    y_values = [row[index[chart["y"]]] for row in rows]
    if not all(value is None or isinstance(value, (int, float)) and not isinstance(value, bool) for value in y_values) \
            or all(value is None for value in y_values):
        raise ToolError(f"--chart y {chart['y']!r} must be a numeric column")
    if "series" in roles and len({row[index[chart["series"]]] for row in rows}) > CHART_MAX_SERIES:
        raise ToolError(f"--chart series {chart['series']!r} has more than {CHART_MAX_SERIES} values; filter the "
                        "result or drop the series")
    title = " ".join(str(chart.get("title") or "").split())
    if len(title) > CHART_TITLE_MAX:
        raise ToolError(f"--chart title is longer than {CHART_TITLE_MAX} characters")
    return {"type": chart["type"], **{role: chart[role] for role in roles}, **({"title": title} if title else {})}


def is_single_value(columns: list[str], row_count: int) -> bool:
    return len(columns) == 1 and row_count == 1


def rate_without_its_counts(columns: list[str], all_rows: list) -> bool:
    if not any(RATE_COLUMN_NAME.search(column) for column in columns):
        return False
    integer_columns = [index for index in range(len(columns))
                       if all(isinstance(row[index], int) and not isinstance(row[index], bool)
                              for row in all_rows if row[index] is not None)]
    return len(integer_columns) < 2


def lossless_relations(relations: list[str]) -> list[str]:
    return [name for name in relations if name.startswith("lossless.")]


class AnalyzerRunFailed(RuntimeError):
    pass
