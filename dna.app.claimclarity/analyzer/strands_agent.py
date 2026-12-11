from __future__ import annotations

import json
import logging
import os
import threading
import time
from datetime import date
from typing import Any, Protocol

from strands import Agent
from strands.tools.executors import ConcurrentToolExecutor
from strands.tools.tools import PythonAgentTool

from analyzer.sql_guard import GuardError

from analyzer.answer import AnalyzerAnswer
from analyzer.b1_commands import B1_CONFIG, FINAL_COMMANDS, B1Run
from analyzer.briefing import history_messages, question_message, static_system_prompt
from analyzer.command_line import parse_command_line
from analyzer.config import AnalyzerConfig
from analyzer.prompt_files import load_prompt
from analyzer.gold_schema import data_coverage_line, gold_schema_block
from analyzer.tools import ToolError

log = logging.getLogger(__name__)

MAXIMUM_AGENT_TURNS = 2 * B1_CONFIG.max_tool_calls + 6
FINISH_NOW_TURNS = 3
FINISH_NOW_INSTRUCTION = load_prompt("agent/finish_now.md")
CACHE_POINT = {"cachePoint": {"type": "default"}}
ANALYZER_TRACE_FILE_ENV = "CLAIMCLARITY_ANALYZER_TRACE_FILE"

COMMAND_TOOL_NAME = "claimclarity"
COMMAND_TOOL_SPEC = {
    "name": COMMAND_TOOL_NAME,
    "description": "Run one analyzer command line (the commands are listed in your instructions), e.g. "
                   "sql \"SELECT ...\". Returns the command's JSON result or ERROR: <message>.",
    "inputSchema": {"json": {"type": "object", "properties": {"command": {
        "type": "string", "description": "One command line, quoted as in a shell"}}, "required": ["command"],
        "additionalProperties": False}},
}


class ToolCallObserver(Protocol):
    def tool_call_started(self, command: str, arguments: dict) -> Any: ...

    def tool_call_finished(self, started_call: Any, result_text: str) -> None: ...


class RunCancelled(Exception):
    pass


class B1Abandoned(Exception):
    pass


class CommandHold:
    def __init__(self):
        self._decided = threading.Event()
        self._lock = threading.Lock()
        self._cancel_agent = None
        self.abandoned = False

    def attach_agent(self, cancel_agent) -> None:
        with self._lock:
            self._cancel_agent = cancel_agent
            abandoned = self.abandoned
        if abandoned:
            cancel_agent()

    def release(self) -> None:
        self._decided.set()

    def abandon(self) -> None:
        with self._lock:
            if self._decided.is_set():
                return
            self.abandoned = True
            cancel_agent = self._cancel_agent
        self._decided.set()
        if cancel_agent is not None:
            cancel_agent()

    def wait_until_decided(self) -> bool:
        self._decided.wait()
        return not self.abandoned


def _result(tool_use: dict, text: str, ok: bool) -> dict:
    return {"toolUseId": tool_use["toolUseId"], "status": "success" if ok else "error", "content": [{"text": text}]}


def command_tool(run: B1Run, observer: ToolCallObserver, cancelled: threading.Event,
                 on_final_recorded, command_hold: CommandHold | None = None) -> PythonAgentTool:
    created = time.perf_counter()
    first_command_seen = threading.Event()

    def call(tool_use: dict, **_invocation_state) -> dict:
        arrived = time.perf_counter()
        if command_hold is not None and not command_hold.wait_until_decided():
            return _result(tool_use, "ERROR: this run was replaced by another answer", ok=False)
        if not first_command_seen.is_set():
            first_command_seen.set()
            log.info("b1: first command after %d ms, then held %d ms for the gates",
                     (arrived - created) * 1000, (time.perf_counter() - arrived) * 1000)
        if cancelled.is_set():
            return _result(tool_use, "ERROR: the user stopped this run", ok=False)
        line = (tool_use.get("input") or {}).get("command")
        try:
            if not isinstance(line, str):
                raise ToolError("claimclarity needs one string argument, command")
            command, arguments = parse_command_line(line)
        except ToolError as exc:
            return _result(tool_use, f"ERROR: {exc}", ok=False)
        started_call = observer.tool_call_started(command, arguments)
        if cancelled.is_set():
            return _result(tool_use, "ERROR: the user stopped this run", ok=False)
        try:
            result = run.run_command(command, dict(arguments))
        except (ToolError, GuardError) as exc:
            text = f"ERROR: {exc}"
            observer.tool_call_finished(started_call, text)
            return _result(tool_use, text, ok=False)
        text = json.dumps(result, default=str)
        observer.tool_call_finished(started_call, text)
        if command in FINAL_COMMANDS:
            on_final_recorded()
        return _result(tool_use, text, ok=True)

    return PythonAgentTool(COMMAND_TOOL_NAME, COMMAND_TOOL_SPEC, call)


