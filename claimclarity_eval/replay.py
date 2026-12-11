"""Replay analyzer command lines against the synthetic lake with the real product code (no model).

Each command goes through exactly what analyzer.strands_agent.command_tool does: parse_command_line, then
B1Run.run_command, then json.dumps(result, default=str) or "ERROR: <message>". The printed tool result is the exact
text the model would receive. If a final command was recorded, the user-visible parts are built with
B1Run.final_answer and api.mapping.outcome_parts, as the API does.

    .venv/bin/python replay.py --commands-file cases/x.txt [--question "..."] [--live-tap] [--follow-up "..."]
    .venv/bin/python replay.py 'coverage' 'sql "SELECT count(*) FROM gold.claim_835"'
    .venv/bin/python replay.py --print-system-prompt
    .venv/bin/python replay.py --print-first-message "Which payers are denying the most?"

Command files: one command line per line; a line ending in a backslash continues on the next line; lines starting
with # and blank lines are skipped.

Limits: CLAIMCLARITY_QUERY_TIME_LIMIT_SECONDS / CLAIMCLARITY_QUERY_SECONDS_PER_QUESTION are read when analyzer.config /
analyzer.tools are imported. Like api/server.py, this sets them to 60 / 180 unless the environment (or the
--query-time-limit-seconds / --query-seconds-per-question flags) already sets them.
"""
from __future__ import annotations

import argparse
import dataclasses
import hashlib
import json
import os
import sys
import threading
import time
from datetime import date
from pathlib import Path

HERE = Path(__file__).resolve().parent
DEFAULT_PRODUCT_DIRECTORY = Path("/home/user/cc/dna.app.claimclarity")
DEFAULT_LAKE = HERE / "lake"
DEFAULT_TODAY = "2026-12-11"
SERVER_DEFAULT_LIMITS = {"CLAIMCLARITY_QUERY_TIME_LIMIT_SECONDS": "60", "CLAIMCLARITY_QUERY_SECONDS_PER_QUESTION": "180"}


