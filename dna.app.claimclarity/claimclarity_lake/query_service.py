from __future__ import annotations

import argparse
import hashlib
import json
import os
import secrets
import shutil
import signal
import socketserver
import subprocess
import sys
import tempfile
import threading
import time
import uuid
from dataclasses import dataclass, replace
from pathlib import Path

import duckdb

from .audit_chain import HashChainLog
from .session import open_hardened_connection

CONTROL_REQUEST_MAX_BYTES = 64 * 1024
QUACK_LISTEN_URI = "quack:localhost:0"
QUACK_AUTHORIZATION_MACRO = "claimclarity_quack_authorize_single_select"
QUACK_TOKEN_CHECK_STATEMENT = "SELECT quack_check_token(?, ?, ?)"
QUACK_AUTHORIZATION_STATEMENT = f"SELECT {QUACK_AUTHORIZATION_MACRO}(?, ?)"
QUERY_LOG_WATERMARK_STATEMENT = "SELECT coalesce(max(context_id), -1) FROM duckdb_logs()"
NOT_CLIENT_STATEMENTS = (QUACK_TOKEN_CHECK_STATEMENT, QUACK_AUTHORIZATION_STATEMENT, QUERY_LOG_WATERMARK_STATEMENT)
QUACK_REFUSED_FUNCTIONS = ("duckdb_secrets", "which_secret", "current_setting", "duckdb_settings", "duckdb_logs",
                           "duckdb_log_contexts", "query", "query_table", "quack_[a-z_]*")
SERVICE_READY_TIMEOUT_SECONDS = 60
CANCELLER_CATALOG = "session_server_being_torn_down"
SESSION_LIFETIME_SECONDS = 900
MEMORY_BUDGET_MEGABYTES = 4096
MAXIMUM_OPEN_SESSIONS = 2
REAL_LAKE_S3_CUSTOMER_BY_CUSTOMER = {"labcorp": "LABCORP", "brli": "BRLI", "soniccpl": "SONICCPL"}
MOCK_LAKE_CUSTOMER = "mock"


def quack_controls_sql() -> list[str]:
    refused = "|".join(QUACK_REFUSED_FUNCTIONS)
    one_select = (
        "CREATE MACRO claimclarity_quack_one_select(statement) AS "
        "coalesce(NOT (json_serialize_sql(statement::VARCHAR) ->> '$.error')::BOOLEAN, false) "
        "AND json_array_length(json_serialize_sql(statement::VARCHAR), '$.statements') = 1 "
        f"AND NOT regexp_matches(json_serialize_sql(statement::VARCHAR)::VARCHAR, '\"function_name\":\"({refused})\"')")
    explain_prefix = "^\\s*EXPLAIN\\s+(\\(\\s*FORMAT\\s+JSON\\s*\\)\\s*)?"
    authorize = (
        f"CREATE MACRO {QUACK_AUTHORIZATION_MACRO}(session_id, statement) AS "
        f"CASE WHEN regexp_matches(statement, '^\\s*EXPLAIN\\s', 'i') "
        f"THEN claimclarity_quack_one_select(regexp_replace(statement, '{explain_prefix}', '', 'i')) "
        "ELSE claimclarity_quack_one_select(statement) END")
    return ["LOAD quack", one_select, authorize,
            f"SET GLOBAL quack_authorization_function = '{QUACK_AUTHORIZATION_MACRO}'",
            "CALL enable_logging('QueryLog')"]


def cancel_running_statements(session_con, quack_uri: str, quack_token: str) -> list[str]:
    connection_ids = [connection_id for (connection_id,) in session_con.execute(
        "SELECT connection_id FROM quack_active_connections() WHERE server_id = ?", [quack_uri]).fetchall()]
    if not connection_ids:
        return []
    canceller = duckdb.connect(config={"autoinstall_known_extensions": False, "autoload_known_extensions": False,
                                       "allow_persistent_secrets": False})
    try:
        canceller.execute("LOAD httpfs")
        canceller.execute("LOAD quack")
        canceller.execute(f"ATTACH '{quack_uri}' AS {CANCELLER_CATALOG} (TYPE quack, TOKEN '{quack_token}', "
                          "DISABLE_SSL true)")
        for connection_id in connection_ids:
            canceller.execute("FROM quack_cancel(?, ?)", [CANCELLER_CATALOG, connection_id]).fetchall()
    finally:
        canceller.close()
    return connection_ids


