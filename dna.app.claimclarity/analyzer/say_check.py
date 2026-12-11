from __future__ import annotations

import re

from analyzer.result_facts import column_facts, integer_columns, is_number, numeric_columns, row_label

NUMBER_TOKEN = re.compile(r"(?<![\w.,])(?P<money>\$\s?)?(?P<digits>\d{1,3}(?:,\d{3})+|\d+)(?P<decimals>\.\d+)?"
                          r"(?:(?P<scale>[KMB])\b|\s?(?P<percent>%))?")
QUOTED = re.compile(r"\"[^\"]*\"|“[^”]*”")
IGNORED_AFTER = re.compile(r"(?:\b(?:top|first|carc|code|837|835|277)\s*|\b(?:co|pr|oa|pi)-)$", re.IGNORECASE)
SUPERLATIVE = re.compile(r"\b(largest|highest|biggest|most|lowest|smallest|least|leads|leading|tops)\b",
                         re.IGNORECASE)
SENTENCE_END = re.compile(r"(?<=[.!?])\s+")
TRANSACTION_SET_NUMBERS = ("835", "837", "277")
SCALES = {"K": 1e3, "M": 1e6, "B": 1e9}


def unsupported_statements(text: str, columns: list[str], all_rows: list, row_count: int) -> list[str]:
    return number_problems(text, columns, all_rows, row_count) + superlative_problems(text, columns, all_rows)


def number_problems(text: str, columns: list[str], all_rows: list, row_count: int) -> list[str]:
    quoted = [match.span() for match in QUOTED.finditer(text)]
    integer_only = {columns[index] for index in integer_columns(columns, all_rows)}
    candidates = [(columns[index], value) for row in all_rows for index, cell in enumerate(row)
                  if (value := cell_number(cell)) is not None]
    candidates += [(column, facts["sum"]) for column, facts in column_facts(columns, all_rows).items()]
    candidates.append((None, row_count))
    problems = []
    for match in NUMBER_TOKEN.finditer(text):
        if is_ignored(match, text, quoted):
            continue
        token = match.group(0).strip()
        matched_columns = {column for column, value in candidates if token_matches(match, value)}
        if not matched_columns:
            problems.append(f"{token} does not match any value in the result, a column sum or the row count")
        elif match.group("money") and None not in matched_columns and matched_columns <= integer_only:
            problems.append(f"{token} is a count in column {sorted(matched_columns)[0]}: write it without $")
    return problems


def cell_number(value) -> float | None:
    if is_number(value):
        return value
    if isinstance(value, str) and re.fullmatch(r"-?\d+(\.\d+)?", value.strip()):
        return float(value)
    return None


def is_ignored(match: re.Match, text: str, quoted: list[tuple[int, int]]) -> bool:
    start = match.start()
    if any(begin < start < end for begin, end in quoted) or IGNORED_AFTER.search(text[:start]):
        return True
    if match.group("money") or match.group("percent") or match.group("decimals") or match.group("scale"):
        return False
    digits = match.group("digits")
    if digits in TRANSACTION_SET_NUMBERS:
        return True
    return 0 <= int(digits.replace(",", "")) <= 31 or ("," not in digits and len(digits) == 4
                                                         and 1990 <= int(digits) <= 2100)


def token_matches(match: re.Match, cell: float) -> bool:
    written = float(match.group("digits").replace(",", "") + (match.group("decimals") or ""))
    places = len(match.group("decimals") or ".") - 1
    cell = abs(cell)
    if match.group("money"):
        scale = match.group("scale")
        if scale:
            return round(cell / SCALES[scale], places) == written
        return round(cell, places) == written
    if match.group("percent"):
        return round(cell * 100 if cell <= 1 else cell, places) == written
    return round(cell, places) == written


def superlative_problems(text: str, columns: list[str], all_rows: list) -> list[str]:
    numeric = numeric_columns(columns, all_rows)
    if not numeric:
        return []
    facts = column_facts(columns, all_rows)
    extremes = {index: (facts[columns[index]]["highest"]["value"], facts[columns[index]]["lowest"]["value"])
                for index in numeric}
    first_numeric = columns[numeric[0]]
    highest_label = ", ".join(str(value) for value in facts[first_numeric]["highest"]["row"].values())
    problems = []
    for sentence in SENTENCE_END.split(text):
        if not SUPERLATIVE.search(sentence):
            continue
        named = [(value, row) for row in all_rows for value in row_label(columns, row, numeric).values()
                 if isinstance(value, str) and len(value) >= 3 and value.lower() in sentence.lower()]
        if len({value for value, _ in named}) != 1:
            continue
        value = named[0][0]
        if any(row[index] in extremes[index] for _, row in named for index in numeric if row[index] is not None):
            continue
        problem = f"{value} is not the highest or lowest of any column; highest {first_numeric} is {highest_label}"
        if problem not in problems:
            problems.append(problem)
    return problems
