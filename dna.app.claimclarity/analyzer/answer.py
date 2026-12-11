from __future__ import annotations

from dataclasses import dataclass, field


@dataclass
class AnalyzerAnswer:
    kind: str
    text: str = ""
    sql: str | None = None
    rows: list | None = None
    columns: list | None = None
    assumptions: list = field(default_factory=list)
    warnings: list = field(default_factory=list)
    lane: str = "gold"
    refused: bool = False
    refusal_category: str | None = None
    model: str = ""
    usage: dict = field(default_factory=dict)
    audit: list = field(default_factory=list)
    questions: list = field(default_factory=list)
    charts: list[dict] = field(default_factory=list)
    table: dict | None = None
