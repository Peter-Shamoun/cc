"""Local-only: actual ingestion parser/writer with simulator EDI, no AWS.

Candidate selection moved to AgentFlow; its tests are in
tests/labcorp_candidate_selection/ there.
"""
import hashlib
import io
import json
from datetime import datetime
from pathlib import Path

import duckdb
import pyarrow as pa
import pyarrow.parquet as pq
import pytest
from botocore.exceptions import ClientError

from claimclarity_sim.edi_mock import X12, interchange, Scenario, generate
from claimclarity_sim.x12_validate import tokenize
from ingestion.task.ingestion_task import UnitBuilder, UnitRows, message_objects
from ingestion.task.parser import parse_file, ParseError, SEGMENT_FIELDS
from ingestion.task.schema import DDL, conform, schemas
from ingestion.task.settings import Settings
from ingestion.task.lake_identity import LakeIdentity
from ingestion.task.parquet_store import ParquetStore, StaleChunk, arrow_file_batches, split_uri

NOW = datetime(2026, 7, 15)


@pytest.fixture(autouse=True)
def forbid_real_aws(monkeypatch):
    def refused(*args, **kwargs):
        raise AssertionError("This test must not create an AWS client")
    monkeypatch.setattr("boto3.client", refused)


def settings(tmp_path):
    return Settings(silver_uri="s3://synthetic/silver/",
        bucket="synthetic", org_alias="raw", archive_raw_files=False,
        queue_url="https://sqs.us-west-2.amazonaws.com/000000000000/synthetic",
        ephemeral_directory=tmp_path)


def edi(kind, style="A"):
    tx = X12(style)
    if kind == "837":
        for segment in [
            ("BHT", "0019", "00", "EXAMPLE", "20260701", "1200", "CH"),
            ("HL", "1", "", "20", "1"), ("NM1", "85", "2", "EXAMPLE LAB", "", "", "", "", "XX", "1234567890"),
            ("HL", "2", "1", "22", "0"), ("SBR", "P", "18"),
            ("NM1", "IL", "1", "DOE", "JANE", "", "", "", "MI", "EXAMPLE"),
            ("N4", "EXAMPLE", "CA", "90000"), ("DMG", "D8", "19800101", "F"),
            ("NM1", "PR", "2", "EXAMPLE PAYER", "", "", "", "", "PI", "EXAMPLE"),
            ("CLM", "TEST-PCN", "100", "", "", tx.c("11", "B", "1"), "Y", "A", "Y", "Y"),
            ("HI", tx.c("ABK", "Z000")), ("LX", "1"),
            ("SV1", tx.c("HC", "87491"), "100", "UN", "1", "", "", "1"),
            ("DTP", "472", "D8", "20260701"), ("NTE", "ADD", "Synthetic note"),
            ("LIN", "", "N4", "00000000001"), ("CTP", "", "", "", "1", "UN"),
        ]:
            tx.s(*segment)
    else:
        tx.s("BPR", "I", "0", "C", "NON", "", "", "", "", "", "", "", "", "", "", "", "20260710")
        tx.s("TRN", "1", "CHECK", "EXAMPLE")
        tx.s("N1", "PR", "EXAMPLE PAYER", "PI", "EXAMPLE")
        tx.s("LX", "1")
        tx.s("CLP", "TEST-PCN", "4", "100", "0", "0", "CI", "EXAMPLE-ICN")
        tx.s("SVC", tx.c("HC", "87491"), "100", "0", "", "1")
        tx.s("DTM", "472", "20260701")
        tx.s("CAS", "CO", "97", "100")
        tx.s("LQ", "HE", "M15")
        tx.s("QTY", "CA", "1")
    return interchange(style, "EXAMPLE", "RECEIVER", NOW.date(), 1,
        "HC" if kind == "837" else "HP", "005010X222A1" if kind == "837" else "005010X221A1",
        [tx], kind).encode()


def metadata(body, key):
    return dict(s3_uri=f"s3://synthetic/raw/{key}", s3_bucket="synthetic", s3_key=f"raw/{key}",
        s3_version_id="v1", size_bytes=len(body), sha256=hashlib.sha256(body).hexdigest(),
        received_at=NOW, compression="none", character_encoding="ascii")


