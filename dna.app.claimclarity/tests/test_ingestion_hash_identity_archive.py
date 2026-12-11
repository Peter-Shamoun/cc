"""The ingestion task's hash identity (lake_identity.py, ParquetStore.export_slot markers), its chunk layout in the
live silver (parquet_store.py) and raw-file archive (archive.py), against a fake in-memory S3. Synthetic bytes and
names; no AWS clients."""
import hashlib
import io
import json
import threading
from datetime import UTC, datetime, timedelta

import pyarrow.parquet as pq
import pytest
from botocore.exceptions import ClientError

from ingestion.task import parquet_store
from ingestion.task.archive import ArchiveWorker, archive_key, move_one
from ingestion.task.list_orphaned_parts import orphaned_parts
from ingestion.task.lake_identity import LakeIdentity, file_id_of
from ingestion.task.parquet_store import CHUNK_PART, LakeBusy, LakeRefused, ParquetStore, export_until_committed
from ingestion.task.settings import Settings

BUCKET = "synthetic"
ORG = "synthetic-org"
INPUT = f"{ORG}/ai_remits/input/"
FOLDERS = [(INPUT, f"{ORG}/ai_remits/processed/", f"{ORG}/ai_remits/rejections/")]
NOW = datetime(2026, 7, 15)


def error(code: str, operation: str) -> ClientError:
    return ClientError({"Error": {"Code": code}}, operation)


class FakeS3:
    """Objects by key, ETag = MD5 of the bytes (single-part SSE-S3). Conditions as S3 applies them."""

    def __init__(self):
        self.objects: dict[str, bytes] = {}
        self.after_copy = None                          # a hook: e.g. an upload landing between copy and delete
        self.fail_next_delete = False

    def etag(self, key: str) -> str:
        return hashlib.md5(self.objects[key]).hexdigest()

    def get_object(self, Bucket, Key, **kwargs):
        if Key not in self.objects:
            raise error("NoSuchKey", "GetObject")
        return {"Body": io.BytesIO(self.objects[Key]), "ETag": f'"{self.etag(Key)}"'}

    def put_object(self, Bucket, Key, Body, **kwargs):
        exists = Key in self.objects
        if (kwargs.get("IfNoneMatch") == "*" and exists) or (
                "IfMatch" in kwargs and (not exists or kwargs["IfMatch"].strip('"') != self.etag(Key))):
            raise error("PreconditionFailed", "PutObject")
        self.objects[Key] = Body.read() if hasattr(Body, "read") else Body
        return {"ETag": f'"{self.etag(Key)}"'}

    def get_paginator(self, operation):
        assert operation == "list_objects_v2"
        fake = self

        class Paginator:
            def paginate(self, Bucket, Prefix):
                yield {"Contents": [{"Key": key, "Size": len(body), "LastModified": NOW.replace(tzinfo=UTC)}
                                    for key, body in sorted(fake.objects.items()) if key.startswith(Prefix)]}
        return Paginator()

    def upload_fileobj(self, body, bucket, key, **kwargs):
        self.put_object(bucket, key, body.read())

    def copy_object(self, Bucket, Key, CopySource, CopySourceIfMatch, IfNoneMatch):
        source = CopySource["Key"]
        if source not in self.objects or f'"{self.etag(source)}"' != CopySourceIfMatch or Key in self.objects:
            raise error("PreconditionFailed", "CopyObject")
        self.objects[Key] = self.objects[source]
        if self.after_copy:
            self.after_copy()
        return {"CopyObjectResult": {"ETag": f'"{self.etag(Key)}"', "LastModified": NOW.replace(tzinfo=UTC)}}

    def head_object(self, Bucket, Key):
        if Key not in self.objects:
            raise error("404", "HeadObject")
        return {"ContentLength": len(self.objects[Key]), "ETag": f'"{self.etag(Key)}"',
                "LastModified": NOW.replace(tzinfo=UTC)}

    def delete_object(self, Bucket, Key, IfMatch):
        if Key.startswith("silver/"):                   # the task role cannot delete from silver
            raise error("AccessDenied", "DeleteObject")
        if self.fail_next_delete:                       # the task dies between copy and delete
            self.fail_next_delete = False
            raise ConnectionError("synthetic crash")
        if Key not in self.objects:
            raise error("NoSuchKey", "DeleteObject")
        if f'"{self.etag(Key)}"' != IfMatch:
            raise error("PreconditionFailed", "DeleteObject")
        del self.objects[Key]