def parse_arguments(argv=None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("commands", nargs="*", help="command lines, e.g. 'sql \"SELECT 1\"'")
    parser.add_argument("--commands-file", type=Path)
    parser.add_argument("--product-dir", type=Path, default=DEFAULT_PRODUCT_DIRECTORY,
                        help="product tree put first on sys.path")
    parser.add_argument("--lake", type=Path, default=DEFAULT_LAKE)
    parser.add_argument("--question", default="", help="the user question of this turn (B1Run, outcome_parts)")
    parser.add_argument("--history-file", type=Path,
                        help="JSON list of earlier turns {question, answer, sql, table} as api.mapping."
                             "conversation_history returns them; the last one is B1Run's previous_turn")
    parser.add_argument("--today", default=DEFAULT_TODAY)
    parser.add_argument("--session-memory-limit", help="DuckDB memory_limit of the session, e.g. 300MB "
                                                       "(the snapshot lake's LakeViews default is 2GB)")
    parser.add_argument("--query-time-limit-seconds", help="sets CLAIMCLARITY_QUERY_TIME_LIMIT_SECONDS")
    parser.add_argument("--query-seconds-per-question", help="sets CLAIMCLARITY_QUERY_SECONDS_PER_QUESTION")
    parser.add_argument("--live-tap", action="store_true",
                        help="also feed every command through api.live.LiveTap and print the UI events")
    parser.add_argument("--follow-up", help="after a recorded final: build the stored assistant message, take "
                                            "conversation_history from it, and print what the prior-result gate, "
                                            "the clarify gate and B1 would receive for this follow-up question")
    parser.add_argument("--print-system-prompt", action="store_true")
    parser.add_argument("--print-first-message", metavar="QUESTION")
    parser.add_argument("--json-output", type=Path, help="also write the structured record here")
    return parser.parse_args(argv)


def apply_limits_and_path(options: argparse.Namespace) -> dict:
    if options.query_time_limit_seconds:
        os.environ["CLAIMCLARITY_QUERY_TIME_LIMIT_SECONDS"] = options.query_time_limit_seconds
    if options.query_seconds_per_question:
        os.environ["CLAIMCLARITY_QUERY_SECONDS_PER_QUESTION"] = options.query_seconds_per_question
    for name, value in SERVER_DEFAULT_LIMITS.items():
        os.environ.setdefault(name, value)
    if "analyzer" in sys.modules:
        raise SystemExit("analyzer was imported before the limits were set")
    sys.path.insert(0, str(options.product_dir.resolve()))
    return {name: os.environ[name] for name in SERVER_DEFAULT_LIMITS}


def harness_opener(lake: Path, session_memory_limit: str | None):
    """SnapshotOpener whose sessions skip `LOAD httpfs` (not installed here, and only needed for S3) and optionally
    use another DuckDB memory limit. Everything else is the product's open_hardened_connection."""
    from analyzer.opener import SessionHandle, SnapshotOpener
    from claimclarity_lake.session import open_hardened_connection

    class HarnessSnapshotOpener(SnapshotOpener):
        def open(self, escalate: bool) -> SessionHandle:
            views = dataclasses.replace(self.lake.session_views(escalate), extensions_to_load=(),
                                        **({"session_memory_limit": session_memory_limit}
                                           if session_memory_limit else {}))
            return SessionHandle(self.customer, self.user, self.version, open_hardened_connection(views, escalate))

    return HarnessSnapshotOpener(lake)


def read_command_lines(options: argparse.Namespace) -> list[str]:
    lines = list(options.commands)
    if options.commands_file:
        pending = ""
        for raw in options.commands_file.read_text().splitlines():
            if not pending and (not raw.strip() or raw.lstrip().startswith("#")):
                continue
            if raw.endswith("\\"):
                pending += raw[:-1] + "\n"
                continue
            lines.append(pending + raw)
            pending = ""
        if pending:
            lines.append(pending)
    return lines


def tool_result_text(run, line: str, observer) -> tuple[str, str | None, dict | None]:
    """The exact text analyzer.strands_agent.command_tool returns to the model for this command line."""
    from analyzer.command_line import parse_command_line
    from analyzer.sql_guard import GuardError
    from analyzer.tools import ToolError
    try:
        command, arguments = parse_command_line(line)
    except ToolError as exc:
        return f"ERROR: {exc}", None, None
    started_call = observer.tool_call_started(command, arguments) if observer else None
    try:
        result = run.run_command(command, dict(arguments))
    except (ToolError, GuardError) as exc:
        text = f"ERROR: {exc}"
        if observer:
            observer.tool_call_finished(started_call, text)
        return text, command, arguments
    text = json.dumps(result, default=str)
    if observer:
        observer.tool_call_finished(started_call, text)
    return text, command, arguments


def user_view(parts: list[dict], finish_reason: str) -> dict:
    view = {"finish_reason": finish_reason, "parts": []}
    for part in parts:
        kind = part.get("type")
        if kind == "table":
            view["parts"].append({
                "type": "table", "title": part["title"],
                "columns": [{"key": c["key"], "label": c["label"], "type": c["type"], **({"format": c["format"]}
                                                                                       if "format" in c else {})}
                            for c in part["columns"]],
                "rowCount": part["rowCount"], "rows_in_table_part": len(part["rows"]), "rows": part["rows"],
                **({"truncated": True} if part.get("truncated") else {})})
        elif kind == "chart":
            plot = part["plot"]
            view["parts"].append({"type": "chart", "kind": plot["kind"], "title": plot["title"], "x": plot["x"],
                                  "y": plot["y"], "series": plot.get("series"), "points": len(plot["data"]),
                                  "alt": part.get("alt")})
        elif kind == "file":
            view["parts"].append({"type": "file", "name": part["name"], "mime": part["mime"],
                                  "rowCount": part["rowCount"]})
        elif kind == "code":
            view["parts"].append({"type": "code", "title": part["title"], "code": part["code"]})
        else:
            view["parts"].append({key: value for key, value in part.items() if key not in ("id",)})
    return view


def print_user_view(view: dict) -> None:
    print(f"\n######## WHAT THE USER SEES (outcome_parts, finish_reason={view['finish_reason']})")
    for part in view["parts"]:
        kind = part.get("type")
        if kind == "text":
            print(f"[text] {part['text']}")
        elif kind == "code":
            print(f"[code: {part['title']}] {' '.join(part['code'].split())[:300]}")
        elif kind == "table":
            print(f"[table] title={part['title']!r} rowCount={part['rowCount']} rows_in_table_part="
                  f"{part['rows_in_table_part']}{' truncated' if part.get('truncated') else ''}")
            print("  columns: " + ", ".join(f"{c['key']} -> {c['label']!r} ({c['type']}{', ' + c['format'] if 'format' in c else ''})"
                                           for c in part["columns"]))
            for number, row in enumerate(part["rows"], start=1):
                print(f"  {number:>3}: {json.dumps(row, default=str)}")
        elif kind == "file":
            print(f"[file] CSV part present: {part['name']} ({part['rowCount']} rows)")
        elif kind == "chart":
            print(f"[chart] kind={part['kind']} title={part['title']!r} x={part['x']} y={part['y']} "
                  f"series={part['series']} points={part['points']}")
            print(f"        alt={part['alt']!r}")
        else:
            print(f"[{kind}] {json.dumps(part, default=str)}")


def stored_messages(question: str, parts: list[dict], finish_reason: str) -> list[dict]:
    """The conversation as api/app.py stores it: the user message, then the assistant message with its parts."""
    return [{"id": "m_user_1", "role": "user", "text": question, "analyzerQuestion": question},
            {"id": "m_assistant_1", "role": "assistant", "parentId": "m_user_1", "finishReason": finish_reason,
             "parts": parts}]


def first_message(question, today):
    from analyzer.briefing import question_message
    try:
        return question_message(question, today)
    except TypeError:
        return question_message(question, today, '<coverage line>')


def print_follow_up_inputs(question: str, parts: list[dict], finish_reason: str, follow_up: str, today: date,
                           tenant) -> dict:
    from analyzer.briefing import history_messages, question_message
    from analyzer.clarify_gate import gate_is_skipped, gate_user_message as clarify_gate_message
    from analyzer.prior_result_gate import earlier_tables, gate_user_message as prior_gate_message
    from api.mapping import conversation_history
    history = conversation_history(stored_messages(question, parts, finish_reason), "m_assistant_1")
    tables = earlier_tables(history)
    prior_message = prior_gate_message(follow_up, tables) if tables else None
    skipped = gate_is_skipped(follow_up, history, None)
    clarify_message = clarify_gate_message(follow_up, history, today, not skipped)
    b1_messages = history_messages(history) + [{"role": "user", "content": [{"text": first_message(follow_up, today)}]}]
    print(f"\n######## FOLLOW-UP {follow_up!r}")
    print(f"conversation_history: {len(history)} turn(s); table rows kept per turn: "
          f"{[len((turn.get('table') or {}).get('rows') or []) for turn in history]}, row_count: "
          f"{[(turn.get('table') or {}).get('row_count') for turn in history]}")
    print("\n--- prior-result gate user message (analyzer.prior_result_gate.gate_user_message):")
    print(prior_message if prior_message is not None else "(gate does not apply: no earlier table)")
    print(f"\n--- clarify gate user message (measurement clarification skipped: {skipped or 'no'}):")
    print(clarify_message)
    print("\n--- B1 messages (history_messages + first message):")
    for message in b1_messages:
        print(f"[{message['role']}] {message['content'][0]['text']}")
    return {"history": history, "prior_result_gate_message": prior_message, "clarify_gate_message": clarify_message,
            "b1_messages": b1_messages}


def main(argv=None) -> None:
    options = parse_arguments(argv)
    limits = apply_limits_and_path(options)
    from analyzer.b1_commands import B1_CONFIG, B1Run
    from analyzer.briefing import question_message, static_system_prompt
    from analyzer.gold_schema import gold_schema_block
    from analyzer.tools import MAX_TOTAL_QUERY_SECONDS_PER_SESSION
    today = date.fromisoformat(options.today)
    opener = harness_opener(options.lake, options.session_memory_limit)
    history = json.loads(options.history_file.read_text()) if options.history_file else []
    run = B1Run(opener, B1_CONFIG, previous_turn=history[-1] if history else None, question=options.question)
    record: dict = {"product_dir": str(options.product_dir), "lake": str(options.lake), "limits": {
        **limits, "config.time_limit_seconds": B1_CONFIG.time_limit_seconds,
        "tools.MAX_TOTAL_QUERY_SECONDS_PER_SESSION": MAX_TOTAL_QUERY_SECONDS_PER_SESSION,
        "session_memory_limit": options.session_memory_limit or "2GB (LakeViews default)"},
        "question": options.question, "commands": []}
    print(f"# product {options.product_dir} | lake {options.lake} | per-query {B1_CONFIG.time_limit_seconds:g} s | "
          f"per-question {MAX_TOTAL_QUERY_SECONDS_PER_SESSION:g} s | memory {record['limits']['session_memory_limit']}")
    if options.print_system_prompt:
        system_prompt = (static_system_prompt(B1_CONFIG, gold_schema_block(run.tools)) + "\n"
                         + run.tenant_context.system_block()["text"])
        record["system_prompt_sha256"] = hashlib.sha256(system_prompt.encode()).hexdigest()
        print("######## SYSTEM PROMPT (static block, then the tenant block; production sends them as two system "
              f"content blocks with a cache point between) sha256={record['system_prompt_sha256']}")
        print(system_prompt)
    if options.print_first_message is not None:
        print("######## FIRST USER MESSAGE")
        print(question_message(options.print_first_message, today))
    tap_events: list[dict] = []
    tap = None
    if options.live_tap:
        from api.live import LiveTap
        tap = LiveTap(tap_events.append, cancelled=threading.Event(), started=time.perf_counter())
    for number, line in enumerate(read_command_lines(options), start=1):
        events_before = len(tap_events)
        started = time.perf_counter()
        text, command, arguments = tool_result_text(run, line, tap)
        seconds = time.perf_counter() - started
        entry = {"command_line": line, "command": command, "tool_result": text, "seconds": round(seconds, 3),
                 "query_seconds_used_after": round(run.tools.query_seconds_used, 3)}
        print(f"\n======== [{number}] {line}")
        print(f"-------- tool result to the model ({len(text)} chars, {seconds:.3f} s, query seconds used "
              f"{run.tools.query_seconds_used:.1f}):")
        print(text)
        if tap is not None:
            entry["live_tap_events"] = tap_events[events_before:]
            print("-------- LiveTap events:")
            for event in entry["live_tap_events"]:
                print("  " + json.dumps(event, default=str))
        record["commands"].append(entry)
    if run.final is not None:
        from api.mapping import outcome_parts
        from api.store import DownloadRegistry, Principal
        answer = run.final_answer("replay")
        if tap is not None:
            events_before = len(tap_events)
            tap.finish(answer)
            record["live_tap_finish_events"] = tap_events[events_before:]
            print("\n-------- LiveTap.finish events:")
            for event in record["live_tap_finish_events"]:
                print("  " + json.dumps(event, default=str))
        parts, finish_reason = outcome_parts(answer, Principal(run.tools.session.customer, "analyst"),
                                             DownloadRegistry(), question=options.question)
        record["final"] = {"kind": run.final.kind, "text": run.final.text, "sql": run.final.sql,
                           "table_sql": run.final.table_sql, "chart": getattr(run.final, "charts", None) or getattr(run.final, "chart", None)}
        record["user_view"] = user_view(parts, finish_reason)
        print_user_view(record["user_view"])
        if options.follow_up:
            record["follow_up"] = print_follow_up_inputs(options.question, parts, finish_reason, options.follow_up,
                                                         today, run.tenant_context)
    elif options.follow_up:
        print("\n(no final recorded, so no follow-up inputs)")
    run.tools.session.con.close()
    if options.json_output:
        options.json_output.write_text(json.dumps(record, indent=2, default=str) + "\n")


if __name__ == "__main__":
    main()
