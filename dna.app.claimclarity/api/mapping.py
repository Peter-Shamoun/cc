from __future__ import annotations

import datetime as _dt
import re
from decimal import Decimal

from analyzer.answer import AnalyzerAnswer
from analyzer.config import TABLE_PREVIEW_ROWS
from analyzer.tools import is_phi_column

from api.clarify import normalize_questions
from api.ids import new_id
from api.plot import check_plot, to_vega_lite
from api.store import DownloadRegistry, Principal, csv_filename

MAX_HISTORY_TURNS = 6
_PLOT_FORMATS = {"$,.2f": "currency", ".1%": "percent"}

_MONEY = re.compile(r"(amount|amt|paid|charge|billed|allowed|balance|revenue|payment|_usd\Z)", re.I)
_PCT = re.compile(r"(?:\A|_)(rate|pct|percent|percentage|share|ratio)(?:_|\Z)", re.I)
_COUNT = re.compile(r"(?:\A|_)(units?|count|counts|claims|lines|payments|days|quantity|number|per)(?:_|\Z)", re.I)
_TIME = re.compile(r"(date|month|week|day|year|quarter|period)", re.I)


def column_type(name: str, values: list) -> str:
    sample = next((v for v in values if v is not None), None)
    if isinstance(sample, bool):
        return "boolean"
    if isinstance(sample, _dt.datetime):
        return "datetime"
    if isinstance(sample, _dt.date):
        return "date"
    if isinstance(sample, int):
        return "integer"
    if isinstance(sample, (float, Decimal)):
        numbers = [v for v in values if isinstance(v, (int, float, Decimal)) and not isinstance(v, bool)]
        is_fraction = all(abs(v) <= 1 for v in numbers)
        if _PCT.search(name):
            return "percent" if is_fraction else "number"
        if _COUNT.search(name):
            return "number"
        if _MONEY.search(name) and not (is_fraction and any(v != int(v) for v in numbers)):
            return "currency"
        return "number"
    if isinstance(sample, str):
        if _TIME.search(name) and re.fullmatch(r"\d{4}-\d{2}(-\d{2})?", sample):
            return "date"
        if re.search(r"(code|carc|rarc|cpt|icd|hcpcs)", name, re.I):
            return "code"
    return "string"


ACRONYMS = frozenset({"carc", "rarc", "bcbs", "cpt", "npi", "icd", "hcpcs", "drg", "eob", "era", "pos", "hmo", "ppo",
                      "ar", "id", "mrn", "tin", "ein", "ndc", "loinc", "cms", "uhc"})


def _word(w: str, first: bool) -> str:
    if w.lower() in ACRONYMS:
        return w.upper()
    return w.capitalize() if first else w.lower()


EDI_FIELD_PREFIX = re.compile(
    r"^(?:n1|nm1|cas|clp|clm|svc|bpr|dtm|dtp|bht|sv1|trn|ref|amt|sbr|hi|lq|moa|stc)\d*_"
    r"(?:(?=[a-z0-9]{0,2}\d)[a-z0-9]{1,3}_|(?:pr|pe|qc|il|tj|ce|ea|au|abk|dn)_)?(?=[a-z])"
)


def humanize(name: str) -> str:
    words = [w for w in EDI_FIELD_PREFIX.sub("", str(name)).replace("_", " ").split() if w]
    return " ".join(_word(w, i == 0) for i, w in enumerate(words)) or str(name)


def lower_label(label: str) -> str:
    return " ".join(w if w.lower() in ACRONYMS and w.isupper() else w.lower() for w in label.split())


def dim_label(label: str) -> str:
    words = lower_label(label).split()
    return " ".join(words[:-1] if len(words) > 1 and words[-1] == "name" else words)


def columns_for(names: list, rows: list) -> list[dict]:
    out = []
    for i, name in enumerate(names):
        ctype = column_type(name, [r[i] for r in rows[:200]])
        col = {"key": name, "label": humanize(name), "type": ctype}
        if ctype == "currency":
            col["format"] = "$,.2f"
        elif ctype == "percent":
            col["format"] = ".1%"
        if is_phi_column(name):
            col["phi"] = True
        out.append(col)
    return out


def _jsonable(v):
    if isinstance(v, Decimal):
        return float(v)
    if isinstance(v, (_dt.date, _dt.datetime)):
        return v.isoformat()
    return v