def build_agent(model, run: B1Run, observer: ToolCallObserver, cancelled: threading.Event,
                config: AnalyzerConfig = B1_CONFIG, history: list[dict] = (),
                command_hold: CommandHold | None = None) -> Agent:
    agent_holder: dict[str, Agent] = {}
    agent = Agent(model=model, tools=[command_tool(run, observer, cancelled, lambda: agent_holder["agent"].cancel(),
                                                   command_hold)],
                  system_prompt=[{"text": static_system_prompt(config, gold_schema_block(run.tools))}, CACHE_POINT,
                                 run.tenant_context.system_block()],
                  messages=history_messages(list(history)),
                  tool_executor=ConcurrentToolExecutor(), callback_handler=None)
    agent_holder["agent"] = agent
    return agent


def answer_question(question: str, *, opener, model, model_label: str, observer: ToolCallObserver,
                    cancelled: threading.Event, today: date, config: AnalyzerConfig = B1_CONFIG,
                    history: list[dict] = (), run: B1Run | None = None, answer_style: str | None = None,
                    previous_answer: str = "", command_hold: CommandHold | None = None) -> AnalyzerAnswer:
    run = run or B1Run(opener, config, previous_turn=history[-1] if history else None, question=question)
    agent = build_agent(model, run, observer, cancelled, config, history, command_hold)
    if command_hold is not None:
        command_hold.attach_agent(agent.cancel)
    started = time.perf_counter()
    first_message = question_message(question, today, data_coverage_line(run.tools), answer_style, previous_answer)
    try:
        result = agent([{"text": first_message}], cancel_signal=cancelled,
                       limits={"turns": MAXIMUM_AGENT_TURNS})
        if command_hold is not None and command_hold.abandoned and not cancelled.is_set():
            raise B1Abandoned(run_usage(result, time.perf_counter() - started))
        if run.final is None and not cancelled.is_set():
            log.warning("analyzer stopped without a final command (%s); asking it to finish", result.stop_reason)
            result = agent([{"text": FINISH_NOW_INSTRUCTION}], cancel_signal=cancelled,
                           limits={"turns": FINISH_NOW_TURNS})
    finally:
        write_trace(agent, question, run)
    if cancelled.is_set():
        raise RunCancelled()
    answer = run.final_answer(model_label)
    answer.usage = run_usage(result, time.perf_counter() - started)
    usage = answer.usage
    log.info("b1: done turns=%d wall_ms=%d model_ms=%d tokens in=%d out=%d cache_read=%d cache_write=%d",
             usage["turns"], usage["wall_seconds"] * 1000, usage["model_ms"], usage["input_tokens"],
             usage["output_tokens"], usage["cache_read_input_tokens"], usage["cache_write_input_tokens"])
    return answer


def write_trace(agent: Agent, question: str, run: B1Run) -> None:
    path = os.environ.get(ANALYZER_TRACE_FILE_ENV)
    if not path:
        return
    final = run.final
    record = {"at": time.strftime("%Y-%m-%dT%H:%M:%S"), "question": question, "system_prompt": agent.system_prompt,
              "messages": agent.messages,
              "final": None if final is None else {"kind": final.kind, "text": final.text, "sql": final.sql,
                                                   "rows_the_user_sees": (final.shown_digest or {}).get("all_rows")}}
    descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
    with os.fdopen(descriptor, "a") as trace:
        trace.write(json.dumps(record, default=str) + "\n")
    log.info("b1: trace written to %s", path)


def run_usage(result, wall_seconds: float) -> dict:
    usage = dict(result.metrics.accumulated_usage or {})
    return {"input_tokens": int(usage.get("inputTokens") or 0), "output_tokens": int(usage.get("outputTokens") or 0),
            "cache_read_input_tokens": int(usage.get("cacheReadInputTokens") or 0),
            "cache_write_input_tokens": int(usage.get("cacheWriteInputTokens") or 0),
            "model_ms": int((result.metrics.accumulated_metrics or {}).get("latencyMs") or 0),
            "turns": int(result.metrics.cycle_count), "wall_seconds": round(wall_seconds, 3),
            "stop_reason": str(result.stop_reason)}