def raw_file(tmp_path, body, key):
    raw = tmp_path / f"{key}.edi"
    raw.write_bytes(body)
    provenance = metadata(body, key) | {"s3_etag": hashlib.md5(body).hexdigest(), "s3_last_modified": NOW}
    return {"receipt": "receipt", "key": provenance["s3_key"], "raw_path": str(raw), "provenance": provenance,
            "sha256": provenance["sha256"],
            "file_id": hashlib.sha1(f"{provenance['s3_key']}#v1".encode()).hexdigest()[:16], "seconds": {}}


def stage_unit(tmp_path, *bodies_and_keys):
    """Parse files with the task's parser-process code into one staged unit; returns (unit directory, files)."""
    units = []
    builder = UnitBuilder(settings(tmp_path), str(tmp_path / "parsed"), units.append)
    files = [raw_file(tmp_path, body, key) for body, key in bodies_and_keys]
    for file in files:
        builder.add_raw_file(file)
    builder.write_unit()
    assert all(not Path(file["raw_path"]).exists() for file in files)
    (unit,) = units
    assert all("failure" not in file for file in unit["files"])
    return Path(unit["directory"]), unit["files"]


def stage(tmp_path, body, key):
    directory, (file,) = stage_unit(tmp_path, (body, key))
    return directory, file


def table_rows(directory, table):
    return pa.Table.from_batches(list(arrow_file_batches(directory / f"{table}.arrow"))).to_pylist()


@pytest.mark.parametrize("kind", ["835", "837"])
@pytest.mark.parametrize("style", ["A", "B", "C"])
def test_simulator_envelopes_roundtrip(tmp_path, kind, style):
    body = edi(kind, style)
    directory, file = stage(tmp_path, body, kind)
    tokens, separator, _, _ = tokenize(body.decode())
    spine = table_rows(directory, "edi.segment")
    assert len(spine) == len(tokens) == file["source_row"]["segment_count"]
    for segment, token in zip(spine, tokens, strict=True):
        span = body[segment["byte_offset"]:segment["byte_offset"] + segment["byte_length"]]
        assert span.decode().replace("\r", "").replace("\n", "") == separator.join(token)
    # Segments without a table in the live silver are misc rows, owned as edi_load owns them
    misc = {(row["segment_id"], row["owner_table"]) for row in table_rows(directory, "edi.misc_segment")}
    expected = {("LX", "r835.payment"), ("QTY", "r835.service_payment")} if kind == "835" else {
        ("NTE", "c837.service_line"), ("LIN", "c837.service_line"), ("CTP", "c837.service_line")}
    assert expected <= misc
    if kind == "835":
        (payment,), (claim,) = table_rows(directory, "r835.payment"), table_rows(directory, "r835.claim_payment")
        assert payment["payment_uid"] == payment["txn_uid"] + "/pay"
        lx = next(row for row in table_rows(directory, "edi.misc_segment") if row["segment_id"] == "LX")
        assert claim["header_number_uid"] == lx["misc_uid"]


class MemoryS3:
    def __init__(self):
        self.objects = {}
        self.fail_csv_once = False

    def get_object(self, Bucket, Key):
        if (Bucket, Key) not in self.objects:
            raise ClientError({"Error": {"Code": "NoSuchKey"}}, "GetObject")
        body = self.objects[Bucket, Key]
        return {"Body": io.BytesIO(body), "ETag": hashlib.sha256(body).hexdigest()}

    def put_object(self, Bucket, Key, Body, **kwargs):
        old = self.objects.get((Bucket, Key))
        if (kwargs.get("IfNoneMatch") == "*" and old is not None or
            "IfMatch" in kwargs and (old is None or hashlib.sha256(old).hexdigest() != kwargs["IfMatch"])):
            raise ClientError({"Error": {"Code": "PreconditionFailed"}}, "PutObject")
        if Key.endswith(".csv") and self.fail_csv_once:
            self.fail_csv_once = False
            raise OSError("synthetic interrupted CSV export")
        self.objects[Bucket, Key] = Body.read() if hasattr(Body, "read") else Body

    def upload_fileobj(self, body, bucket, key, **kwargs):
        self.put_object(bucket, key, body.read())

    def get_paginator(self, operation):
        objects = self.objects

        class Paginator:
            def paginate(self, Bucket, Prefix):
                yield {"Contents": [{"Key": key, "Size": len(body)} for (bucket, key), body in sorted(objects.items())
                                    if bucket == Bucket and key.startswith(Prefix)]}
        return Paginator()


