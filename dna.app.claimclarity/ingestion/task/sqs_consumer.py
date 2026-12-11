"""SQS calls that survive transient errors.

Ported from AgentFlow's candidate submission consumer (agentflow.ingestion.sftp_consumer: consumer.py), adapted to
this task's threads. A failed receive is logged and retried after a pause; a failed delete is logged and the message
is redelivered later (the manifest dedups committed files).
"""
from __future__ import annotations

import threading

import structlog

log = structlog.get_logger(__name__)
RECEIVE_FAILURE_PAUSE_SECONDS = 5


class SqsQueue:
    """The task's queue. Methods never raise on an AWS error: SQS redelivery is the retry."""

    def __init__(self, sqs, queue_url: str, visibility_timeout_seconds: int, stop: threading.Event):
        self.sqs, self.queue_url, self.visibility_timeout_seconds = sqs, queue_url, visibility_timeout_seconds
        self.stop = stop

    def receive(self, max_messages: int, wait_seconds: int) -> list[dict]:
        try:
            response = self.sqs.receive_message(QueueUrl=self.queue_url, MaxNumberOfMessages=max_messages,
                                                WaitTimeSeconds=wait_seconds,
                                                VisibilityTimeout=self.visibility_timeout_seconds)
        except Exception as error:                        # noqa: BLE001 - the next receive retries
            log.error("SQS receive failed; retrying after a pause", pause_seconds=RECEIVE_FAILURE_PAUSE_SECONDS,
                      exc_info=error)
            self.stop.wait(RECEIVE_FAILURE_PAUSE_SECONDS)
            return []
        messages = response.get("Messages", [])
        if messages:
            log.debug("SQS messages received", messages=len(messages))
        return messages

    def delete(self, receipt: str) -> bool:
        try:
            self.sqs.delete_message(QueueUrl=self.queue_url, ReceiptHandle=receipt)
            return True
        except Exception as error:                        # noqa: BLE001 - redelivered; the manifest dedups it
            log.error("SQS delete failed; the message will be redelivered", exc_info=error)
            return False

    def extend_visibility(self, receipts: list[str]):
        for start in range(0, len(receipts), 10):
            try:
                response = self.sqs.change_message_visibility_batch(QueueUrl=self.queue_url, Entries=[
                    {"Id": str(i), "ReceiptHandle": receipt, "VisibilityTimeout": self.visibility_timeout_seconds}
                    for i, receipt in enumerate(receipts[start:start + 10])])
                if response.get("Failed"):
                    log.warning("SQS visibility extension failed for some messages; they may be redelivered",
                                failed=len(response["Failed"]),
                                codes=sorted({entry.get("Code") for entry in response["Failed"]}))
            except Exception as error:                    # noqa: BLE001 - the next heartbeat retries
                log.error("SQS visibility extension failed; the next heartbeat retries",
                          messages=len(receipts[start:start + 10]), exc_info=error)
