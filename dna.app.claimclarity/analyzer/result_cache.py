from __future__ import annotations

import threading
from collections import OrderedDict

MAX_CACHED_RESULTS = 256
MAX_CACHED_RESULT_ROWS = 2000

_results: OrderedDict[tuple, tuple[list, list, int | None]] = OrderedDict()
_results_lock = threading.Lock()


def result_key(customer: str, version: str, escalated: bool, row_limit: int, sql: str) -> tuple:
    return (customer, version, escalated, row_limit, " ".join(sql.split()))


def cached_result(key: tuple) -> tuple[list, list, int | None] | None:
    with _results_lock:
        result = _results.get(key)
        if result is not None:
            _results.move_to_end(key)
        return result


def store_result(key: tuple, columns: list, rows: list, total_row_count: int | None) -> None:
    if len(rows) > MAX_CACHED_RESULT_ROWS:
        return
    with _results_lock:
        _results[key] = (columns, rows, total_row_count)
        _results.move_to_end(key)
        while len(_results) > MAX_CACHED_RESULTS:
            _results.popitem(last=False)
