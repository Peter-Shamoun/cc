from __future__ import annotations

from datetime import date

from analyzer.config import TABLE_PREVIEW_ROWS, AnalyzerConfig
from analyzer.prompt_files import fill_prompt, load_prompt

ANSWER_STYLES = ("concise", "detailed")


def static_system_prompt(config: AnalyzerConfig, gold_schema: str) -> str:
    return fill_prompt(
        "agent/system_prompt.md",
        role=load_prompt("agent/role.md"), tool_rules=load_prompt("agent/tool_rules.md"),
        safety_rules=load_prompt("agent/safety_rules.md"), procedure=load_prompt("agent/procedure.md"),
        business_definitions=load_prompt("shared/business_definitions.md"), gold_schema=gold_schema.strip(),
        clarify=load_prompt("agent/clarify.md"),
        reply=load_prompt("agent/reply.md"), follow_up=load_prompt("agent/follow_up.md"),
        table=fill_prompt("agent/table.md", table_preview_rows=TABLE_PREVIEW_ROWS), why=load_prompt("agent/why.md"),
        result_limits=fill_prompt("agent/result_limits.md", row_limit=f"{config.row_limit:,}",
                                  final_row_limit=f"{config.final_row_limit:,}",
                                  rows_shown_to_model=config.rows_shown_to_model),
        chart=load_prompt("agent/chart.md"), cli=load_prompt("agent/cli.md"),
        max_tool_calls=config.max_tool_calls) + "\n"


def answer_style_block(answer_style: str | None, previous_answer: str = "") -> str:
    if answer_style not in ANSWER_STYLES:
        return ""
    instruction = load_prompt(f"agent/answer_style_{answer_style}.md")
    earlier = f"\nYour earlier answer:\n{previous_answer.strip()}\n" if previous_answer.strip() else ""
    return f"\n{instruction}\n{earlier}"


def question_message(question: str, today: date, data_coverage: str, answer_style: str | None = None,
                     previous_answer: str = "") -> str:
    return (f"Today is {today.isoformat()}. {data_coverage}\n\nUser question: {question}\n"
            + answer_style_block(answer_style, previous_answer))


def history_messages(history: list[dict]) -> list[dict]:
    messages = []
    for turn in history:
        answer = turn["answer"] + (f"\nFinal SQL:\n{turn['sql']}" if turn.get("sql") else "")
        messages += [{"role": "user", "content": [{"text": f"Earlier question: {turn['question']}"}]},
                     {"role": "assistant", "content": [{"text": answer}]}]
    return messages