class LocalStore(ParquetStore):
    def __init__(self, config):
        self.settings = config
        self.bucket, self.prefix = split_uri(config.silver_uri)
        self.lake_root = self.prefix.removesuffix("silver/")
        self.manifest_key = self.prefix + "_manifest.json"
        self.run_id = "local"
        self.abandoned_keys = []
        self.s3 = MemoryS3()

    def snapshot(self):
        return self.read_manifest()

    def query_session(self, manifest):
        """Local DuckDB views over the published parts, to check what ingestion wrote."""
        con = duckdb.connect()
        con.execute(DDL)
        con.execute("ATTACH ':memory:' AS silver; USE silver")
        for table in schemas():
            namespace, _ = table.split(".")
            con.execute(f"CREATE SCHEMA IF NOT EXISTS {namespace}")
            keys = [key for keys in self.committed_parts(manifest).get(table, {}).values() for key in keys]
            if keys:
                data = pa.concat_tables([pq.read_table(io.BytesIO(self.s3.objects[self.bucket, key])) for key in keys])
                name = table.replace(".", "_")
                con.register(name, data)
                con.execute(f"CREATE VIEW {table} AS SELECT * FROM {name}")
            else:
                con.execute(f"CREATE TABLE {table} AS SELECT * FROM memory.{table}")
        return con


def export(store, tmp_path, directories, files, export_id):
    identity = LakeIdentity()
    store.catch_up(identity)
    return store.export_slot(directories, files, [], tmp_path / "export" / export_id, identity, NOW, "sqs")


def prepare_store(tmp_path):
    store = LocalStore(settings(tmp_path))
    for kind in ("835", "837"):
        directory, file = stage(tmp_path, edi(kind), kind)
        export(store, tmp_path, [directory], [file], f"export-{kind}")
        # A redelivered message for the same object version must not append additional parts.
        before = store.snapshot()[0]
        assert export(store, tmp_path, [directory], [file], f"replay-{kind}")["chunk_id"] is None
        assert store.snapshot()[0] == before
    return store


def test_queue_scope_and_bad_envelope(tmp_path):
    config = settings(tmp_path)
    assert message_objects(json.dumps({"s3_uri": "s3://other/raw/example"}), config) == []   # deleted, not redelivered
    archived = f"s3://synthetic/{config.processed_prefixes[0].split('/', 3)[3]}a.edi.{'0' * 64}"
    assert message_objects(json.dumps({"s3_uri": archived}), config) == []
    body = edi("835")
    with pytest.raises(ParseError):
        parse_file(body.split(b"~IEA")[0] if b"~IEA" in body else body[:body.index(b"IEA")],
                   "file", "LABCORP", metadata(body, "bad"), "run", NOW)


def test_eventbridge_object_created(tmp_path):
    config = settings(tmp_path)
    key = config.source_prefixes[0].split("/", 3)[3] + "a+b%20c.edi"
    event = {"source": "aws.s3", "detail-type": "Object Created",
             "detail": {"bucket": {"name": "synthetic"},
                        "object": {"key": key, "version-id": "v1", "etag": '"abc"', "size": 7}}}
    assert message_objects(json.dumps(event), config) == [
        {"bucket": "synthetic", "key": key, "version_id": "v1", "etag": "abc", "size_bytes": 7}]
    wrapped = json.dumps({"Message": json.dumps(event)})
    assert message_objects(wrapped, config)[0]["key"] == key
    with pytest.raises(ValueError, match="unexpected"):
        message_objects(json.dumps({**event, "detail-type": "Object Deleted"}), config)