def install_quack_controls(con) -> None:
    for statement in quack_controls_sql():
        con.execute(statement)


class ControlRequestRefused(ValueError):
    pass


@dataclass
class ServedSession:
    session_id: str
    quack_uri: str
    quack_token: str
    customer: str
    user: str
    version: str
    escalated: bool
    request_id: str
    con: object
    query_log_watermark: int
    expiry_timer: threading.Timer
    lock: threading.Lock


class QueryService:

    def __init__(self, lakes_by_customer: dict, audit: HashChainLog,
                 session_lifetime_seconds: float = SESSION_LIFETIME_SECONDS,
                 memory_budget_megabytes: int = MEMORY_BUDGET_MEGABYTES,
                 maximum_open_sessions: int = MAXIMUM_OPEN_SESSIONS):
        self.lakes_by_customer = lakes_by_customer
        self.audit = audit
        self.session_lifetime_seconds = session_lifetime_seconds
        self.maximum_open_sessions = maximum_open_sessions
        self.session_memory_limit = f"{memory_budget_megabytes // maximum_open_sessions}MB"
        self.sessions: dict[str, ServedSession | None] = {}
        self._sessions_lock = threading.Lock()

    def open_session(self, customer: str, user: str, escalate: bool, request_id: str) -> dict:
        session_id = uuid.uuid4().hex
        with self._sessions_lock:
            if len(self.sessions) >= self.maximum_open_sessions:
                raise ControlRequestRefused(f"query service is busy: {len(self.sessions)} sessions open")
            self.sessions[session_id] = None
        try:
            return self._open_reserved_session(session_id, customer, user, escalate, request_id)
        except Exception:
            with self._sessions_lock:
                self.sessions.pop(session_id, None)
            raise

    def _open_reserved_session(self, session_id: str, customer: str, user: str, escalate: bool,
                               request_id: str) -> dict:
        lake = self.lakes_by_customer.get(customer)
        try:
            if lake is None:
                raise ControlRequestRefused(f"no lake for customer {customer[:40]!r}")
            lake_views = replace(lake.session_views(escalate), session_memory_limit=self.session_memory_limit)
            con = open_hardened_connection(lake_views, escalate, before_configuration_lock=install_quack_controls)
        except Exception as refused:
            self.audit.append({"kind": "session_open", "outcome": "refused", "customer": customer[:40], "user": user,
                               "escalate": escalate, "request_id": request_id, "error": type(refused).__name__})
            raise
        quack_token = secrets.token_urlsafe(32)
        quack_uri = con.execute(f"SELECT listen_uri FROM quack_serve('{QUACK_LISTEN_URI}', token := $quack_token, "
                                "disable_ssl := true)", {"quack_token": quack_token}).fetchone()[0]
        watermark = con.execute(QUERY_LOG_WATERMARK_STATEMENT).fetchone()[0]
        lifetime = self.session_lifetime_seconds
        timer = threading.Timer(lifetime, self.teardown, (session_id, "expired"))
        timer.daemon = True
        served = ServedSession(session_id, quack_uri, quack_token, customer, user, lake_views.version, escalate,
                               request_id, con, watermark, timer, threading.Lock())
        with self._sessions_lock:
            self.sessions[session_id] = served
        timer.start()
        self.audit.append({"kind": "session_open", "outcome": "ok", "customer": customer, "user": user,
                           "escalate": escalate, "version": lake_views.version, "request_id": request_id})
        return {"session_id": session_id, "quack_uri": quack_uri, "quack_token": quack_token, "customer": customer,
                "user": user, "version": lake_views.version, "escalated": escalate,
                "expires_at": time.time() + lifetime}

    def close_session(self, session_id: str, quack_token: str) -> bool:
        served = self.sessions.get(session_id)
        if served is None or not secrets.compare_digest(served.quack_token, quack_token):
            return False
        return self.teardown(session_id, "closed")

    def teardown(self, session_id: str, reason: str) -> bool:
        with self._sessions_lock:
            served = self.sessions.pop(session_id, None)
        if served is None:
            return False
        served.expiry_timer.cancel()
        with served.lock:
            con = served.con
            base = {"customer": served.customer, "user": served.user, "escalate": served.escalated,
                    "version": served.version, "request_id": served.request_id, "session_id": session_id}
            logged = con.execute("SELECT message FROM duckdb_logs() WHERE type = 'QueryLog' AND context_id > ? "
                                 "ORDER BY context_id", [served.query_log_watermark]).fetchall()
            authorized = [message for (message,) in logged if message not in NOT_CLIENT_STATEMENTS]
            for statement in authorized:
                self.audit.append({**base, "kind": "agent_query", "outcome": "authorized",
                                             "sql_sha256": hashlib.sha256(statement.encode()).hexdigest(),
                                             "sql": statement[:4000]})
            cancelled = cancel_running_statements(con, served.quack_uri, served.quack_token)
            con.execute("SELECT * FROM quack_stop(?)", [served.quack_uri]).fetchall()
            con.close()
            self.audit.append({**base, "kind": "session_close", "reason": reason,
                                         "statements_authorized": len(authorized),
                                         "statements_cancelled": len(cancelled)})
        return True

    def close_all(self) -> None:
        for session_id in list(self.sessions):
            self.teardown(session_id, "service_stopped")


