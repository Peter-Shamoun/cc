"""jobs/load_silver.py end to end on a local directory in place of S3: synthetic 277 and HL7 files through the
task's parser and exporter. Run from the repository root: python -m pytest jobs/test_load_silver.py -q -p no:cacheprovider"""
import hashlib
import io
import json
import shutil
from datetime import UTC, datetime
from pathlib import Path

import pyarrow.parquet as pq
import pytest
from botocore.exceptions import ClientError

from jobs import load_silver
from ingestion.task.schema import schemas  # noqa: E402
from ingestion.task.synthetic_277 import report_277  # noqa: E402
from ingestion.task.synthetic_hl7 import batch_file  # noqa: E402

SILVER_URI = "s3://lake/SONICCPL/silver/"


class Body(io.BytesIO):
    def iter_chunks(self, size):
        while chunk := self.read(size):
            yield chunk


class LocalDirectoryS3:
    """The S3 client calls load_silver and ParquetStore make, served from <root>/<bucket>/<key>."""

    def __init__(self, root: Path):
        self.root = root
        self.downloads: list[str] = []

    @staticmethod
    def _etag(path: Path) -> str:
        return hashlib.md5(path.read_bytes()).hexdigest()

    def put(self, bucket: str, key: str, body: bytes):
        path = self.root / bucket / key
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(body)

    def get_object(self, Bucket, Key, IfMatch=None):
        path = self.root / Bucket / Key
        if not path.is_file():
            raise ClientError({"Error": {"Code": "NoSuchKey"}}, "GetObject")
        if IfMatch is not None and IfMatch.strip('"') != self._etag(path):
            raise ClientError({"Error": {"Code": "PreconditionFailed"}}, "GetObject")
        if not Key.endswith((".parquet", ".json")):
            self.downloads.append(Key)
        return {"Body": Body(path.read_bytes()), "ETag": f'"{self._etag(path)}"'}

    def put_object(self, Bucket, Key, Body, ContentType, IfNoneMatch=None, IfMatch=None):
        path = self.root / Bucket / Key
        if path.exists() if IfNoneMatch == "*" else (
                IfMatch is not None and (not path.exists() or self._etag(path) != IfMatch.strip('"'))):
            raise ClientError({"Error": {"Code": "PreconditionFailed"}}, "PutObject")
        self.put(Bucket, Key, Body)

    def upload_fileobj(self, body, bucket, key):
        self.put(bucket, key, body.read())

    def get_paginator(self, operation_name):
        assert operation_name == "list_objects_v2"
        return self

    def paginate(self, Bucket, Prefix):
        bucket = self.root / Bucket
        yield {"Contents": [{"Key": path.relative_to(bucket).as_posix(), "Size": path.stat().st_size,
                             "ETag": f'"{self._etag(path)}"',
                             "LastModified": datetime.fromtimestamp(path.stat().st_mtime, UTC)}
                            for path in sorted(bucket.rglob("*"))
                            if path.is_file() and path.relative_to(bucket).as_posix().startswith(Prefix)]}


def rows_of(root: Path, table: str) -> list[dict]:
    parts = sorted((root / "lake/SONICCPL/silver" / table).rglob("*.parquet"))
    for part in parts:                                        # the part is the DDL's table, column for column
        assert pq.read_schema(part).equals(schemas()[table].remove_metadata(), check_metadata=False), part
    return [row for part in parts for row in pq.read_table(part).to_pylist()]


def run(client, tmp_path, customer="SONICCPL", **options):
    return load_silver.load_silver(
        input_uris=["s3://raw/in/"], silver_uri=SILVER_URI, customer=customer, number_of_workers=2,
        chunk_raw_megabytes=1, ephemeral_directory=tmp_path / "ephemeral", region="us-west-2", client=client,
        **options)