@pytest.fixture
def s3(monkeypatch):
    fake = FakeS3()
    monkeypatch.setattr("boto3.client", lambda *args, **kwargs: fake)
    return fake


def settings(tmp_path, **overrides) -> Settings:
    return Settings(silver_uri=f"s3://{BUCKET}/silver/",
                    bucket=BUCKET, org_alias=ORG,
                    queue_url="https://sqs.us-west-2.amazonaws.com/000000000000/synthetic",
                    ephemeral_directory=tmp_path, **overrides)


def rejected_file(s3: FakeS3, name: str, body: bytes) -> dict:
    """A downloaded file the parser rejected: identity logic is the same as for a parsed one, without EDI."""
    key = INPUT + name
    s3.objects[key] = body
    sha = hashlib.sha256(body).hexdigest()
    provenance = dict(s3_uri=f"s3://{BUCKET}/{key}", s3_bucket=BUCKET, s3_key=key, s3_version_id="null",
                      s3_etag=s3.etag(key), s3_last_modified=NOW, size_bytes=len(body), sha256=sha,
                      original_filename=name, received_at=NOW)
    return {"key": key, "provenance": provenance, "sha256": sha, "file_id": file_id_of(key, "null"),
            "rejected": "parse: ParseError at parser.py:1"}


class Lake:
    def __init__(self, s3: FakeS3, tmp_path):
        self.s3, self.tmp_path = s3, tmp_path
        self.store = ParquetStore(settings(tmp_path))
        self.identity = self.reopened_identity()
        self.exports = 0

    def export(self, files=(), markers=()) -> dict:
        self.exports += 1
        result = self.store.export_slot([], list(files), list(markers), self.tmp_path / f"work-{self.exports}",
                                        self.identity, NOW, "test")
        self.identity.record_commit(result["chunk_id"], result["committed_files"], result["marker_rows"])
        return result

    def manifest(self) -> dict:
        return self.store.read_manifest()[0]

    def parts(self, table: str) -> list[str]:
        return [key for keys in self.store.committed_parts(self.manifest()).get(table, {}).values() for key in keys]

    def rows(self, table: str) -> list[dict]:
        return [row for key in self.parts(table) for row in pq.read_table(io.BytesIO(self.s3.objects[key])).to_pylist()]

    def reopened_identity(self) -> LakeIdentity:
        identity = LakeIdentity()
        self.store.catch_up(identity)
        return identity


def test_a_reupload_under_a_new_name_adds_a_marker_only(s3, tmp_path):
    lake = Lake(s3, tmp_path)
    original = rejected_file(s3, "first.edi", b"synthetic bytes")
    lake.export([original])
    copy = rejected_file(s3, "second.edi", b"synthetic bytes")
    identity = lake.reopened_identity()
    plan, sha, file_id = identity.plan_object(copy["key"], copy["provenance"]["s3_etag"])
    assert (plan, sha, file_id) == ("known", original["sha256"], original["file_id"])   # no download needed
    assert identity.plan_object(original["key"], original["provenance"]["s3_etag"])[0] == "recorded"
    result = lake.export([copy])                         # downloaded anyway (no ETag): still marker only
    assert (result["files"], result["known_hash"]) == (0, 1)
    assert len(lake.rows("edi.source_file")) == 1
    markers = {row["s3_key"]: row for row in lake.rows("edi.source_uri")}
    assert markers[copy["key"]]["marker_kind"] == "KNOWN_HASH"
    assert markers[copy["key"]]["file_id"] == original["file_id"]
    assert not any(row["uri_overwritten"] for row in markers.values())