_MONTH_NAME = re.compile(r"(?:\A|_)month(?:_|\Z)", re.I)


def is_month_column(name: str, values: list) -> bool:
    dates = [str(v) for v in values if v is not None]
    return bool(_MONTH_NAME.search(name)) or bool(dates) and all(
        re.fullmatch(r"\d{4}-\d{2}-01(?:[T ]00:00(?::00(?:\.0+)?)?)?", d) or re.fullmatch(r"\d{4}-\d{2}", d)
        for d in dates)


def chart_for(choice: dict, columns: list[dict], rows: list) -> dict | None:
    by_key = {c["key"]: c for c in columns}
    keys = [c["key"] for c in columns]
    x, y = by_key[choice["x"]], by_key[choice["y"]]
    color = by_key.get(choice.get("series") or "")
    fields = [x["key"], y["key"]] + ([color["key"]] if color else [])
    values = [{f: _jsonable(r[keys.index(f)]) for f in fields} for r in rows]
    xtype = ("temporal" if x["type"] in ("date", "datetime") else
             "quantitative" if x["type"] in ("integer", "number", "currency", "percent") else "nominal")
    mark = choice["type"]
    by = dim_label(x["label"])
    plot: dict = {"v": 1, "kind": mark, "title": (choice.get("title") or f"{y['label']} by {by}")[:120],
                  "x": {"field": x["key"], "type": xtype, "title": x["label"][:80]},
                  "y": {"field": y["key"], "type": "quantitative", "title": y["label"][:80]},
                  "sort": ("x" if xtype == "temporal" else "-y") if mark == "bar" else "none", "data": values}
    if xtype == "temporal" and is_month_column(x["key"], [v[x["key"]] for v in values]):
        plot["x"]["format"] = "month"
    fmt = _PLOT_FORMATS.get(y.get("format") or "")
    if fmt:
        plot["y"]["format"] = fmt
    if color:
        plot["series"] = {"field": color["key"], "title": color["label"][:80]}
    if check_plot(plot):
        return None
    shape = {"line": "Line", "bar": "Bar", "area": "Area", "point": "Scatter"}[mark]
    return {"type": "chart", "id": new_id("p_"), "library": "vega-lite", "plot": plot, "spec": to_vega_lite(plot),
            "data": {"name": "result", "values": values}, "title": plot["title"],
            "alt": f"{shape} chart of {lower_label(y['label'])} by {by}"
                   f"{' and ' + dim_label(color['label']) if color else ''}, {len(rows)} points."}


def _views(sql: str) -> list[str]:
    return sorted(set(re.findall(r"\b((?:gold|lossless)\.[A-Za-z_][A-Za-z0-9_]*)", sql or "")))


_PHI_ASK = re.compile(r"\b(patient|member|ssn|social security|date of birth|dob|home address|identif\w*)\b", re.I)
_ABSTAIN_SUGGESTIONS = {
    "phi_request": ["How many denied claims are there by payer?", "Paid amount by month", "Denial rate by payer"],
    "data_unavailable": ["Denial rate by payer", "Paid amount trend by month", "Top denial reason codes (CARC)"],
    "low_confidence": ["Paid amount by payer", "How many claims are there?", "Denial rate by payer"],
    "out_of_scope": ["Denial rate by payer", "Paid amount trend by month", "How many claims are there?"],
    "query_time_limit": ["Denial rate by payer", "Top denial reason codes (CARC) for one payer", "Paid amount by month"],
}
_CATEGORIES = {"out_of_scope", "phi_request", "data_unavailable", "ambiguous", "low_confidence", "unsupported", "policy",
               "query_time_limit"}


def abstain_part(category: str, reason: str, details: str | None = None) -> dict:
    category = category if category in _CATEGORIES else "out_of_scope"
    part = {"type": "abstain", "id": new_id("p_"), "category": category, "reason": reason.strip() or
            "I can't answer that reliably with this data.",
            "suggestions": [{"id": new_id("g_"), "text": t} for t in _ABSTAIN_SUGGESTIONS.get(category, [])[:3]]}
    if details:
        part["details"] = _scrub(details)
    return part


