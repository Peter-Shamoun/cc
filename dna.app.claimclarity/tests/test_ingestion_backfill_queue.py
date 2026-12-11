"""The backfill script (ingestion/task/backfill_queue.py): lists the task's input prefixes and sends EventBridge-shaped
messages the task's message_objects accepts. Stubbed S3 and SQS clients; synthetic names."""
import json

import pytest

from ingestion.task.backfill_queue import backfill, list_objects, object_created_body, send_batch, settings_from_args
from ingestion.task.ingestion_task import message_objects
from ingestion.task.settings import Settings

QUEUE_URL = "https://sqs.us-west-2.amazonaws.com/000000000000/synthetic-queue"
BUCKET, ORG = "synthetic-bucket", "synthetic-org"


class FakeS3:
    """list_objects_v2 paginator over {prefix: [pages]}; each page is a list of Contents entries."""

    def __init__(self, pages_by_prefix: dict[str, list[list[dict]]]):
        self.pages_by_prefix, self.listed_prefixes = pages_by_prefix, []

    def get_paginator(self, name: str):
        assert name == "list_objects_v2"
        return self

    def paginate(self, Bucket: str, Prefix: str):
        self.listed_prefixes.append((Bucket, Prefix))
        return [{"Contents": page} if page else {} for page in self.pages_by_prefix.get(Prefix, [])]


class FakeSqs:
    def __init__(self, fail_ids_on_first_call: tuple[str, ...] = (), always_fail: bool = False,
                 sender_fault: bool = False):
        self.calls, self.fail_ids_on_first_call, self.always_fail = [], fail_ids_on_first_call, always_fail
        self.sender_fault = sender_fault

    def send_message_batch(self, QueueUrl: str, Entries: list[dict]):
        assert QueueUrl == QUEUE_URL
        self.calls.append(Entries)
        failing = [entry["Id"] for entry in Entries
                   if self.always_fail or (len(self.calls) == 1 and entry["Id"] in self.fail_ids_on_first_call)]
        return {"Failed": [{"Id": id_, "Code": "InternalError", "SenderFault": self.sender_fault} for id_ in failing]}


@pytest.fixture(autouse=True)
def isolated_from_deployment_environment(monkeypatch):
    """Settings lets BUCKET, ORG_ALIAS and QUEUE_URL beat constructor values; a dev box or the task container sets them."""
    for variable in ("BUCKET", "ORG_ALIAS", "QUEUE_URL"):
        monkeypatch.delenv(variable, raising=False)
    monkeypatch.setattr("ingestion.task.backfill_queue.time.sleep", lambda seconds: None)


def entry(key: str, size: int = 10, etag: str = '"abc"') -> dict:
    return {"Key": key, "Size": size, "ETag": etag}


def settings() -> Settings:
    return Settings(bucket=BUCKET, org_alias=ORG, queue_url=QUEUE_URL)


def prefixes() -> tuple[str, str]:
    return f"{ORG}/ai_remits/input/", f"{ORG}/ai_submissions/input/"


def fake_s3_with(count_remits: int, count_submissions: int) -> FakeS3:
    remits, submissions = prefixes()
    return FakeS3({remits: [[entry(f"{remits}r{n}") for n in range(count_remits)]],
                   submissions: [[entry(f"{submissions}s{n}") for n in range(count_submissions)]]})


def test_body_round_trips_through_message_objects():
    key = f"{ORG}/ai_remits/input/a+b%20c.835"
    body = object_created_body(BUCKET, key, 123, '"abc"')
    assert message_objects(body, settings()) == [
        {"bucket": BUCKET, "key": key, "version_id": None, "etag": "abc", "size_bytes": 123}]
    assert json.loads(body)["detail"]["object"]["etag"] == "abc"


def test_list_objects_skips_folder_markers_and_spans_pages():
    prefix = prefixes()[0]
    s3 = FakeS3({prefix: [[entry(prefix), entry(f"{prefix}a")], [entry(f"{prefix}b")], []]})
    assert [item["Key"] for item in list_objects(s3, BUCKET, prefix)] == [f"{prefix}a", f"{prefix}b"]


def test_send_batch_retries_only_failed_entries():
    sqs = FakeSqs(fail_ids_on_first_call=("1",))
    send_batch(sqs, QUEUE_URL, ["a", "b", "c"])
    assert [entry_["Id"] for entry_ in sqs.calls[0]] == ["0", "1", "2"]
    assert [(entry_["Id"], entry_["MessageBody"]) for entry_ in sqs.calls[1]] == [("1", "b")]
    assert len(sqs.calls) == 2


def test_send_batch_raises_after_max_attempts():
    sqs = FakeSqs(always_fail=True)
    with pytest.raises(RuntimeError, match="1"):
        send_batch(sqs, QUEUE_URL, ["a"], max_attempts=3)
    assert len(sqs.calls) == 3


def test_send_batch_does_not_retry_sender_faults_and_names_the_code():
    sqs = FakeSqs(always_fail=True, sender_fault=True)
    with pytest.raises(RuntimeError, match="InternalError"):
        send_batch(sqs, QUEUE_URL, ["a"])
    assert len(sqs.calls) == 1


def test_send_batch_waits_between_attempts(monkeypatch):
    pauses = []
    monkeypatch.setattr("ingestion.task.backfill_queue.time.sleep", pauses.append)
    with pytest.raises(RuntimeError):
        send_batch(FakeSqs(always_fail=True), QUEUE_URL, ["a"], max_attempts=3)
    assert len(pauses) == 2 and pauses[0] < pauses[1]


def test_backfill_sends_all_objects_in_batches_of_ten():
    sqs = FakeSqs()
    result = backfill(settings(), fake_s3_with(12, 13), sqs, dry_run=False)
    assert result == {"listed": 25, "sent": 25}
    assert [len(call) for call in sqs.calls] == [10, 10, 5]


@pytest.mark.parametrize("count, expected_calls", [(10, 1), (0, 0)])
def test_backfill_exactly_ten_and_zero_objects(count, expected_calls):
    sqs = FakeSqs()
    result = backfill(settings(), fake_s3_with(count, 0), sqs, dry_run=False)
    assert result == {"listed": count, "sent": count}
    assert len(sqs.calls) == expected_calls


def test_dry_run_sends_nothing():
    sqs = FakeSqs()
    assert backfill(settings(), fake_s3_with(12, 13), sqs, dry_run=True) == {"listed": 25, "sent": 0}
    assert sqs.calls == []


def test_backfill_lists_each_source_prefix_of_the_settings_bucket():
    s3 = fake_s3_with(1, 1)
    backfill(settings(), s3, FakeSqs(), dry_run=True)
    assert s3.listed_prefixes == [(BUCKET, prefixes()[0]), (BUCKET, prefixes()[1])]


def test_flags_override_env(monkeypatch):
    monkeypatch.setenv("BUCKET", "env-bucket")
    monkeypatch.setenv("ORG_ALIAS", "env-org")
    monkeypatch.setenv("QUEUE_URL", QUEUE_URL)
    from_env, args = settings_from_args([])
    assert (from_env.bucket, from_env.org_alias, from_env.queue_url, args.dry_run) == ("env-bucket", "env-org", QUEUE_URL, False)
    other_queue = "https://sqs.us-west-2.amazonaws.com/000000000000/other"
    from_flags, args = settings_from_args(["--bucket", "flag-bucket", "--org-alias", "flag-org",
                                           "--queue-url", other_queue, "--dry-run"])
    assert (from_flags.bucket, from_flags.org_alias, from_flags.queue_url, args.dry_run) == (
        "flag-bucket", "flag-org", other_queue, True)