def test_an_overwrite_with_new_bytes_loads_them_and_flags_the_key(s3, tmp_path):
    lake = Lake(s3, tmp_path)
    first = rejected_file(s3, "same-name.edi", b"first delivery")
    lake.export([first])
    second = rejected_file(s3, "same-name.edi", b"second delivery")
    assert second["file_id"] == first["file_id"]         # unversioned: the live rule sha1(key#null) repeats it
    assert lake.reopened_identity().plan_object(second["key"], second["provenance"]["s3_etag"])[0] == "download"
    result = lake.export([second])
    assert (result["files"], result["overwritten_uris"]) == (1, 1)
    (latest,) = [row for row in lake.rows("edi.source_uri") if row["sha256"] == second["sha256"]]
    assert latest["uri_overwritten"] and latest["other_sha256_at_uri"] == [first["sha256"]]
    assert len(lake.rows("edi.source_file")) == 2


def test_two_identical_files_in_one_run_load_once(s3, tmp_path):
    lake = Lake(s3, tmp_path)
    one, two = rejected_file(s3, "one.edi", b"same bytes"), rejected_file(s3, "two.edi", b"same bytes")
    assert lake.identity.claim(one["sha256"], one["provenance"]["s3_etag"], one["file_id"]) is None
    assert lake.identity.claim(two["sha256"], two["provenance"]["s3_etag"], two["file_id"]) == one["file_id"]
    result = lake.export([one, two])                     # defensively, a slot holding both still loads once
    assert (result["files"], result["known_hash"]) == (1, 1)
    assert lake.identity.claimed == {}


def test_a_redelivered_export_whose_put_succeeded_is_not_written_twice(s3, tmp_path):
    lake = Lake(s3, tmp_path)
    file = rejected_file(s3, "once.edi", b"synthetic")
    real_put = s3.put_object

    def put_then_lose_the_response(Bucket, Key, Body, **kwargs):
        response = real_put(Bucket, Key, Body, **kwargs)
        if Key.endswith("_manifest.json"):
            raise ConnectionError("synthetic lost response")
        return response
    s3.put_object = put_then_lose_the_response
    chunk = lake.store.upload_chunk([], [file], [], tmp_path / "work", lake.identity, NOW, "test")
    with pytest.raises(ConnectionError):
        lake.store.commit_chunk(chunk, lake.identity)
    s3.put_object = real_put
    retried = lake.store.commit_chunk(chunk, lake.identity)   # the same chunk retried: its commit is found
    assert len(lake.manifest()["complete_chunks"]) == 1 and retried["files"] == 1
    assert len(lake.rows("edi.source_uri")) == 1
    lake.store.abandon(chunk)                            # committed after all: the next commit leaves it out
    lake.export([rejected_file(s3, "next.edi", b"synthetic next")])
    assert lake.manifest()["orphaned_silver_keys"] == [] and lake.store.abandoned_keys == []


def test_a_put_that_landed_but_was_retried_into_a_412_is_not_recorded_as_orphaned(s3, tmp_path):
    lake, stop, real_put = Lake(s3, tmp_path), threading.Event(), s3.put_object

    def land_then_report_a_conflict(Bucket, Key, Body, **kwargs):   # botocore's retry of a lost response gets 412
        response = real_put(Bucket, Key, Body, **kwargs)
        if Key.endswith("_manifest.json"):
            s3.put_object = real_put
            stop.set()
            raise error("PreconditionFailed", "PutObject")
        return response
    s3.put_object = land_then_report_a_conflict
    assert export_until_committed(lake.store, stop, [], [rejected_file(s3, "landed.edi", b"synthetic landed")], [],
                                  lake.identity, tmp_path / "work", NOW, "test") is None
    assert len(lake.store.abandoned_keys) == 3            # abandoned at stop, though its put landed
    lake.export([rejected_file(s3, "next.edi", b"synthetic next")])
    manifest = lake.manifest()
    assert len(manifest["complete_chunks"]) == 2 and uncommitted_parts(s3, lake) == []
    assert manifest["orphaned_silver_keys"] == [] and lake.store.abandoned_keys == []