def outcome_parts(answer: AnalyzerAnswer, principal: Principal, downloads: DownloadRegistry, *,
                  elapsed_ms: int | None = None, question: str = "", ask_args: dict | None = None,
                  refuse_args: dict | None = None) -> tuple[list[dict], str]:
    if answer.kind == "refusal":
        category = answer.refusal_category or str((refuse_args or {}).get("category") or "")
        if category not in _CATEGORIES:
            category = "phi_request" if _PHI_ASK.search(question) or _PHI_ASK.search(answer.text or "") else "out_of_scope"
        return [abstain_part(category, answer.text or "")], "abstain"
    if answer.kind == "abstain":
        return [abstain_part("low_confidence", "I'm not confident enough to answer: the approaches I tried "
                                      "**disagreed**. Try narrowing the question (a payer, a date range or a metric "
                                      "definition).", details=answer.text)], "abstain"
    if answer.kind == "reply":
        return [{"type": "text", "id": new_id("p_"), "text": answer.text}], "stop"
    if answer.kind == "clarification":
        args = ask_args or {}
        choices = [{"id": str(c.get("id") or f"c{i}")[:64], "label": str(c.get("label") or "")[:200],
                    **({"description": str(c["description"])} if c.get("description") else {})}
                   for i, c in enumerate(args.get("choices") or []) if isinstance(c, dict) and c.get("label")]
        raw_questions = args.get("questions") or answer.questions
        questions = normalize_questions(raw_questions)
        lead_in = answer.text or str(args.get("question") or "") or "A few quick questions first:"
        if raw_questions and not questions:
            asked = [str(q.get("question") or "").strip() for q in raw_questions if isinstance(q, dict)]
            lead_in = " ".join([lead_in] + [q for q in asked if q and q != lead_in])[:500]
        part = {"type": "clarification", "id": new_id("p_"), "clarificationId": new_id("q_"),
                "question": lead_in, "allowFreeText": True}
        if questions:
            part["questions"] = questions
            choices = choices or [dict(o) for o in questions[0]["options"]]
            if questions[0].get("multiSelect"):
                part["multiSelect"] = True
        if choices:
            part["choices"] = choices[:8]
        return [part], "needs_input"
    if answer.kind != "answer":
        return answer_parts(answer, principal, downloads, elapsed_ms), "error"
    return answer_parts(answer, principal, downloads, elapsed_ms), "stop"


def answer_parts(answer: AnalyzerAnswer, principal: Principal, downloads: DownloadRegistry,
                 elapsed_ms: int | None = None) -> list[dict]:
    parts = []
    if answer.kind != "answer":
        return [{"type": "error", "id": new_id("p_"), "code": "query_failed", "title": "I couldn't answer that",
                 "message": "The analysis did not produce a verified result. Try rephrasing the question.",
                 "details": _scrub(answer.text), "retryable": True}]
    text = (answer.text or "").split("\nAssumptions: ")[0].strip() or "Here is the result."
    parts.append({"type": "text", "id": new_id("p_"), "text": text})
    sql_id = None
    if answer.sql:
        sql_id = new_id("p_")
        parts.append({"type": "code", "id": sql_id, "language": "sql", "code": answer.sql.strip(),
                      "title": "SQL", "role": "query", "collapsed": True, "rerunnable": False})
    shown = answer.table or {}
    names = list(shown.get("columns") or [])
    rows = [list(r) for r in (shown.get("rows") or [])]
    phi_cols = [n for n in names if is_phi_column(n)]
    if names:
        table_sql = str(shown.get("sql") or "").strip()
        if table_sql and table_sql != (answer.sql or "").strip():
            sql_id = new_id("p_")
            parts.append({"type": "code", "id": sql_id, "language": "sql", "code": table_sql,
                          "title": "Table SQL", "role": "query", "collapsed": True, "rerunnable": False})
        title = shown.get("title") or "Result"
        cols = columns_for(names, rows)
        sensitivity = "limited" if phi_cols else "deidentified"
        json_rows = [[_jsonable(v) for v in r] for r in rows]
        dl = downloads.put(principal, csv_filename(title), names, json_rows)
        table = {"type": "table", "id": new_id("p_"), "title": title, "columns": cols,
                 "rows": json_rows[:TABLE_PREVIEW_ROWS], "rowCount": len(rows),
                 "csvFileId": dl.id, "resultId": dl.id, "sensitivity": sensitivity,
                 "source": {"views": _views(table_sql or answer.sql or ""),
                            **({"elapsedMs": elapsed_ms} if elapsed_ms else {})}}
        if sql_id:
            table["sqlPartId"] = sql_id
        total_row_count = shown.get("total_row_count")
        if total_row_count is not None and total_row_count > len(rows):
            table["truncated"] = True
        parts.append(table)
        if len(rows) > TABLE_PREVIEW_ROWS:
            parts.append({"type": "file", "id": new_id("p_"), "fileId": dl.id, "name": dl.name,
                          "mime": "text/csv", "sizeBytes": len(dl.csv_bytes()), "rowCount": len(rows),
                          "previewable": True, "sensitivity": sensitivity})
        for choice in answer.charts:
            chart = chart_for(choice, cols, rows)
            if chart:
                chart["tablePartId"] = table["id"]
                parts.append(chart)
    if answer.assumptions:
        parts.append({"type": "callout", "id": new_id("p_"), "variant": "assumption", "title": "Assumptions",
                      "items": [{"id": new_id("a_"), "text": str(a), "editable": True} for a in answer.assumptions]})
    caveats = [w for w in (answer.warnings or []) if "redacted" not in str(w)]
    if names and table.get("truncated"):
        caveats.insert(0, f"The table and CSV show the first {len(rows):,} of {total_row_count:,} rows: the full "
                          "result is larger than the export limit. Narrow or aggregate the question for the rest.")
    if caveats:
        parts.append({"type": "callout", "id": new_id("p_"), "variant": "caveat", "title": "Check before using",
                      "items": [{"id": new_id("a_"), "text": str(w)} for w in caveats]})
    if phi_cols:
        parts.append({"type": "callout", "id": new_id("p_"), "variant": "phi_redaction", "title": "Identifiers hidden",
                      "items": [{"id": new_id("a_"), "text": f"`{c}` is redacted in this session."} for c in phi_cols]})
    return parts