def test_generated_simulator_corpus(tmp_path):
    out = tmp_path / "generated"
    truth = generate(out, Scenario.stress(days=2, volume_scale=.03, seed=3), ["labcorp"], return_claims=False)
    counts = {"835": 0, "837P": 0}
    for index, item in enumerate(truth["tenants"]["labcorp"]["files"]):
        if item["expect"] == "rejected":
            continue
        key = f"labcorp/raw/received_date={item['day']}/{item['kind']}/{item['name']}"
        body = (out / key).read_bytes()
        directory, file = stage(tmp_path, body, f"generated-{index}")
        counts[file["source_row"]["file_kind"]] += 1
        for path in directory.glob("*.arrow"):
            conform(path.stem, pa.Table.from_batches(list(arrow_file_batches(path))))
    assert all(counts.values()), counts


@pytest.mark.parametrize("kind", ["835", "837"])
def test_incremental_flush_matches_buffered_parser(tmp_path, monkeypatch, kind):
    from ingestion.task import parser
    body = edi(kind)
    expected = parse_file(body, "expected", "LABCORP", metadata(body, kind), "run", NOW)
    monkeypatch.setattr(parser, "TEXT_CHUNK_CHARS", 128)
    monkeypatch.setattr(UnitRows, "after_chunk", lambda sink: sink.write(final=False))
    directory, file = stage(tmp_path, body, kind)
    for table, rows in expected.items():
        if table == "edi.source_file" or not rows:
            continue
        expected_rows = [dict(zip(SEGMENT_FIELDS, row)) for row in rows] if table == "edi.segment" else rows
        expected_rows = conform(table, expected_rows).to_pylist()
        # Substitute the deterministic per-file identity used by the real worker.
        expected_rows = json.loads(json.dumps(expected_rows, default=str).replace("expected", file["file_id"]))
        actual = json.loads(json.dumps(table_rows(directory, table), default=str))
        assert actual == expected_rows, table


def test_content_duplicate_and_conditional_publication(tmp_path):
    store = prepare_store(tmp_path)
    initial, stale_etag = store.snapshot()
    before = initial["silver_files"]
    directory, file = stage(tmp_path, edi("835"), "duplicate-key")
    assert export(store, tmp_path, [directory], [file], "export-duplicate")["known_hash"] == 1
    manifest, _ = store.snapshot()
    assert manifest["silver_files"] == before + 2                     # only its marker and ingest_run parts
    with store.query_session(manifest) as con:                         # duplicate content: a marker only
        assert con.execute("SELECT count(*) FROM edi.source_file WHERE s3_key = 'raw/duplicate-key'").fetchall() == [(0,)]
        assert con.execute("SELECT marker_kind FROM edi.source_uri WHERE s3_key = 'raw/duplicate-key'").fetchall() == [("KNOWN_HASH",)]
    reads = iter([(initial, stale_etag)] * 2)                          # a writer holding a stale manifest
    real_read = store.read_manifest
    store.read_manifest = lambda: next(reads, None) or real_read()
    with pytest.raises(StaleChunk):                                    # the lake changed under its chunk
        export(store, tmp_path, [directory], [file], "export-stale")
    assert len(store.abandoned_keys) == 2                              # for the next commit's orphaned_silver_keys


def test_a_gathered_slot_is_one_chunk_partitioned_by_received_month(tmp_path):
    store = LocalStore(settings(tmp_path))
    directory, files = stage_unit(tmp_path, (edi("835"), "gathered-835"), (edi("837"), "gathered-837"))
    result = export(store, tmp_path, [directory], files, "export-gathered")
    assert (result["files"], result["loaded"], result["known_hash"]) == (2, 2, 0)
    manifest, _ = store.snapshot()
    assert manifest["complete_chunks"] == [result["chunk_id"]] and manifest["files_seen"] == 2
    tag = result["chunk_id"].removesuffix("_c0000")
    assert store.committed_parts(manifest)["edi.segment"] == {
        result["chunk_id"]: [f"silver/edi.segment/received_month=2026-07/part-{tag}-c0000-0.parquet"]}
    with store.query_session(manifest) as con:
        assert con.execute("SELECT count(DISTINCT ingest_run_id), count(*) FROM edi.source_file").fetchall() == [(1, 2)]
        assert con.execute("SELECT files_seen, files_loaded FROM edi.ingest_run").fetchall() == [(2, 2)]
        assert con.execute("SELECT count(*) FROM edi.segment").fetchall()[0][0] == sum(
            file["source_row"]["segment_count"] for file in files)