def uncommitted_parts(s3: FakeS3, lake: "Lake") -> list[str]:
    committed = {key for chunks in lake.store.committed_parts(lake.manifest()).values()
                 for keys in chunks.values() for key in keys}
    return [key for key in s3.objects if key.endswith(".parquet") and key not in committed]


def commit_another_chunk_before_the_next_manifest_put(s3: FakeS3, other: "Lake", file: dict):
    """Another writer commits file between our manifest read and our put, once."""
    real_put = s3.put_object

    def put(Bucket, Key, Body, **kwargs):
        if Key.endswith("_manifest.json"):
            s3.put_object = real_put
            other.export([file])
        return real_put(Bucket, Key, Body, **kwargs)
    s3.put_object = put


def test_a_put_lost_to_another_chunk_commits_the_same_parts_on_the_newer_manifest(s3, tmp_path, monkeypatch):
    monkeypatch.setattr(parquet_store, "MANIFEST_CONFLICT_RETRY_MAX_SECONDS", 0)
    lake, other = Lake(s3, tmp_path), Lake(s3, tmp_path / "other")
    commit_another_chunk_before_the_next_manifest_put(s3, other, rejected_file(s3, "theirs.edi", b"their bytes"))
    result = export_until_committed(lake.store, threading.Event(), [], [rejected_file(s3, "ours.edi", b"our bytes")],
                                    [], lake.identity, tmp_path / "work", NOW, "test")
    assert result["failed_attempts"] == 1 and result["files"] == 1
    assert len(lake.manifest()["complete_chunks"]) == 2 and len(lake.rows("edi.source_file")) == 2
    assert len([key for key in s3.objects if key.endswith(".parquet")]) == 6   # 3 parts per chunk
    assert uncommitted_parts(s3, lake) == []             # nothing uploaded twice


def test_a_chunk_whose_bytes_another_writer_committed_meanwhile_is_uploaded_again_without_them(s3, tmp_path,
                                                                                              monkeypatch):
    monkeypatch.setattr(parquet_store, "MANIFEST_CONFLICT_RETRY_MAX_SECONDS", 0)
    lake, other = Lake(s3, tmp_path), Lake(s3, tmp_path / "other")
    commit_another_chunk_before_the_next_manifest_put(s3, other, rejected_file(s3, "theirs.edi", b"same bytes"))
    result = export_until_committed(lake.store, threading.Event(), [], [rejected_file(s3, "ours.edi", b"same bytes")],
                                    [], lake.identity, tmp_path / "work", NOW, "test")
    assert (result["files"], result["known_hash"]) == (0, 1)            # a marker only, in a new chunk
    assert len(lake.rows("edi.source_file")) == 1 and len(lake.manifest()["complete_chunks"]) == 2
    stale = uncommitted_parts(s3, lake)
    assert len(stale) == 3 and lake.manifest()["orphaned_silver_keys"] == stale   # the stale chunk, recorded


def test_a_message_redelivered_to_another_task_after_its_commit_writes_nothing(s3, tmp_path):
    first, second = Lake(s3, tmp_path), Lake(s3, tmp_path / "second")   # second's identity predates the commit
    delivered = rejected_file(s3, "redelivered.edi", b"synthetic redelivered bytes")
    first.export([delivered])
    again = dict(delivered, provenance=dict(delivered["provenance"]))  # the same key, ETag and bytes
    result = export_until_committed(second.store, threading.Event(), [], [again], [], second.identity,
                                    tmp_path / "work", NOW, "test")
    assert (result["chunk_id"], result["files"], result["markers"]) == (None, 0, 0)
    assert result["committed_files"] == [(delivered["sha256"], delivered["file_id"], "REJECTED")]
    assert len(first.manifest()["complete_chunks"]) == 1 and len(first.rows("edi.source_file")) == 1
    assert uncommitted_parts(s3, first) == [] and second.identity.claimed == {}