OPEN_SESSION_FIELDS = {"action", "customer", "user", "escalate", "request_id"}
CLOSE_SESSION_FIELDS = {"action", "session_id", "quack_token"}


def handle_control_request(service: QueryService, request: object) -> dict:
    if not isinstance(request, dict):
        raise ControlRequestRefused("a request is one JSON object")
    action = request.get("action")
    expected = {"open_session": OPEN_SESSION_FIELDS, "close_session": CLOSE_SESSION_FIELDS}.get(action)
    if expected is None:
        raise ControlRequestRefused(f"unknown action {str(action)[:40]!r}")
    if set(request) != expected:
        raise ControlRequestRefused(f"{action} takes exactly {sorted(expected)}")
    if action == "open_session":
        if not (isinstance(request["customer"], str) and isinstance(request["user"], str)
                and 0 < len(request["user"]) <= 128 and isinstance(request["escalate"], bool)
                and isinstance(request["request_id"], str) and 0 < len(request["request_id"]) <= 64):
            raise ControlRequestRefused("open_session: customer str, user str (1-128), escalate bool, "
                                        "request_id str (1-64)")
        return {"session": service.open_session(request["customer"], request["user"], request["escalate"],
                                                request["request_id"])}
    if not (isinstance(request["session_id"], str) and isinstance(request["quack_token"], str)):
        raise ControlRequestRefused("close_session: session_id and quack_token are strings")
    return {"closed": service.close_session(request["session_id"], request["quack_token"])}


class _ControlHandler(socketserver.StreamRequestHandler):
    def handle(self):
        line = self.rfile.readline(CONTROL_REQUEST_MAX_BYTES + 1)
        try:
            if len(line) > CONTROL_REQUEST_MAX_BYTES:
                raise ControlRequestRefused("request too large")
            response = handle_control_request(self.server.query_service, json.loads(line))
        except Exception as refused:  # noqa: BLE001 - every refusal goes back as an error, without the token
            message = str(refused).splitlines()[0][:300] if str(refused) else ""
            response = {"error": {"type": type(refused).__name__, "message": message}}
        self.wfile.write(json.dumps(response).encode() + b"\n")


class _ControlServer(socketserver.ThreadingUnixStreamServer):
    daemon_threads = True


def serve_control_socket(service: QueryService, control_socket: Path) -> _ControlServer:
    control_socket.parent.mkdir(parents=True, exist_ok=True)
    os.chmod(control_socket.parent, 0o700)
    control_socket.unlink(missing_ok=True)
    previous_umask = os.umask(0o177)
    try:
        server = _ControlServer(str(control_socket), _ControlHandler)
    finally:
        os.umask(previous_umask)
    server.query_service = service
    threading.Thread(target=server.serve_forever, name="query-service-control", daemon=True).start()
    return server


