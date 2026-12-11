from __future__ import annotations

import logging
import threading

from api.live import Cancelled

log = logging.getLogger("claimclarity.api")

DEFAULT_POLL_SECONDS = 0.05


class CancellableOpener:
    def __init__(self, inner, cancelled: threading.Event, poll: float = DEFAULT_POLL_SECONDS):
        self.inner = inner
        self.cancelled = cancelled
        self.poll = poll
        self.interrupts = 0
        self._cons: list = []
        self._lock = threading.Lock()
        self._done = threading.Event()

    def open(self, escalate: bool):
        if self.cancelled.is_set():
            raise Cancelled()
        handle = self.inner.open(escalate)
        con = getattr(handle, "con", None)
        if con is not None:
            with self._lock:
                self._cons.append(con)
        return handle

    def start(self) -> "CancellableOpener":
        self._thread = threading.Thread(target=self._watch, name="api-cancel-watch", daemon=True)
        self._thread.start()
        return self

    def stop(self) -> None:
        self._done.set()
        self._thread.join(timeout=5)
        with self._lock:
            cons, self._cons = list(self._cons), []
        for con in cons:
            try:
                con.close()
            except Exception as exc:  # noqa: BLE001 - already closed; never log SQL or data
                log.debug("close failed: %s", type(exc).__name__)

    def _watch(self) -> None:
        while not self._done.is_set():
            if self.cancelled.wait(self.poll) and not self._done.is_set():
                self.interrupt_all()
                self._done.wait(self.poll)

    def interrupt_all(self) -> None:
        with self._lock:
            cons = list(self._cons)
        n = 0
        for con in cons:
            stop = getattr(con, "interrupt", None) or getattr(con, "cancel", None)
            if stop is None:
                continue
            try:
                stop()
                n += 1
            except Exception as exc:  # noqa: BLE001 - a closed cursor; never log SQL or data
                log.debug("interrupt failed: %s", type(exc).__name__)
        self.interrupts += n