def test_one_message_delivered_to_two_tasks_at_once_is_committed_once(s3, tmp_path, monkeypatch):
    """SQS at-least-once: two tasks hold the same message, both upload a chunk with the file, then race the put."""
    monkeypatch.setattr(parquet_store, "MANIFEST_CONFLICT_RETRY_MAX_SECONDS", 0)
    s3_lock, real_put = threading.RLock(), s3.put_object

    def atomic_put(Bucket, Key, Body, **kwargs):          # S3 applies a condition and the write atomically
        with s3_lock:
            return real_put(Bucket, Key, Body, **kwargs)
    s3.put_object = atomic_put
    tasks = [Lake(s3, tmp_path / "task-a"), Lake(s3, tmp_path / "task-b")]
    both_uploaded = threading.Barrier(len(tasks), timeout=10)
    for task in tasks:
        real_commit = task.store.commit_chunk

        def commit_once_both_uploaded(chunk, identity, real_commit=real_commit, waited=[]):
            if not waited:
                waited.append(True)
                both_uploaded.wait()
            return real_commit(chunk, identity)
        task.store.commit_chunk = commit_once_both_uploaded
    delivery = rejected_file(s3, "delivered-twice.edi", b"synthetic bytes delivered twice")
    results, errors = [None] * len(tasks), []

    def run(index: int):
        try:
            copy = dict(delivery, provenance=dict(delivery["provenance"]))
            results[index] = export_until_committed(tasks[index].store, threading.Event(), [], [copy], [],
                                                    tasks[index].identity, tmp_path / f"work-{index}", NOW, "test")
        except BaseException as error:                    # noqa: BLE001 - reported below
            errors.append(error)
    threads = [threading.Thread(target=run, args=(index,)) for index in range(len(tasks))]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=30)
    assert errors == [] and all(result is not None for result in results)
    winner, loser = sorted(range(2), key=lambda index: results[index]["chunk_id"] is None)
    assert results[winner]["files"] == 1 and (results[loser]["chunk_id"], results[loser]["files"]) == (None, 0)
    lake = tasks[winner]
    assert len(lake.manifest()["complete_chunks"]) == 1
    assert [row["sha256"] for row in lake.rows("edi.source_file")] == [delivery["sha256"]]
    assert [(row["s3_key"], row["marker_kind"]) for row in lake.rows("edi.source_uri")] == [(delivery["key"], "LOADED")]
    for task in tasks:                                    # both identities now hold the one committed file
        assert task.identity.status_of_sha[delivery["sha256"]] == "REJECTED" and task.identity.claimed == {}
    stale = uncommitted_parts(s3, lake)                   # the loser's chunk: never committed, never read
    # the loser's re-upload had nothing to write, but its put still recorded its stale parts
    assert len(stale) == 3 and sorted(lake.manifest()["orphaned_silver_keys"]) == sorted(stale)
    assert tasks[loser].store.abandoned_keys == []


def test_a_failed_upload_or_an_export_abandoned_at_stop_records_its_parts_at_the_next_commit(s3, tmp_path):
    lake = Lake(s3, tmp_path)
    real_upload = s3.upload_fileobj

    def fail_on_the_second_part(body, bucket, key, **kwargs):
        if key.endswith("edi.ingest_run/" + key.rsplit("/", 1)[1]):
            raise ConnectionError("synthetic upload failure")
        return real_upload(body, bucket, key)
    s3.upload_fileobj = fail_on_the_second_part
    with pytest.raises(ConnectionError):
        lake.store.upload_chunk([], [rejected_file(s3, "a.edi", b"synthetic")], [], tmp_path / "w1", lake.identity,
                                NOW, "test")
    assert len(lake.store.abandoned_keys) == 3           # source_file and source_uri uploaded, ingest_run attempted
    s3.upload_fileobj = real_upload

    stop, real_put = threading.Event(), s3.put_object

    def conflict_then_stop(Bucket, Key, Body, **kwargs):
        if Key.endswith("_manifest.json"):
            stop.set()
            raise error("PreconditionFailed", "PutObject")
        return real_put(Bucket, Key, Body, **kwargs)
    s3.put_object = conflict_then_stop
    assert export_until_committed(lake.store, stop, [], [rejected_file(s3, "b.edi", b"other")], [], lake.identity,
                                  tmp_path / "w2", NOW, "test") is None
    assert len(lake.store.abandoned_keys) == 6
    s3.put_object = real_put
    lake.export([rejected_file(s3, "c.edi", b"third")])
    manifest = lake.manifest()
    assert set(uncommitted_parts(s3, lake)) <= set(manifest["orphaned_silver_keys"])   # every leftover recorded
    assert len(manifest["orphaned_silver_keys"]) == 6 and lake.store.abandoned_keys == []


