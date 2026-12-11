from __future__ import annotations

import logging
import threading
import time

from strands import Agent

from analyzer.prompt_files import load_prompt
from analyzer.strands_agent import run_usage
from analyzer.tenant_context import TenantContext

log = logging.getLogger(__name__)

ACKNOWLEDGMENT_INSTRUCTIONS = load_prompt("gates/acknowledgment.md")
MAXIMUM_ACKNOWLEDGMENT_CHARACTERS = 160


def acknowledgment_message(question: str, history: list[dict]) -> str:
    earlier = "".join(f"- \"{' '.join(str(turn['question']).split())}\"\n" for turn in history[-3:]) or "- none\n"
    return f"Earlier questions, oldest first:\n{earlier}\nNew message: {question}\n"


class RunningAcknowledgment:
    def __init__(self):
        self._lock = threading.Lock()
        self._closed = False

    def deliver(self, tap, model_label: str, text: str, usage: dict, duration_ms: int) -> bool:
        with self._lock:
            if self._closed:
                return False
            tap.record_model_usage(model_label, usage)
            if text:
                tap.acknowledgment(text, duration_ms)
            return True

    def close(self) -> None:
        with self._lock:
            self._closed = True


class Acknowledger:
    def __init__(self, make_model, model_label: str):
        self.make_model = make_model
        self.model_label = model_label

    def start(self, question: str, history: list[dict], tap, cancelled: threading.Event,
              tenant: TenantContext) -> RunningAcknowledgment:
        running = RunningAcknowledgment()
        threading.Thread(target=self._acknowledge, args=(running, question, list(history), tap, cancelled, tenant),
                         name="acknowledgment", daemon=True).start()
        return running

    def _acknowledge(self, running: RunningAcknowledgment, question: str, history: list[dict], tap,
                     cancelled: threading.Event, tenant: TenantContext) -> None:
        started = time.perf_counter()
        try:
            writer = Agent(model=self.make_model(), tools=[], callback_handler=None,
                           system_prompt=[{"text": ACKNOWLEDGMENT_INSTRUCTIONS}, tenant.system_block()])
            result = writer(acknowledgment_message(question, history), cancel_signal=cancelled)
            duration_ms = int((time.perf_counter() - started) * 1000)
            text = " ".join(str(result).split())
            if len(text) > MAXIMUM_ACKNOWLEDGMENT_CHARACTERS:
                log.info("acknowledgment: dropped, %d characters", len(text))
                text = ""
            delivered = running.deliver(tap, self.model_label, text, run_usage(result, duration_ms / 1000), duration_ms)
            log.info("acknowledgment: %s latency_ms=%d", "shown" if delivered and text else
                     "empty" if delivered else "too late, dropped", duration_ms)
        except Exception as exc:  # noqa: BLE001
            log.info("acknowledgment: failed: %s", type(exc).__name__)
