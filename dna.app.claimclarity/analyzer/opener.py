from __future__ import annotations

import time
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol

from analyzer.tenant_context import TenantContext, tenant_for_customer

QUERY_SERVICE_BUSY_RETRY_SECONDS = 0.5
QUERY_SERVICE_BUSY_WAIT_SECONDS = 30


@dataclass
class SessionHandle:
    customer: str
    user: str
    version: str
    con: Any


class SessionOpener(Protocol):
    tenant_context: TenantContext

    def open(self, escalate: bool) -> SessionHandle: ...


class TenantBoundOpener:

    def __init__(self, inner, tenant_context: TenantContext):
        if not isinstance(tenant_context, TenantContext):
            raise ValueError("trusted customer context is required")
        self.inner = inner
        self.tenant_context = tenant_context

    def _checked(self, handle: SessionHandle) -> SessionHandle:
        if handle.customer != self.tenant_context.customer_id:
            handle.con.close()
            raise PermissionError("query session does not belong to the authenticated customer")
        return handle

    def open(self, escalate: bool) -> SessionHandle:
        return self._checked(self.inner.open(escalate))

    def open_escalated(self, reason: str) -> SessionHandle:
        return self._checked(self.inner.open_escalated(reason))


class QueryServiceOpener:

    def __init__(self, query_service, customer: str, user: str, request_id: str | None = None):
        self.query_service = query_service
        self.customer = customer
        self.tenant_context = tenant_for_customer(customer)
        self.user = user
        self.request_id = request_id

    def open(self, escalate: bool) -> SessionHandle:
        from functools import partial

        from analyzer.quack_session import QuackSessionConnection, QueryServiceRefused
        request_id = self.request_id or uuid.uuid4().hex[:8]
        deadline = time.monotonic() + QUERY_SERVICE_BUSY_WAIT_SECONDS
        while True:
            try:
                served = self.query_service.open_session(self.customer, self.user, escalate, request_id)
                break
            except QueryServiceRefused as refused:
                if "query service is busy" not in str(refused) or time.monotonic() >= deadline:
                    raise
                time.sleep(QUERY_SERVICE_BUSY_RETRY_SECONDS)
        if served["customer"] != self.customer or served["user"] != self.user:
            self.query_service.close_session(served["session_id"], served["quack_token"])
            raise PermissionError("query service returned another principal's session")
        con = QuackSessionConnection(served["quack_uri"], served["quack_token"], close_remote_session=partial(
            self.query_service.close_session, served["session_id"], served["quack_token"]))
        return SessionHandle(served["customer"], served["user"], served["version"], con)


class SnapshotOpener:

    def __init__(self, snapshot_path: str | Path, user: str = "analyst"):
        from claimclarity_lake.local_snapshot_lake import LocalSnapshotLake
        self.lake = LocalSnapshotLake(Path(snapshot_path))
        self.customer = self.lake.customer
        self.tenant_context = tenant_for_customer(self.customer)
        self.version = str(self.lake.meta.get("gold_version", ""))
        self.user = user

    def open(self, escalate: bool) -> SessionHandle:
        from claimclarity_lake.session import open_hardened_connection
        con = open_hardened_connection(self.lake.session_views(escalate), escalate)
        return SessionHandle(self.customer, self.user, self.version, con)