def test_an_export_is_one_chunk_in_the_live_layout(s3, tmp_path):
    lake = Lake(s3, tmp_path)
    file = rejected_file(s3, "dated.edi", b"synthetic")
    file["provenance"]["received_at"] = datetime(2026, 6, 30, 23, 59)   # the ISA date, not the S3 arrival
    result = lake.export([file])
    manifest, chunk = lake.manifest(), result["chunk_id"]
    assert manifest["complete_chunks"] == [chunk] and manifest["customer"] == "LABCORP"
    assert (manifest["silver_files"], manifest["files_seen"], manifest["files_rejected"]) == (3, 1, 1)
    tag = chunk.removesuffix("_c0000")
    assert lake.parts("edi.source_file") == [f"silver/edi.source_file/received_month=2026-06/part-{tag}-c0000-0.parquet"]
    assert lake.parts("edi.source_uri") == [f"silver/edi.source_uri/part-{tag}-c0000.parquet"]
    assert lake.parts("edi.ingest_run") == [f"silver/edi.ingest_run/part-{tag}-c0000.parquet"]
    assert all(CHUNK_PART.fullmatch(key.rsplit("/", 1)[1]) for key in s3.objects if key.endswith(".parquet"))
    (run,) = lake.rows("edi.ingest_run")
    assert (run["ingest_run_id"], run["status"], run["schema_version"]) == (chunk, "PARTIAL", "2")
    assert lake.rows("edi.source_file")[0]["ingest_run_id"] == chunk == lake.rows("edi.source_uri")[0]["ingest_run_id"]


def test_bytes_another_writer_committed_meanwhile_become_a_marker(s3, tmp_path):
    lake, other = Lake(s3, tmp_path), Lake(s3, tmp_path / "other")
    other.export([rejected_file(s3, "theirs.edi", b"same bytes")])
    result = lake.export([rejected_file(s3, "ours.edi", b"same bytes")])    # its identity predates their chunk
    assert (result["files"], result["known_hash"]) == (0, 1)
    assert len(lake.rows("edi.source_file")) == 1 and len(lake.manifest()["complete_chunks"]) == 2


def test_the_selection_ledger_is_carried_over_and_a_selection_commit_meanwhile_is_retried(s3, tmp_path, monkeypatch):
    monkeypatch.setattr(parquet_store, "SINGLE_EXPORT_CONFLICT_RETRY_MAX_SECONDS", 0)
    lake = Lake(s3, tmp_path)
    lake.export([rejected_file(s3, "a.edi", b"synthetic")])
    s3.objects["silver/selection.candidate/_runs/run1/part-0123abcd.parquet"] = b"synthetic ledger part"
    manifest = lake.manifest()
    s3.put_object(BUCKET, "silver/_manifest.json", json.dumps(manifest | {"selection": {"runs": {"run1": {}}}}).encode(),
                  IfMatch=f'"{s3.etag("silver/_manifest.json")}"')
    real_put = s3.put_object

    def selection_commits_first(Bucket, Key, Body, **kwargs):  # AgentFlow commits between our read and our put
        if Key.endswith("_manifest.json") and "selection_run2" not in s3.objects:
            s3.objects["selection_run2"] = b""
            current = json.loads(s3.objects[Key])
            current["selection"]["runs"]["run2"] = {}
            real_put(Bucket, Key, json.dumps(current).encode(), IfMatch=f'"{s3.etag(Key)}"')
        return real_put(Bucket, Key, Body, **kwargs)
    s3.put_object = selection_commits_first
    result = lake.export([rejected_file(s3, "b.edi", b"other")])
    assert result["files"] == 1
    assert lake.manifest()["selection"] == {"runs": {"run1": {}, "run2": {}}}
    assert "selection.candidate" not in lake.store.committed_parts(lake.manifest())


