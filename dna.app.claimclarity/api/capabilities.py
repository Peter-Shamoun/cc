from __future__ import annotations

from api.feedback import REASONS as FEEDBACK_REASONS

REMOVED_RUN_OPTION_KEYS = ("strategy", "model")


def capabilities(contract_version: str, demo: bool, sql_literal_masking: str = "phi") -> dict:
    return {"contractVersion": contract_version, "demo": demo,
            "feedbackReasons": FEEDBACK_REASONS,
            "sqlLiteralMasking": sql_literal_masking,
            "pinArchive": True}
