from __future__ import annotations

import re
from dataclasses import dataclass

from analyzer.prompt_files import fill_prompt


@dataclass(frozen=True)
class TenantContext:
    customer_id: str
    customer_name: str
    aliases: tuple[str, ...] = ()

    def __post_init__(self):
        if not re.fullmatch(r"[a-z][a-z0-9_]{1,39}", self.customer_id):
            raise ValueError("invalid trusted customer id")
        if not self.customer_name.strip():
            raise ValueError("trusted customer name is required")

    def system_block(self) -> dict:
        return {"text": fill_prompt("shared/tenant_context.md", customer_id=self.customer_id,
                                   customer_name=self.customer_name, aliases=", ".join(self.aliases) or "none")}


CUSTOMER_CONTEXTS = {
    "labcorp": TenantContext("labcorp", "Labcorp", ("LabCorp", "Lab Corp")),
    "brli": TenantContext("brli", "BRLI", ("BioReference", "BioReference Laboratories")),
    "soniccpl": TenantContext("soniccpl", "SONICCPL", ("Sonic CPL",)),
    "mock": TenantContext("mock", "Mock lab"),
}


def tenant_for_customer(customer: str) -> TenantContext:
    if customer not in CUSTOMER_CONTEXTS:
        raise ValueError("authenticated customer has no configured analyst identity")
    return CUSTOMER_CONTEXTS[customer]