def test_a_silver_that_does_not_match_its_manifest_is_refused(s3, tmp_path):
    lake = Lake(s3, tmp_path)
    lake.export([rejected_file(s3, "a.edi", b"synthetic")])
    s3.objects["silver/edi.source_file/received_month=2026-07/part-adhoc_20260101T000000s00-c0000-0.parquet"] = b"x"
    lake.export([rejected_file(s3, "b.edi", b"other")])  # an uncommitted part is ignored
    key = lake.parts("edi.source_file")[0]
    s3.objects[key] += b"changed"
    with pytest.raises(LakeRefused):
        lake.reopened_identity()


def test_the_cleanup_finds_only_parts_no_manifest_will_commit(s3, tmp_path):
    lake = Lake(s3, tmp_path)
    lake.export([rejected_file(s3, "a.edi", b"synthetic")])
    stray = "silver/edi.source_file/received_month=2026-07/part-adhoc_20260101T000000s00-c0000-0.parquet"
    waiting = "silver/edi.source_file/received_month=2026-07/part-adhoc_20260101T000000s01-c0000-0.parquet"
    s3.objects[stray] = s3.objects[waiting] = b"synthetic part"
    s3.objects["silver/selection.candidate/_runs/run1/part-0123abcd.parquet"] = b"synthetic ledger part"
    s3.objects["_edi_load/_pending.json"] = json.dumps({"chunks": [{"chunk_id": "adhoc_20260101T000000s01_c0000"}]}
                                                       ).encode()
    old_enough = timedelta(seconds=-1)                  # the fake lists every object as modified at NOW
    assert [(part["key"], part["recorded"]) for part in orphaned_parts(s3, BUCKET, "silver/", old_enough)] == [
        (stray, False)]
    assert orphaned_parts(s3, BUCKET, "silver/", timedelta(days=36500)) == []   # too new


class FailingStore:
    """commit_chunk raises each error in turn, then commits."""

    def __init__(self, *errors):
        self.errors, self.calls = list(errors), 0

    def upload_chunk(self, *args):
        return "chunk"

    def commit_chunk(self, chunk, identity):
        self.calls += 1
        if self.errors:
            raise self.errors.pop(0)
        return {"chunk_id": None, "committed_files": [], "marker_rows": []}

    def abandon(self, chunk):
        pass


def export(store, tmp_path):
    return export_until_committed(store, threading.Event(), [], [], [], LakeIdentity(), tmp_path, NOW, "test")


@pytest.mark.parametrize("permanent", [error("AccessDenied", "PutObject"), error("KMS.DisabledException", "GetObject"),
                                       LakeRefused("silver files or bytes do not match the committed manifest")])
def test_a_permanent_export_failure_ends_the_export_instead_of_retrying(tmp_path, permanent):
    store = FailingStore(permanent)
    with pytest.raises(type(permanent)):
        export(store, tmp_path)
    assert store.calls == 1


def test_a_transient_export_failure_is_retried(tmp_path, monkeypatch):
    monkeypatch.setattr(parquet_store, "EXPORT_RETRY_SECONDS", 0)
    store = FailingStore(error("SlowDown", "PutObject"), LakeBusy("silver/_manifest.json kept changing"))
    assert export(store, tmp_path)["failed_attempts"] == 2


def move_of(s3: FakeS3, key: str, status="PARSED") -> dict:
    sha = hashlib.sha256(s3.objects[key]).hexdigest()
    return {"key": key, "etag": s3.etag(key), "size": len(s3.objects[key]), "sha256": sha, "file_id": "file",
            "dest": archive_key(key, sha, status, FOLDERS)}


