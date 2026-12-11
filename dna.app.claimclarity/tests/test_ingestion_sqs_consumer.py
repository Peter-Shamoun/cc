"""The ingestion task's SQS calls survive AWS errors."""
import threading

import ingestion.task.sqs_consumer as sqs_consumer
from ingestion.task.sqs_consumer import SqsQueue


class FlakySqs:
    def __init__(self):
        self.receive_errors = 0
        self.fail_deletes = False

    def receive_message(self, **kwargs):
        if self.receive_errors:
            self.receive_errors -= 1
            raise ConnectionError("synthetic")
        return {"Messages": [{"ReceiptHandle": "receipt-1", "Body": "{}"}]}

    def delete_message(self, **kwargs):
        if self.fail_deletes:
            raise ConnectionError("synthetic")

    def change_message_visibility_batch(self, **kwargs):
        raise ConnectionError("synthetic")


def make_queue(sqs):
    return SqsQueue(sqs, "https://sqs.example/synthetic", 300, threading.Event())


def test_receive_failures_return_nothing_then_recover(monkeypatch):
    monkeypatch.setattr(sqs_consumer, "RECEIVE_FAILURE_PAUSE_SECONDS", 0)
    sqs = FlakySqs()
    sqs.receive_errors = 2
    queue = make_queue(sqs)
    assert queue.receive(10, 0) == [] and queue.receive(10, 0) == []
    assert len(queue.receive(10, 0)) == 1


def test_delete_and_visibility_failures_do_not_raise():
    sqs = FlakySqs()
    sqs.fail_deletes = True
    queue = make_queue(sqs)
    assert queue.delete("receipt-1") is False
    queue.extend_visibility([f"receipt-{n}" for n in range(15)])
    sqs.fail_deletes = False
    assert queue.delete("receipt-1") is True
