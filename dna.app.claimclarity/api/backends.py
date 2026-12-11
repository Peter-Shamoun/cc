from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol

from analyzer.opener import QueryServiceOpener, SessionHandle
from analyzer.tools import ToolError
from analyzer.tenant_context import TenantContext, tenant_for_customer

from api.live import masked_escalation_reason
from api.store import Principal


class AuthError(Exception):
    pass


ESCALATION_REASON_MAX_CHARACTERS = 300


class ReasonedEscalationOpener:
    def __init__(self, inner, on_escalation_granted=None):
        self.inner = inner
        self.on_escalation_granted = on_escalation_granted
        self.escalation_reason: str | None = None

    @property
    def escalated(self) -> bool:
        return self.escalation_reason is not None

    def open(self, escalate: bool) -> SessionHandle:
        if escalate and not self.escalated:
            raise ToolError("lossless.* needs a stated reason: call request_escalation with one")
        return self.inner.open(escalate)

    def open_escalated(self, reason: str) -> SessionHandle:
        masked_reason = masked_escalation_reason(reason, ESCALATION_REASON_MAX_CHARACTERS)
        if not masked_reason:
            raise ToolError("request_escalation requires a reason")
        handle = self.inner.open(True)
        self.escalation_reason = masked_reason
        if self.on_escalation_granted is not None:
            self.on_escalation_granted(masked_reason)
        return handle


@dataclass
class AuthContext:
    principal: Principal
    opener: object
    email: str | None = None
    role: str = "analyst"
    tenant_context: TenantContext | None = None


class AuthBackend(Protocol):
    mode: str

    def authenticate(self, token: str, request_id: str) -> AuthContext: ...

    def sign_out(self, token: str) -> None:
        ...


CUSTOMER_DISPLAY_NAMES = {"labcorp": "Labcorp (real data)", "brli": "BRLI (de-identified data)",
                          "soniccpl": "SONICCPL (de-identified data)", "mock": "Mock lab (synthetic data)"}


def customer_display_name(customer: str) -> str:
    return CUSTOMER_DISPLAY_NAMES.get(customer, customer)


class StartupCustomerAuth:
    mode = "startup_customer"

    def __init__(self, query_service, customer: str):
        self.query_service = query_service
        self.customer = customer
        self.user = f"analyst@{customer}.example"

    def authenticate(self, token: str, request_id: str) -> AuthContext:
        return AuthContext(Principal(self.customer, self.user),
                           QueryServiceOpener(self.query_service, self.customer, self.user, request_id=request_id),
                           email=self.user, tenant_context=tenant_for_customer(self.customer))

    def sign_out(self, token: str) -> None:
        return None