def test_archive_key_keeps_the_name_as_a_prefix():
    sha = "a" * 64
    assert archive_key(INPUT + "x.edi", sha, "PARSED", FOLDERS) == f"{FOLDERS[0][1]}x.edi.{sha}"
    assert archive_key(INPUT + "x.edi", sha, "REJECTED", FOLDERS) == f"{FOLDERS[0][2]}x.edi.{sha}"
    assert archive_key(INPUT + "nested/x.edi", sha, "PARSED", FOLDERS) is None
    assert archive_key(f"{ORG}/ai_remits/x.edi", sha, "PARSED", FOLDERS) is None


def test_a_move_copies_then_deletes(s3):
    s3.objects[INPUT + "a.edi"] = b"loaded bytes"
    move = move_of(s3, INPUT + "a.edi")
    outcome, marker = move_one(s3, BUCKET, move)
    assert (outcome, marker["marker_kind"]) == ("moved", "ARCHIVED")
    assert INPUT + "a.edi" not in s3.objects and s3.objects[move["dest"]] == b"loaded bytes"
    assert marker["moved_from_s3_uri"] == f"s3://{BUCKET}/{INPUT}a.edi"


def test_a_crash_between_copy_and_delete_is_finished_by_a_rerun(s3):
    s3.objects[INPUT + "a.edi"] = b"loaded bytes"
    move = move_of(s3, INPUT + "a.edi")
    s3.fail_next_delete = True
    with pytest.raises(ConnectionError):
        move_one(s3, BUCKET, move)
    assert INPUT + "a.edi" in s3.objects and move["dest"] in s3.objects   # two copies, nothing lost
    outcome, marker = move_one(s3, BUCKET, move)    # copy 412, HEAD confirms, delete
    assert (outcome, marker["marker_kind"]) == ("moved", "ARCHIVED") and INPUT + "a.edi" not in s3.objects


def test_a_new_upload_around_the_move_is_neither_copied_nor_deleted(s3):
    key = INPUT + "a.edi"
    s3.objects[key] = b"loaded bytes"
    move = move_of(s3, key)
    s3.after_copy = lambda: s3.objects.__setitem__(key, b"new delivery")   # lands between copy and delete
    assert move_one(s3, BUCKET, move)[0] == "copied_source_changed"
    assert s3.objects[key] == b"new delivery" and s3.objects[move["dest"]] == b"loaded bytes"
    s3.after_copy = None
    s3.objects[INPUT + "b.edi"] = b"loaded bytes b"
    other = move_of(s3, INPUT + "b.edi")
    s3.objects[INPUT + "b.edi"] = b"replaced before the copy"
    assert move_one(s3, BUCKET, other) == ("source_changed", None)
    assert other["dest"] not in s3.objects and s3.objects[INPUT + "b.edi"] == b"replaced before the copy"


def test_the_archive_worker_moves_committed_files_and_commits_its_markers(s3, tmp_path):
    lake = Lake(s3, tmp_path)
    file = rejected_file(s3, "rejected.edi", b"not edi")
    lake.export([file])
    markers = []
    worker = ArchiveWorker(settings(tmp_path), lake.identity, markers.append, s3=s3)
    with pytest.raises(KeyError):                        # a hash that isn't committed never moves
        worker.submit(INPUT + "other.edi", "etag", 1, "0" * 64)
    for _ in range(2):                                   # submitted twice (e.g. a redelivery): moved once
        worker.submit(file["key"], file["provenance"]["s3_etag"], file["provenance"]["size_bytes"], file["sha256"])
    assert worker.drain(5)["outcomes"] == {"moved": 1}
    (marker,) = markers
    assert marker["s3_key"] == f"{FOLDERS[0][2]}rejected.edi.{file['sha256']}"
    assert marker["file_id"] == file["file_id"] and file["key"] not in s3.objects
    lake.export(markers=markers)
    assert lake.reopened_identity().plan_object(marker["s3_key"], marker["s3_etag"])[0] == "recorded"