def test_a_load_writes_the_task_silver_with_a277_tables_and_never_loads_bytes_twice(tmp_path):
    client = LocalDirectoryS3(tmp_path / "s3")
    acknowledgment = report_277(claim="SYN-A")
    client.put("raw", "in/a.x12", acknowledgment)
    client.put("raw", "in/b_same_bytes_as_a.x12", acknowledgment)
    client.put("raw", "in/c.x12", report_277(implementation="005010X212", claim="SYN-C", extra=True, line=True))
    client.put("raw", "in/d_broken.x12", report_277(claim="SYN-D").replace(b"IEA*1*000000001", b"IEA*1*000000002"))

    totals = run(client, tmp_path)
    assert totals == {"chunks": 1, "files": 3, "loaded": 2, "rejected": 1, "known_hash": 1, "markers": 4}
    manifest = json.loads((tmp_path / "s3/lake/SONICCPL/silver/_manifest.json").read_text())
    assert (manifest["customer"], manifest["files_loaded"], manifest["files_rejected"]) == ("SONICCPL", 2, 1)
    sources = {row["original_filename"]: row for row in rows_of(tmp_path / "s3", "edi.source_file")}
    assert {name: row["parse_status"] for name, row in sources.items()} == {
        "a.x12": "PARSED", "c.x12": "PARSED", "d_broken.x12": "REJECTED"}
    assert {row["tenant_code"] for row in sources.values()} == {"SONICCPL"}
    assert sources["a.x12"]["file_kind"] == "277" and sources["d_broken.x12"]["file_kind"] == "UNKNOWN"
    markers = {row["s3_key"]: row for row in rows_of(tmp_path / "s3", "edi.source_uri")}
    assert {key: row["marker_kind"] for key, row in markers.items()} == {
        "in/a.x12": "LOADED", "in/b_same_bytes_as_a.x12": "KNOWN_HASH", "in/c.x12": "LOADED",
        "in/d_broken.x12": "LOADED"}
    assert markers["in/b_same_bytes_as_a.x12"]["file_id"] == sources["a.x12"]["file_id"]
    reports = rows_of(tmp_path / "s3", "a277.claim_report")
    assert sorted(row["report_kind"] for row in reports) == ["acknowledgment", "status_response"]
    assert len(rows_of(tmp_path / "s3", "a277.status")) == 1 + 5
    assert len(rows_of(tmp_path / "s3", "a277.service_line_report")) == 1
    assert {row["owner_table"] for row in rows_of(tmp_path / "s3", "edi.entity")} == {"a277.hl"}
    (run_row,) = rows_of(tmp_path / "s3", "edi.ingest_run")
    assert (run_row["status"], run_row["triggered_by"]) == ("PARTIAL", load_silver.TRIGGERED_BY)
    assert not any((tmp_path / "ephemeral").iterdir())

    # Again: every object is recorded, so nothing is downloaded or committed.
    client.downloads.clear()
    assert run(client, tmp_path)["chunks"] == 0 and not client.downloads

    # A new file is loaded; committed bytes at a new key are recognized by their ETag, without a download.
    client.put("raw", "in/e.x12", report_277(claim="SYN-E"))
    shutil.copy(tmp_path / "s3/raw/in/c.x12", tmp_path / "s3/raw/in/f_same_bytes_as_c.x12")
    totals = run(client, tmp_path)
    assert (totals["loaded"], totals["known_hash"], client.downloads) == (1, 1, ["in/e.x12"])
    assert len(rows_of(tmp_path / "s3", "a277.claim_report")) == 3

    with pytest.raises(load_silver.LoadRefused, match="another customer"):
        run(client, tmp_path, customer="BRLI")


def test_an_environment_override_of_the_arguments_is_refused(tmp_path, monkeypatch):
    monkeypatch.setenv("SILVER_URI", "s3://other/LABCORP/silver/")
    with pytest.raises(load_silver.LoadRefused, match="SILVER_URI"):
        run(LocalDirectoryS3(tmp_path / "s3"), tmp_path)


def test_hl7_is_loaded_only_with_accept_hl7_and_joins_a_lake_that_has_none(tmp_path):
    client = LocalDirectoryS3(tmp_path / "s3")
    client.put("raw", "in/a.x12", report_277(claim="SYN-A"))
    assert run(client, tmp_path)["loaded"] == 1                 # the lake exists before its first HL7 file
    assert not (tmp_path / "s3/lake/SONICCPL/silver/hl7.message").exists()

    january, february = datetime(2026, 1, 31, 23, 50), datetime(2026, 2, 1, 22, 0)
    files = [batch_file(1, january, 40), batch_file(2, february, 30, cancel=True),
             batch_file(3, february, 12000)]                    # about 10 MB: its rows are staged while it is parsed
    assert len(files[2][1]) > load_silver.ingestion_task.UNIT_RAW_BYTES_LIMIT
    for name, body in files:
        client.put("raw", f"in/hl7/{name}", body)
    client.put("raw", "in/hl7/cut_off.DAT", files[0][1][:5000])
    totals = run(client, tmp_path, accept_hl7=True)
    assert (totals["loaded"], totals["rejected"]) == (3, 1)

    sources = {row["original_filename"]: row for row in rows_of(tmp_path / "s3", "edi.source_file")}
    assert {name: sources[name]["file_kind"] for name, _ in files} == {name: "HL7" for name, _ in files}
    assert sources["cut_off.DAT"]["parse_status"] == "REJECTED"
    assert {sources[name]["received_at"] for name, _ in files} == {january, february}    # FHS-7, not the S3 arrival
    silver = tmp_path / "s3/lake/SONICCPL/silver"
    assert sorted(path.name for path in (silver / "hl7.segment").iterdir()) == [
        "received_month=2026-01", "received_month=2026-02"]
    segments, messages = rows_of(tmp_path / "s3", "hl7.segment"), rows_of(tmp_path / "s3", "hl7.message")
    lines = sum(len([line for line in body.replace(b"\n", b"\r").split(b"\r") if line]) for _, body in files)
    assert len(segments) == lines and len({(row["file_id"], row["seg_ord"]) for row in segments}) == lines
    assert len(messages) == sum(body.count(b"MSH|") for _, body in files)
    assert sum(row["segment_count"] for row in messages) == sum(row["message_uid"] is not None for row in segments)
    assert len(rows_of(tmp_path / "s3", "hl7.batch")) == 3
    assert len(rows_of(tmp_path / "s3", "hl7.charge")) == sum(body.count(b"FT1|") for _, body in files)
    assert len(rows_of(tmp_path / "s3", "a277.claim_report")) == 1 and not (silver / "edi.segment/received_month=2026-01").exists()

    # Without the flag an HL7 file is what it was before: not X12, REJECTED.
    client.put("raw", "in/hl7/later.DAT", batch_file(4, february, 5)[1])
    totals = run(client, tmp_path)
    assert (totals["loaded"], totals["rejected"]) == (0, 1)
