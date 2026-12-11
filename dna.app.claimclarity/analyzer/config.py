from __future__ import annotations

import os
from dataclasses import dataclass

from analyzer.sql_guard import MAX_FINAL_ANSWER_ROW_LIMIT

TABLE_PREVIEW_ROWS = 50


@dataclass(frozen=True)
class AnalyzerConfig:
    max_tool_calls: int = 12
    row_limit: int = 1000
    final_row_limit: int = MAX_FINAL_ANSWER_ROW_LIMIT
    rows_shown_to_model: int = 20
    concurrent_queries_per_question: int = 2
    time_limit_seconds: float = float(os.environ.get("CLAIMCLARITY_QUERY_TIME_LIMIT_SECONDS", "25"))