def lakes_for(mock_snapshot_dir: Path | None) -> dict:
    from .real_lake import RealCustomerLake
    lakes = {customer: RealCustomerLake.from_default_credential_chain(s3_customer)
             for customer, s3_customer in REAL_LAKE_S3_CUSTOMER_BY_CUSTOMER.items()}
    if mock_snapshot_dir is not None:
        from .local_snapshot_lake import LocalSnapshotLake
        lakes[MOCK_LAKE_CUSTOMER] = LocalSnapshotLake(mock_snapshot_dir, MOCK_LAKE_CUSTOMER)
    return lakes


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(prog="python -m claimclarity_lake.query_service")
    parser.add_argument("--audit-path", type=Path, required=True, help="the service's hash-chained agent audit")
    parser.add_argument("--control-socket", type=Path, required=True)
    parser.add_argument("--session-lifetime-seconds", type=float, default=SESSION_LIFETIME_SECONDS,
                        help="a session's Quack server stops after this")
    parser.add_argument("--mock-snapshot-dir", type=Path,
                        help="the mock customer's lake: a local snapshot directory (claimclarity_lake.local_snapshot_lake)")
    parser.add_argument("--memory-budget-megabytes", type=int, default=int(os.environ.get(
        "CLAIMCLARITY_QUERY_SERVICE_MEMORY_BUDGET_MEGABYTES", MEMORY_BUDGET_MEGABYTES)),
                        help="shared by the open sessions: each gets budget // maximum open sessions")
    parser.add_argument("--maximum-open-sessions", type=int, default=int(os.environ.get(
        "CLAIMCLARITY_QUERY_SERVICE_MAXIMUM_OPEN_SESSIONS", MAXIMUM_OPEN_SESSIONS)))
    args = parser.parse_args(argv)
    service = QueryService(lakes_for(args.mock_snapshot_dir), HashChainLog(args.audit_path),
                           args.session_lifetime_seconds, args.memory_budget_megabytes, args.maximum_open_sessions)
    server = serve_control_socket(service, args.control_socket)
    stopped = threading.Event()
    signal.signal(signal.SIGTERM, lambda *_: stopped.set())
    signal.signal(signal.SIGINT, lambda *_: stopped.set())
    threading.Thread(target=lambda: (sys.stdin.read(), stopped.set()), name="parent-watch", daemon=True).start()
    print(json.dumps({"ready": str(args.control_socket)}), flush=True)
    while not stopped.wait(0.5):
        pass
    server.shutdown()
    service.close_all()
    args.control_socket.unlink(missing_ok=True)


@dataclass
class QueryServiceProcess:
    process: subprocess.Popen
    control_socket: Path
    audit_path: Path

    def stop(self) -> None:
        if self.process.poll() is None:
            self.process.terminate()
            try:
                self.process.wait(timeout=10)
            except subprocess.TimeoutExpired:
                self.process.kill()
                self.process.wait()
        shutil.rmtree(self.control_socket.parent, ignore_errors=True)


def start_query_service(directory: Path, mock_snapshot_dir: Path | None = None,
                        session_lifetime_seconds: float = SESSION_LIFETIME_SECONDS,
                        memory_budget_megabytes: int | None = None,
                        maximum_open_sessions: int | None = None) -> QueryServiceProcess:
    directory = Path(directory)
    directory.mkdir(parents=True, exist_ok=True)
    os.chmod(directory, 0o700)
    control_socket = Path(tempfile.mkdtemp(prefix="claimclarity-query-service-")) / "control.sock"
    audit_path = directory / "agent-audit.jsonl"
    command = [sys.executable, "-m", "claimclarity_lake.query_service", "--audit-path", str(audit_path),
               "--control-socket", str(control_socket), "--session-lifetime-seconds", str(session_lifetime_seconds)]
    if mock_snapshot_dir is not None:
        command += ["--mock-snapshot-dir", str(mock_snapshot_dir)]
    if memory_budget_megabytes is not None:
        command += ["--memory-budget-megabytes", str(memory_budget_megabytes)]
    if maximum_open_sessions is not None:
        command += ["--maximum-open-sessions", str(maximum_open_sessions)]
    process = subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                               cwd=Path(__file__).resolve().parent.parent, text=True)
    ready: list[str] = []
    reader = threading.Thread(target=lambda: ready.append(process.stdout.readline()), daemon=True)
    reader.start()
    reader.join(SERVICE_READY_TIMEOUT_SECONDS)
    if not ready or not ready[0].startswith('{"ready"'):
        process.kill()
        raise RuntimeError(f"query service did not start (exit code {process.poll()})")
    return QueryServiceProcess(process, control_socket, audit_path)


if __name__ == "__main__":
    main()
