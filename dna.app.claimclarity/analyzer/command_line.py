from __future__ import annotations

import argparse
import json
import shlex

from analyzer.tools import ToolError


class CommandLineError(ToolError):
    pass


class _Parser(argparse.ArgumentParser):
    def error(self, message):
        raise CommandLineError(f"{message}. Usage: {self.format_usage().strip().removeprefix('usage: ')}")

    def exit(self, status=0, message=None):
        raise CommandLineError((message or "invalid command").strip())


def _parser() -> _Parser:
    parser = _Parser(prog="claimclarity", add_help=False, description="B1 analyzer commands")
    commands = parser.add_subparsers(dest="command", required=True, parser_class=_Parser)
    sql = commands.add_parser("sql", add_help=False)
    sql.add_argument("sql")
    sql.add_argument("--why")
    lookup = commands.add_parser("lookup", add_help=False)
    lookup.add_argument("dimension")
    lookup.add_argument("text")
    commands.add_parser("escalate", add_help=False).add_argument("reason")
    commands.add_parser("coverage", add_help=False)
    commands.add_parser("list", add_help=False)
    commands.add_parser("describe", add_help=False).add_argument("relation")
    answer = commands.add_parser("answer", add_help=False)
    answer.add_argument("--sql", required=True)
    answer.add_argument("--table")
    answer.add_argument("--table-sql", dest="table_sql")
    answer.add_argument("--table-title", dest="table_title")
    answer.add_argument("--chart")
    commands.add_parser("say", add_help=False).add_argument("text")
    commands.add_parser("refuse", add_help=False).add_argument("reason")
    commands.add_parser("reply", add_help=False).add_argument("text")
    ask = commands.add_parser("ask", add_help=False)
    ask.add_argument("question", nargs="?")
    ask.add_argument("--questions")
    return parser


PARSER = _parser()
PROSE_ARGUMENTS = ("text", "reason", "question", "table_title", "why")


def parse_command_line(line: str) -> tuple[str, dict]:
    try:
        words = shlex.split(line or "")
    except ValueError as exc:
        raise CommandLineError(f"could not split the command line: {exc}. Quote each argument; put SQL in double "
                               "quotes and JSON in single quotes") from None
    if not words:
        raise CommandLineError("empty command line")
    parsed = vars(PARSER.parse_args(words))
    command = parsed.pop("command")
    arguments = {key: value for key, value in parsed.items() if value is not None}
    for prose_argument in PROSE_ARGUMENTS:
        if prose_argument in arguments:
            arguments[prose_argument] = arguments[prose_argument].replace("\\$", "$").replace("\\`", "`")
    for json_argument in ("questions", "chart"):
        if json_argument in arguments:
            try:
                arguments[json_argument] = json.loads(arguments[json_argument])
            except json.JSONDecodeError as exc:
                raise CommandLineError(f"--{json_argument} is not valid JSON: {exc.msg}") from None
    return command, arguments