class StreamingBody(io.BytesIO):
    def iter_chunks(self, size):
        return iter(lambda: self.read(size), b"")


class FakeSqs:
    """An SQS queue of {s3_uri, version_id} messages: receive hides, delete removes, nothing reappears."""

    def __init__(self, bodies):
        self.waiting = [(f"receipt-{n}", body) for n, body in enumerate(bodies)]
        self.deleted = []

    def receive_message(self, QueueUrl, MaxNumberOfMessages, **kwargs):
        taken, self.waiting = self.waiting[:MaxNumberOfMessages], self.waiting[MaxNumberOfMessages:]
        return {"Messages": [{"ReceiptHandle": receipt, "Body": body} for receipt, body in taken]}

    def delete_message(self, QueueUrl, ReceiptHandle):
        self.deleted.append(ReceiptHandle)

    def change_message_visibility_batch(self, QueueUrl, Entries):
        return {}


def test_the_task_runs_end_to_end_with_parser_processes_slots_and_queue_deletes(tmp_path, monkeypatch):
    from types import SimpleNamespace
    from ingestion.task import ingestion_task
    raw = {f"raw/ai_remits/input/file-{n}.edi": edi(kind) for n, kind in enumerate(["835", "837", "835", "837"])}
    raw["raw/ai_remits/input/not-x12.edi"] = b"not an X12 interchange"
    lake = MemoryS3()

    def get_object(Bucket, Key, VersionId=None, **kwargs):
        if Bucket == "synthetic" and Key in raw:
            return {"Body": StreamingBody(raw[Key]), "VersionId": "v1", "ContentLength": len(raw[Key]),
                    "ETag": f'"{hashlib.md5(raw[Key]).hexdigest()}"', "LastModified": NOW.replace(tzinfo=__import__("datetime").timezone.utc)}
        return MemoryS3.get_object(lake, Bucket, Key)
    lake.get_object = get_object
    sqs = FakeSqs([json.dumps({"s3_uri": f"s3://synthetic/{key}", "version_id": "v1"}) for key in raw])
    monkeypatch.setattr("boto3.client", lambda service, **kwargs: sqs if service == "sqs" else lake)
    monkeypatch.setattr("boto3.session.Session", lambda: SimpleNamespace(client=lambda *args, **kwargs: lake))
    config = settings(tmp_path).model_copy(update={"parser_processes": 2, "download_threads": 2,
                                                   "slot_idle_export_seconds": 0.5, "exit_when_idle_seconds": 2})
    ingestion_task.run(config, __import__("threading").Event())

    assert sorted(sqs.deleted) == [f"receipt-{n}" for n in range(5)]     # the unparseable file is committed too
    store = LocalStore(config)
    store.s3 = lake
    manifest, _ = store.snapshot()
    assert manifest["files_seen"] == 3                                 # each content once, one of them REJECTED ...
    with store.query_session(manifest) as con:                         # ... and every key has a marker
        assert con.execute("SELECT parse_status, count(*) FROM edi.source_file GROUP BY 1 ORDER BY 1").fetchall() == [
            ("PARSED", 2), ("REJECTED", 1)]
        (message,), = con.execute("SELECT parse_messages[1] FROM edi.source_file WHERE parse_status = 'REJECTED'"
                                  ).fetchall()
        assert message.startswith("parse: NOT_X12 (first_bytes=not ): not an X12 interchange (no ISA) [ParseError")
        assert con.execute("SELECT marker_kind, count(*) FROM edi.source_uri GROUP BY 1 ORDER BY 1").fetchall() == [
            ("KNOWN_HASH", 2), ("LOADED", 3)]
        for table in ("r835.claim_payment", "c837.claim"):           # duplicate content adds no claim/remit rows
            assert con.execute(f"SELECT count(DISTINCT file_id) FROM {table}").fetchall() == [(1,)], table
    assert not any(Path(tmp_path).glob("ingestion-*"))                 # the ephemeral directory is removed
