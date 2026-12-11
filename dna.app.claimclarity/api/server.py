from __future__ import annotations

import argparse
import logging
import os
import sys
import threading
import time
from pathlib import Path

import uvicorn

from analyzer.quack_session import QueryServiceClient

log = logging.getLogger(__name__)

QUERY_SERVICE_DIR_NAME = "query-service"


class SupervisedQueryService:

    def __init__(self, start_query_service, *start_arguments):
        self.start_query_service = start_query_service
        self.start_arguments = start_arguments
        self.process = start_query_service(*start_arguments)
        self.client = QueryServiceClient(self.process.control_socket)
        self._restart_lock = threading.Lock()

    def _call_restarting_once(self, call):
        client = self.client
        if self.process.process.poll() is None:
            try:
                return call(client)
            except OSError:
                pass
        self._restart(client)
        return call(self.client)

    def _restart(self, failed_client) -> None:
        with self._restart_lock:
            if self.client is not failed_client:
                return
            log.warning("query service is down (exit code %s); restarting it", self.process.process.poll())
            self.process.stop()
            self.process = self.start_query_service(*self.start_arguments)
            self.client = QueryServiceClient(self.process.control_socket)

    def open_session(self, customer: str, user: str, escalate: bool, request_id: str) -> dict:
        return self._call_restarting_once(lambda client: client.open_session(customer, user, escalate, request_id))

    def close_session(self, session_id: str, quack_token: str) -> bool:
        return self._call_restarting_once(lambda client: client.close_session(session_id, quack_token))

    def stop(self) -> None:
        self.process.stop()


def warm_up_analyzer(auth, analyzer) -> None:
    started = time.perf_counter()
    try:
        analyzer.warm_up(auth.authenticate("", "warm-up").opener)
    except Exception as exc:  # noqa: BLE001 - the first question then builds the caches itself
        log.warning("warm-up for %s failed: %s", auth.customer, type(exc).__name__)
        return
    log.info("warm-up for %s done in %d ms", auth.customer, (time.perf_counter() - started) * 1000)


def main(argv: list[str] | None = None, *, wrap_analyzer=None, hooks=None) -> None:
    parser = argparse.ArgumentParser(prog="python -m api.server")
    parser.add_argument("--state-dir", type=Path, required=True,
                        help="the query service's audit")
    parser.add_argument("--customer", required=True, help="the customer this server answers for")
    parser.add_argument("--mock-snapshot-dir", type=Path,
                        help="the mock customer's local synthetic snapshot (claimclarity_lake.local_snapshot_lake)")
    parser.add_argument("--host", default=os.environ.get("CLAIMCLARITY_API_HOST", "127.0.0.1"))
    parser.add_argument("--port", type=int, default=int(os.environ.get("CLAIMCLARITY_API_PORT", "8787")))
    args = parser.parse_args(argv)
    limits_already_set = all(name in os.environ for name in (
        "CLAIMCLARITY_QUERY_TIME_LIMIT_SECONDS", "CLAIMCLARITY_QUERY_SECONDS_PER_QUESTION"))
    if ("analyzer.config" in sys.modules or "analyzer.tools" in sys.modules) and not limits_already_set:
        raise SystemExit("the analyzer was imported before its time limits were set")
    os.environ.setdefault("CLAIMCLARITY_QUERY_TIME_LIMIT_SECONDS", "60")
    os.environ.setdefault("CLAIMCLARITY_QUERY_SECONDS_PER_QUESTION", "180")
    from api.app import Settings, create_app
    from api.backends import StartupCustomerAuth
    from api.strands_analyzer import build_analyzer
    from claimclarity_lake.query_service import (MOCK_LAKE_CUSTOMER, REAL_LAKE_S3_CUSTOMER_BY_CUSTOMER,
                                                 start_query_service)
    if args.customer not in (*REAL_LAKE_S3_CUSTOMER_BY_CUSTOMER, MOCK_LAKE_CUSTOMER):
        parser.error(f"no customer {args.customer!r}")
    if (args.customer == MOCK_LAKE_CUSTOMER) != (args.mock_snapshot_dir is not None):
        parser.error(f"--mock-snapshot-dir goes with --customer {MOCK_LAKE_CUSTOMER}, and only with it")
    logging.basicConfig(level=logging.WARNING)
    logging.getLogger("analyzer.clarify_gate").setLevel(logging.INFO)
    logging.getLogger("analyzer.prior_result_gate").setLevel(logging.INFO)
    logging.getLogger("analyzer.strands_agent").setLevel(logging.INFO)
    logging.getLogger(__name__).setLevel(logging.INFO)
    logging.getLogger("api.strands_analyzer").setLevel(logging.INFO)
    logging.getLogger("strands.event_loop._retry").setLevel(logging.DEBUG)
    query_service = SupervisedQueryService(start_query_service, args.state_dir / QUERY_SERVICE_DIR_NAME,
                                           args.mock_snapshot_dir)
    try:
        auth = StartupCustomerAuth(query_service, args.customer)
        settings = Settings()
        analyzer = build_analyzer(settings.analyzer, signed_in_customer_data=True)
        app = create_app(auth=auth, settings=settings, analyzer=wrap_analyzer(analyzer) if wrap_analyzer else analyzer,
                         hooks=hooks)
        warm_up_analyzer(auth, app.state.analyzer)
        uvicorn.run(app, host=args.host, port=args.port, server_header=False, proxy_headers=False, log_level="info",
                    access_log=False)
    finally:
        query_service.stop()


if __name__ == "__main__":
    main()