def _scrub(text: str) -> str:
    text = re.sub(r"'[^']*'", "'…'", text or "")
    text = re.sub(r"\d{4,}", "…", text)
    return text[:300]


def branch_messages(messages: list[dict], parent_id: str | None, before_id: str | None) -> list[dict]:
    by_id = {m.get("id"): m for m in messages if isinstance(m, dict)}
    if parent_id:
        chain, seen, cur = [], set(), by_id.get(parent_id)
        while cur is not None and cur.get("id") not in seen:
            seen.add(cur.get("id"))
            chain.append(cur)
            cur = by_id.get(cur.get("parentId"))
        return chain
    flat = [m for m in messages if isinstance(m, dict)]
    cut = next((i for i, m in enumerate(flat) if before_id and m.get("id") == before_id), len(flat))
    return list(reversed(flat[:cut]))


def assistant_message_text(message: dict) -> str:
    return " ".join(str(p.get("text") or "").strip() for p in message.get("parts") or []
                    if isinstance(p, dict) and p.get("type") == "text").strip()


def shown_table(parts: list[dict], final_sql: str) -> dict | None:
    table = next((p for p in parts if p.get("type") == "table" and p.get("columns")), None)
    if table is None:
        return None
    columns = [str(c.get("key")) for c in table["columns"] if isinstance(c, dict)]
    rows = [list(r) for r in table.get("rows") or []]
    row_count = int(table.get("rowCount") or len(rows))
    sql_part = next((p for p in parts if p.get("id") == table.get("sqlPartId") and p.get("type") == "code"), None)
    return {"title": str(table.get("title") or "Result"), "sql": str((sql_part or {}).get("code") or final_sql),
            "columns": columns, "rows": rows, "row_count": row_count,
            "complete": row_count <= len(rows) and not table.get("truncated")}


def conversation_history(messages: list[dict], parent_id: str | None, before_id: str | None = None) -> list[dict]:
    chain = branch_messages(messages, parent_id, before_id)
    by_id = {m.get("id"): m for m in chain}
    turns = []
    for msg in chain:
        question = by_id.get(msg.get("parentId"))
        if msg.get("role") != "assistant" or msg.get("finishReason") != "stop" or question is None:
            continue
        parts = [p for p in msg.get("parts") or [] if isinstance(p, dict)]
        answer = assistant_message_text(msg)
        sql = next((str(p.get("code") or "") for p in parts if p.get("type") == "code" and p.get("role") == "query"), "")
        if answer:
            turns.append({"question": question.get("analyzerQuestion") or question.get("text") or "",
                          "answer": answer, "sql": sql,
                          "table": shown_table(parts, sql)})
        if len(turns) == MAX_HISTORY_TURNS:
            break
    return list(reversed(turns))
