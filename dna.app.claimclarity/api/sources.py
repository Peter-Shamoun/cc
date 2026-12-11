from __future__ import annotations

import re

_VIEW = re.compile(r"\b((?:gold|lossless)\.[A-Za-z_][A-Za-z0-9_]*)")

VIEW_INFO: dict[str, tuple[str, str]] = {
    "gold.payment_835": ("Payments", "One row per 835 payment (check or EFT)."),
    "gold.claim_835": ("Claim payments", "One row per 835 claim payment: status, charged and paid amounts, payer."),
    "gold.line_835": ("Payment lines", "One row per 835 service line: procedure code, paid and allowed amounts."),
    "gold.adjustment_835": ("Adjustments", "One row per 835 adjustment: group, reason code (CARC) and amount."),
    "gold.claim_837": ("Submitted claims", "One row per submitted 837 claim: charges, payer, providers, diagnoses."),
    "gold.line_837": ("Submitted lines", "One row per submitted 837 service line: procedure code, units, charge."),
}


def views_in(text: str) -> list[str]:
    return list(dict.fromkeys(_VIEW.findall(text or "")))


def label_for(view: str) -> str:
    if view in VIEW_INFO:
        return VIEW_INFO[view][0]
    words = view.split(".", 1)[-1].replace("_", " ").strip()
    return words[:1].upper() + words[1:]


def sources_for(parts: list[dict], steps: list[dict]) -> list[dict]:
    found: dict[str, dict] = {}

    def add(view: str, role: str, step_id: str | None = None, part_id: str | None = None):
        src = found.setdefault(view, {"name": view, "role": role, "stepIds": [], "partIds": []})
        if role == "answer":
            src["role"] = "answer"
        if step_id and step_id not in src["stepIds"]:
            src["stepIds"].append(step_id)
        if part_id and part_id not in src["partIds"]:
            src["partIds"].append(part_id)

    for step in steps:
        if step.get("type") == "step.sql_running":
            for view in views_in(step.get("sql", "")):
                add(view, "explored", step_id=step.get("stepId"))
        elif step.get("type") == "step.explore" and _VIEW.fullmatch(str(step.get("target") or "")):
            add(step["target"], "explored", step_id=step.get("stepId"))
    table_views: dict[str, list[str]] = {}
    for part in parts:
        if part.get("type") == "code" and part.get("role") == "query":
            for view in views_in(part.get("code", "")):
                add(view, "answer", part_id=part.get("id"))
        elif part.get("type") == "table":
            views = list((part.get("source") or {}).get("views") or [])
            table_views[part["id"]] = views
            for view in views:
                add(view, "answer", part_id=part["id"])
        elif table_views and (part.get("type") == "chart"
                              or part.get("type") == "artifact" and part.get("kind") in ("chart", "report")):
            for view in next(reversed(table_views.values())):
                add(view, "answer", part_id=part.get("id"))
    ordered = sorted(found.values(), key=lambda s: s["role"] != "answer")
    out = []
    for i, src in enumerate(ordered, 1):
        item = {"id": f"src_{i}", "kind": "view", "name": src["name"], "label": label_for(src["name"]),
                "role": src["role"]}
        if src["name"] in VIEW_INFO:
            item["description"] = VIEW_INFO[src["name"]][1]
        if src["stepIds"]:
            item["stepIds"] = src["stepIds"]
        if src["partIds"]:
            item["partIds"] = src["partIds"]
        out.append(item)
    return out
