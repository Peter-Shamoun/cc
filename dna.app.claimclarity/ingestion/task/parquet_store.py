"""The live LABCORP silver on S3, written in jobs/edi_load.py's chunk layout and committed through its manifest.

    <silver>/<schema>.<table>/received_month=YYYY-MM/part-<tag>-c0000-0.parquet    every parsed table + edi.source_file
    <silver>/edi.ingest_run/part-<tag>-c0000.parquet                                unpartitioned
    <silver>/edi.source_uri/part-<tag>-c0000.parquet                                unpartitioned
    <silver>/_manifest.json                                                         the commit log

One export is one chunk: its tag (adhoc_YYYYmmddTHHMMSSsNN) is reserved under <lake>/_edi_load/run_tags/ as edi_load
reserves it, and its id <tag>_c0000 is the edi.ingest_run_id of every row it writes. received_month is the month of
the file's received_at (its ISA09/ISA10 interchange date, else its S3 arrival) and exists only as the directory. The
parts are uploaded first (upload_chunk); then one conditional put of _manifest.json appends the chunk to
complete_chunks and adds its part count, bytes and file totals (commit_chunk). Readers take only parts of complete
chunks, and a concurrent writer makes the put fail instead of losing an update. A put lost to another commit is tried
again with the same parts on the newer manifest, unless that commit holds some of the chunk's hashes or keys: then
the chunk is uploaded again. Parts that will never be committed (abandon) are listed in the manifest's
orphaned_silver_keys at the task's next commit (one with nothing else to write too), minus any part committed after
all by a put whose response was lost; the task cannot delete from silver. Before the put, the listing of silver must match the new manifest's part
count and bytes (as edi_load's live_silver_keys_by_table checks). The manifest's written_by and parser_version stay as
edi_load wrote them; each chunk's edi.ingest_run row names this task's parser. Nothing else is touched: not
_edi_load/_pending.json, not gold, and not AgentFlow's candidate selection ledger (the manifest's "selection" key and
the selection.* directories, outside the chunk totals), which every put carries over from the manifest it read.

Identity is by content (lake_identity.py): every export first reads the edi.source_file and edi.source_uri parts of
committed chunks the identity has not read (catch_up), then skips the hashes they hold.
"""
from __future__ import annotations

import concurrent.futures
import io
import json
import random
import re
import time
import shutil
import threading
import uuid
from collections import Counter, defaultdict
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import urlparse

import boto3
import pyarrow as pa
import pyarrow.compute as pc
import pyarrow.parquet as pq
import structlog
from botocore.exceptions import ClientError

from .lake_identity import LakeIdentity, uri_marker
from .parser import PARSER_VERSION, TABLES
from .schema import SCHEMA_VERSION, conform, schemas
from .settings import AWS_REGION, Settings

PARQUET_ROW_GROUP_BYTES = 64 * 1024**2          # Arrow bytes gathered into one row group
URI_TABLE = "edi.source_uri"
CHUNK_PART = re.compile(r"^part-(adhoc_\d{8}T\d{6}(?:s\d{2})?)-c(\d{4})(?:-\d+)?\.parquet$")   # edi_load's names
SOURCE_FILE_COLUMNS = ["file_id", "s3_key", "s3_etag", "sha256", "parse_status", "duplicate_of_file_id"]
MARKER_COLUMNS = ["s3_key", "s3_etag", "sha256"]
LAKE_READ_THREADS = 16
SELECTION_PREFIX = "selection."                  # AgentFlow's ledger directories, as in jobs/edi_load.py
PARSER_NAME = "ingestion.task.parser"
WRITTEN_BY = "ingestion.task"                    # only in an empty lake's manifest; edi_load's otherwise
EXPORT_RETRY_SECONDS = 10
EXPORT_RETRY_MAX_SECONDS = 60
MANIFEST_CONFLICT_RETRY_MAX_SECONDS = 15        # random wait before putting a chunk again
MANIFEST_PUT_ATTEMPTS = 5                        # ... and for export_slot, its attempts and shorter wait
SINGLE_EXPORT_CONFLICT_RETRY_MAX_SECONDS = 1
log = structlog.get_logger(__name__)


class LakeRefused(RuntimeError):
    """The silver is not one this task may write: another customer, or parts that don't match its manifest. Retrying
    cannot fix it, so an export that raises it ends the task."""


class LakeBusy(RuntimeError):
    """Other writers kept the lake changing (manifest puts or chunk tags); a later export attempt can succeed."""


class ManifestConflict(LakeBusy):
    """The manifest changed between its read and the put: the same uploaded chunk can be put again."""


class StaleChunk(RuntimeError):
    """Another writer committed some of an uploaded chunk's hashes or keys: the chunk must be uploaded again."""


# S3 refusals that the same request, retried, keeps getting: the task's role, the bucket, or the KMS key is wrong
PERMANENT_S3_ERROR_CODES = {"AccessDenied", "AllAccessDisabled", "InvalidAccessKeyId", "NoSuchBucket",
                            "SignatureDoesNotMatch"}


def is_permanent(error: BaseException) -> bool:
    """A failed export no retry can fix: the lake is refused, or S3/KMS denies the task."""
    if isinstance(error, LakeRefused):
        return True
    if isinstance(error, ClientError):
        code = error.response.get("Error", {}).get("Code", "")
        return code in PERMANENT_S3_ERROR_CODES or code.startswith("KMS.")
    return False


def split_uri(uri: str) -> tuple[str, str]:
    parsed = urlparse(uri)
    if parsed.scheme != "s3" or not parsed.netloc:
        raise ValueError("expected s3://bucket/key")
    return parsed.netloc, parsed.path.lstrip("/")


def is_conflict(error: ClientError) -> bool:
    return error.response["Error"]["Code"] in ("PreconditionFailed", "ConditionalRequestConflict", "412", "409")


def utc_now() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


def arrow_file_batches(path: Path):
    """The record batches of one staged .arrow file, one in memory at a time."""
    with pa.memory_map(str(path)) as source:
        reader = pa.ipc.open_file(source)
        for number in range(reader.num_record_batches):
            yield reader.get_batch(number)


class PartitionWriter:
    """One local Parquet file, written a row group at a time."""

    def __init__(self, path: Path, schema: pa.Schema):
        self.path, self.schema = path, schema
        self.writer = pq.ParquetWriter(str(path), schema, compression="zstd")
        self.pending, self.pending_bytes, self.rows = [], 0, 0

    def write(self, batch: pa.RecordBatch):
        self.pending.append(batch)
        self.pending_bytes += batch.nbytes
        self.rows += batch.num_rows
        if self.pending_bytes >= PARQUET_ROW_GROUP_BYTES:
            self._flush()

    def _flush(self):
        if self.pending:
            self.writer.write_table(pa.Table.from_batches(self.pending, schema=self.schema))
            self.pending, self.pending_bytes = [], 0

    def close(self):
        self._flush()
        self.writer.close()


def empty_manifest(customer_code: str) -> dict:
    """jobs/edi_load.py empty_silver_manifest's shape, for a lake nothing has been committed to yet."""
    return {"customer": customer_code, "written_by": WRITTEN_BY, "parser_version": PARSER_VERSION,
            "complete_chunks": [], "orphaned_silver_keys": [], "silver_files": 0, "silver_bytes": 0,
            "files_seen": 0, "files_loaded": 0, "files_rejected": 0, "files_duplicate": 0, "raw_bytes": 0}


@dataclass
class UploadedChunk:
    """A chunk whose parts are in silver but not yet in the manifest (chunk_id None: nothing to write). lake_view is
    what the identity knew of the watched hashes and locations when the parts were written."""
    chunk_id: str | None
    keys: list[str]
    totals: dict[str, int]                              # added to the manifest's counts at the commit
    result: dict
    watched: tuple[set[str], set[tuple[str, str | None]]]
    lake_view: tuple


class ParquetStore:
    def __init__(self, settings: Settings):
        self.settings = settings
        self.bucket, self.prefix = split_uri(settings.silver_uri)
        self.lake_root = self.prefix.removesuffix("silver/")
        self.s3 = boto3.client("s3", region_name=AWS_REGION)
        self.manifest_key = self.prefix + "_manifest.json"
        self.run_id = uuid.uuid4().hex                  # the manifest's run_id after this task's commits
        # uncommitted parts for the next commit's orphaned_silver_keys; a key whose upload failed may not exist
        self.abandoned_keys: list[str] = []

    # --- reading the lake -----------------------------------------------------------------------------------------
    def read_manifest(self) -> tuple[dict, str | None]:
        try:
            response = self.s3.get_object(Bucket=self.bucket, Key=self.manifest_key)
        except ClientError as error:
            if error.response["Error"]["Code"] in ("NoSuchKey", "404"):
                log.info("manifest not found; the lake is empty", bucket=self.bucket, manifest_key=self.manifest_key)
                return empty_manifest(self.settings.customer_code), None
            # AccessDenied included: an unreadable manifest is not an empty lake (its committed hashes would be
            # loaded again), so the task stops and ECS shows why
            log.error("manifest read failed", bucket=self.bucket, manifest_key=self.manifest_key,
                      error_code=error.response["Error"]["Code"], exc_info=error)
            raise
        with response["Body"] as body:
            manifest = json.loads(body.read())
        if manifest.get("customer") != self.settings.customer_code:
            log.error("manifest refused: it belongs to another customer", manifest_key=self.manifest_key,
                      manifest_customer=manifest.get("customer"), expected_customer=self.settings.customer_code)
            raise LakeRefused("silver/_manifest.json belongs to another customer")
        return manifest, response["ETag"]

    def committed_parts(self, manifest: dict) -> dict[str, dict[str, list[str]]]:
        """{table: {chunk_id: [keys]}} for the parts of the manifest's complete chunks. Their count and bytes must be
        the manifest's silver_files and silver_bytes, and every Parquet name must be in the chunk layout."""
        complete = set(manifest["complete_chunks"])
        parts: dict[str, dict[str, list[str]]] = defaultdict(lambda: defaultdict(list))
        count = size = 0
        for page in self.s3.get_paginator("list_objects_v2").paginate(Bucket=self.bucket, Prefix=self.prefix):
            for item in page.get("Contents", []):
                key = item["Key"]
                if not key.endswith(".parquet") or key.removeprefix(self.prefix).startswith(SELECTION_PREFIX):
                    continue
                match = CHUNK_PART.fullmatch(key.rsplit("/", 1)[-1])
                if match is None:
                    log.error("silver refused: a Parquet filename is outside the chunk layout", s3_key=key)
                    raise LakeRefused("silver contains a Parquet filename outside the chunk layout")
                chunk_id = f"{match[1]}_c{match[2]}"
                if chunk_id in complete:
                    parts[key.removeprefix(self.prefix).split("/", 1)[0]][chunk_id].append(key)
                    count += 1
                    size += item["Size"]
        if (count, size) != (manifest["silver_files"], manifest["silver_bytes"]):
            log.error("silver refused: its committed parts do not match the manifest", listed_parts=count,
                      listed_bytes=size, manifest_parts=manifest["silver_files"],
                      manifest_bytes=manifest["silver_bytes"])
            raise LakeRefused("silver files or bytes do not match the committed manifest")
        return parts

    def read_rows(self, keys: list[str], columns: list[str]):
        """Each part's rows (only columns), as the parts are read in parallel."""
        def read(key: str) -> list[dict]:
            with self.s3.get_object(Bucket=self.bucket, Key=key)["Body"] as body:
                return pq.read_table(io.BytesIO(body.read()), columns=columns).to_pylist()

        with concurrent.futures.ThreadPoolExecutor(LAKE_READ_THREADS) as pool:
            yield from pool.map(read, keys)

    def catch_up(self, identity: LakeIdentity) -> tuple[dict, str | None]:
        """Read the manifest and every committed chunk the identity has not read yet: its source files and markers.
        At startup that is the whole lake (about 1.1M source files and 1.9M markers on LABCORP)."""
        started = time.monotonic()
        manifest, etag = self.read_manifest()
        parts = self.committed_parts(manifest)
        with identity.lock:
            new_chunks = set(manifest["complete_chunks"]) - identity.chunks
            is_first_read = not identity.chunks
        if new_chunks:
            (log.info if is_first_read else log.debug)("reading committed chunks into the identity",
                                                       new_chunks=len(new_chunks))
            def keys_of(table: str) -> list[str]:
                return [key for chunk, keys in parts.get(table, {}).items() if chunk in new_chunks for key in keys]

            for rows in self.read_rows(keys_of("edi.source_file"), SOURCE_FILE_COLUMNS):
                identity.record_lake(set(), rows, [])
            for rows in self.read_rows(keys_of(URI_TABLE), MARKER_COLUMNS):
                identity.record_lake(set(), [], rows)
            identity.record_lake(new_chunks, [], [])
            with identity.lock:
                hashes, uris = len(identity.status_of_sha), len(identity.uri_seen)
            (log.info if is_first_read else log.debug)(
                "caught up with the lake", new_chunks=len(new_chunks),
                committed_chunks=len(manifest["complete_chunks"]), known_hashes=hashes, known_uris=uris, seconds=round(time.monotonic() - started, 2))
        return manifest, etag

    # --- writing a chunk --------------------------------------------------------------------------------------------
    def allocate_chunk_tag(self) -> str:
        """edi_load's LakeStore.allocate_chunk_tag: reserve adhoc_<second>sNN with a conditional put."""
        timestamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%S")
        for shard in range(100):
            tag = f"adhoc_{timestamp}s{shard:02d}"
            try:
                self.s3.put_object(Bucket=self.bucket, Key=f"{self.lake_root}_edi_load/run_tags/{tag}.json",
                                   Body=json.dumps({"tag": tag}).encode(), ContentType="application/json",
                                   IfNoneMatch="*")
                log.debug("chunk tag reserved", tag=tag)
                return tag
            except ClientError as error:
                if not is_conflict(error):
                    raise
        log.warning("every chunk tag for this second is reserved", timestamp=timestamp)
        raise LakeBusy("all chunk tags for this second are reserved")

    def upload(self, path: Path, key: str, rows: int, attempted_keys: list[str]) -> dict:
        attempted_keys.append(key)                    # before the upload: a failed one may still have landed
        with path.open("rb") as body:
            self.s3.upload_fileobj(body, self.bucket, key)
        part = {"key": key, "rows": rows, "bytes": path.stat().st_size}
        path.unlink()
        return part

    def put_table(self, table: str, data: pa.Table, key: str, work: Path, attempted_keys: list[str]) -> dict:
        path = work / f"{uuid.uuid4().hex}.parquet"
        pq.write_table(data, str(path), compression="zstd")
        return self.upload(path, key, data.num_rows, attempted_keys)

    def export_slot(self, unit_directories: list[Path], files: list[dict], markers: list[dict], work: Path,
                    identity: LakeIdentity, started_at: datetime, triggered_by: str) -> dict:
        """One export without the exporter's retries (the archive's last markers at stop): upload_chunk, then
        commit_chunk, put again with the same parts up to MANIFEST_PUT_ATTEMPTS times if another commit wins. A chunk
        that is not committed is abandoned."""
        chunk = self.upload_chunk(unit_directories, files, markers, work, identity, started_at, triggered_by)
        try:
            for attempt in range(1, MANIFEST_PUT_ATTEMPTS + 1):
                try:
                    return self.commit_chunk(chunk, identity)
                except ManifestConflict:
                    if attempt == MANIFEST_PUT_ATTEMPTS:
                        raise
                    time.sleep(random.uniform(0, SINGLE_EXPORT_CONFLICT_RETRY_MAX_SECONDS))
        except BaseException:
            self.abandon(chunk)
            raise

    def upload_chunk(self, unit_directories: list[Path], files: list[dict], markers: list[dict], work: Path,
                     identity: LakeIdentity, started_at: datetime, triggered_by: str) -> UploadedChunk:
        """Catch up with the lake, skip hashes already committed, then write and upload the chunk's Parquet under a
        newly reserved tag. commit_chunk puts it in the manifest.

        files carry file_id, sha256, provenance and either their edi.source_file row (source_row) or the reason they
        were rejected (rejected). A file whose hash is already committed (by a redelivery or another writer) is not
        written again: it becomes a KNOWN_HASH marker. Each new file gets a LOADED marker. markers are KNOWN_HASH /
        ARCHIVED rows from uri_marker whose hash is committed by now or by this chunk. result["committed_files"] and
        result["marker_rows"] are for LakeIdentity.record_commit. If an upload fails, the parts uploaded so far are
        recorded as orphaned at the next commit."""
        self.catch_up(identity)
        watched = ({file["sha256"] for file in files} | {marker["sha256"] for marker in markers},
                   {(file["provenance"]["s3_key"], file["provenance"]["s3_etag"]) for file in files}
                   | {(marker["s3_key"], marker["s3_etag"]) for marker in markers})
        view = self.lake_view(identity, *watched)
        with identity.lock:
            originals = dict(identity.file_id_of_sha)
            statuses = dict(identity.status_of_sha)
        new, month_of_file, committed, markers = [], {}, [], list(markers)
        for file in files:
            provenance = file["provenance"]
            if file["sha256"] in originals:               # its bytes were committed meanwhile: a marker only
                original = originals[file["sha256"]]
                committed.append((file["sha256"], original, statuses[file["sha256"]]))
                markers.append(self.marker_of(provenance, file, original, "KNOWN_HASH"))
                continue
            originals[file["sha256"]] = file["file_id"]
            if "rejected" in file:
                source = dict(provenance, file_id=file["file_id"], tenant_code=self.settings.customer_code,
                              file_kind="UNKNOWN", parse_status="REJECTED", parse_messages=[file["rejected"][:500]],
                              ingested_at=started_at)
            else:
                source = dict(file["source_row"], ingested_at=started_at)
            statuses[file["sha256"]] = source["parse_status"]
            month_of_file[file["file_id"]] = f"{source['received_at']:%Y-%m}"
            new.append(source)
            committed.append((file["sha256"], file["file_id"], source["parse_status"]))
            markers.append(self.marker_of(provenance, file, file["file_id"], "LOADED"))
        markers = self.commit_fields(markers, originals, identity)
        rejected = sum(source["parse_status"] == "REJECTED" for source in new)
        result = {"chunk_id": None, "files": len(new), "loaded": len(new) - rejected, "rejected": rejected,
                  "known_hash": sum(m["marker_kind"] == "KNOWN_HASH" for m in markers), "markers": len(markers),
                  "overwritten_uris": len({m["s3_key"] for m in markers if m["uri_overwritten"]}),
                  "parts": 0, "part_bytes": 0, "rows": 0, "committed_files": committed, "marker_rows": markers}
        if not new and not markers:
            return UploadedChunk(None, [], {}, result, watched, view)
        tag = self.allocate_chunk_tag()
        chunk_id = result["chunk_id"] = f"{tag}_c0000"
        for row in new + markers:
            row["ingest_run_id"] = chunk_id
        file_ids_by_month = {month: pa.array(sorted(file_id for file_id, m in month_of_file.items() if m == month))
                             for month in sorted(set(month_of_file.values()))}   # a rejected file has no rows
        parts: list[dict] = []
        attempted_keys: list[str] = []
        work.mkdir(parents=True)
        try:
            for table in TABLES:                          # the parsed tables, from the slot's staged units
                if table == "edi.source_file":
                    continue
                paths = [directory / f"{table}.arrow" for directory in unit_directories
                         if (directory / f"{table}.arrow").exists()]
                writers: dict[str, PartitionWriter] = {}
                for path in paths:
                    for batch in arrow_file_batches(path):
                        for month, file_ids in file_ids_by_month.items():
                            rows = batch.filter(pc.is_in(batch.column("file_id"), value_set=file_ids))
                            if rows.num_rows:
                                if month not in writers:
                                    writers[month] = PartitionWriter(work / f"{table}.{month}.parquet",
                                                                     schemas()[table])
                                writers[month].write(rows)
                for month, writer in sorted(writers.items()):
                    writer.close()
                    parts.append(self.upload(writer.path, f"{self.prefix}{table}/received_month={month}/"
                                             f"part-{tag}-c0000-0.parquet", writer.rows, attempted_keys))
            for month in sorted(set(month_of_file.values())):
                rows = [source for source in new if month_of_file[source["file_id"]] == month]
                parts.append(self.put_table("edi.source_file", conform("edi.source_file", rows),
                                            f"{self.prefix}edi.source_file/received_month={month}/"
                                            f"part-{tag}-c0000-0.parquet", work, attempted_keys))
            if markers:
                parts.append(self.put_table(URI_TABLE, conform(URI_TABLE, markers),
                                            f"{self.prefix}{URI_TABLE}/part-{tag}-c0000.parquet", work,
                                            attempted_keys))
            run = dict(ingest_run_id=chunk_id, started_at=started_at, finished_at=utc_now(),
                       status="PARTIAL" if rejected else "SUCCEEDED", parser_name=PARSER_NAME,
                       parser_version=PARSER_VERSION, schema_version=SCHEMA_VERSION, files_seen=len(new),
                       files_loaded=len(new) - rejected, files_rejected=rejected, triggered_by=triggered_by,
                       notes=f"{len(markers)} edi.source_uri markers" if markers else None)
            parts.append(self.put_table("edi.ingest_run", conform("edi.ingest_run", [run]),
                                        f"{self.prefix}edi.ingest_run/part-{tag}-c0000.parquet", work,
                                        attempted_keys))
        except BaseException:                             # no put yet: its parts are surely uncommitted
            log.warning("chunk upload failed; its parts are recorded as orphaned at the next commit",
                        chunk_id=chunk_id, parts=len(attempted_keys))
            self.abandoned_keys += attempted_keys
            raise
        finally:
            shutil.rmtree(work, ignore_errors=True)
        result |= {"parts": len(parts), "part_bytes": sum(part["bytes"] for part in parts),
                   "rows": sum(part["rows"] for part in parts),
                   "rejections": dict(Counter(": ".join(source["parse_messages"][0].split(": ", 2)[:2])[:120]
                                              for source in new if source["parse_status"] == "REJECTED"))}
        totals = {"silver_files": len(parts), "silver_bytes": result["part_bytes"], "files_seen": len(new),
                  "files_loaded": len(new) - rejected, "files_rejected": rejected,
                  "raw_bytes": sum(source["size_bytes"] for source in new)}
        log.debug("chunk parts uploaded", chunk_id=chunk_id, parts=len(parts), part_bytes=result["part_bytes"],
                  rows=result["rows"])
        return UploadedChunk(chunk_id, attempted_keys, totals, result, watched, view)

    def commit_chunk(self, chunk: UploadedChunk, identity: LakeIdentity) -> dict:
        """One conditional put of the manifest with the uploaded chunk appended, which also commits its edi.source_uri
        markers and lists the abandoned parts in orphaned_silver_keys; the chunk's result once it is committed. A chunk
        with nothing to write (chunk_id None) still puts the manifest if some abandoned parts are not listed yet. Safe
        to call again with the same chunk after any failure:

        - ManifestConflict: another commit (a chunk or a selection ledger change) won the put. The parts are still
          right, so the caller tries again with the same chunk, which is put on the newer manifest.
        - StaleChunk: another writer committed some of this chunk's hashes or keys meanwhile, so the parts would
          duplicate them or carry stale marker fields. The caller abandons the chunk and uploads a new one.
        - any other error: the put's outcome may be unknown (a lost response). The next call finds the chunk in the
          manifest if the put had succeeded."""
        if chunk.chunk_id is None and not self.abandoned_keys:
            return chunk.result
        manifest, etag = self.catch_up(identity)
        snapshot = manifest | {"run_id": self.run_id}
        if chunk.chunk_id is not None:
            if chunk.chunk_id in manifest["complete_chunks"]:
                log.info("the last manifest put had succeeded; its response was lost", chunk_id=chunk.chunk_id)
                return chunk.result
            if self.lake_view(identity, *chunk.watched) != chunk.lake_view:
                raise StaleChunk("another writer committed some of this chunk's files or keys meanwhile")
            snapshot["complete_chunks"] = manifest["complete_chunks"] + [chunk.chunk_id]
            snapshot |= {name: manifest.get(name, 0) + added for name, added in chunk.totals.items()}
        committed_keys = {key for chunks in self.committed_parts(snapshot).values()   # every listed part is in the
                          for keys in chunks.values() for key in keys}                # snapshot, at its size
        orphaned = manifest.get("orphaned_silver_keys", [])
        # a part committed after all (a put that landed, its response lost, even one retried into a 412) is no orphan
        not_orphaned = set(orphaned) | committed_keys
        pending = [key for key in dict.fromkeys(self.abandoned_keys) if key not in not_orphaned]
        if chunk.chunk_id is None and not pending:
            self.abandoned_keys = []
            return chunk.result
        snapshot["orphaned_silver_keys"] = orphaned + pending
        try:
            self.s3.put_object(Bucket=self.bucket, Key=self.manifest_key,
                               Body=json.dumps(snapshot, default=str).encode(), ContentType="application/json",
                               **({"IfMatch": etag} if etag else {"IfNoneMatch": "*"}))
        except ClientError as error:
            if is_conflict(error):
                raise ManifestConflict("silver/_manifest.json changed before the put") from error
            raise
        self.abandoned_keys = []
        if chunk.chunk_id is None:
            log.info("abandoned chunk parts recorded as orphaned", parts=len(pending))
        return chunk.result

    def abandon(self, chunk: UploadedChunk):
        """Give up a chunk that will not be committed: its parts are recorded in orphaned_silver_keys at this task's
        next commit (the task cannot delete from silver; readers never read them, as they are in no complete chunk).
        That commit leaves out any part a put whose response was lost committed after all: once it reads the manifest,
        such a put has either landed or can no longer land (the commit's own put would fail its condition)."""
        if not chunk.keys:
            return
        self.abandoned_keys += chunk.keys
        log.info("uncommitted chunk parts to be recorded as orphaned at the next commit", chunk_id=chunk.chunk_id,
                 parts=len(chunk.keys))

    @staticmethod
    def lake_view(identity: LakeIdentity, shas: set[str], locations: set[tuple[str, str | None]]) -> tuple:
        """What the identity knows of these hashes and (key, ETag) locations: everything upload_chunk's dedup and
        commit_fields read. While it is unchanged, an uploaded chunk is still what a new upload would write."""
        with identity.lock:
            return (tuple((sha, identity.status_of_sha.get(sha), identity.file_id_of_sha.get(sha))
                          for sha in sorted(shas)),
                    tuple((key, etag, (key, etag) in identity.uri_seen,
                           tuple(sorted(identity.shas_by_key.get(key, ())))) for key, etag in sorted(locations, key=str)))

    def marker_of(self, provenance: dict, file: dict, file_id: str, kind: str) -> dict:
        return uri_marker(provenance["s3_bucket"], provenance["s3_key"], provenance["s3_version_id"],
                          provenance["s3_etag"], provenance["size_bytes"], provenance["s3_last_modified"],
                          file.get("is_latest"), file["sha256"], file_id, kind)

    @staticmethod
    def commit_fields(markers: list[dict], committed_shas: dict[str, str], identity: LakeIdentity) -> list[dict]:
        """Drop markers already recorded or repeated, refuse one for an uncommitted hash, and set the commit fields
        (ingest_run_id is the chunk's, set once its tag is reserved).
        A key seen with more than one hash (in the lake or in this chunk) was overwritten in S3."""
        unique, seen = [], set()
        with identity.lock:
            for marker in markers:
                location = (marker["s3_key"], marker["s3_version_id"], marker["s3_etag"])
                if location in seen or (marker["marker_kind"] != "LOADED"
                                        and (marker["s3_key"], marker["s3_etag"]) in identity.uri_seen):
                    continue
                if marker["sha256"] not in committed_shas:
                    raise ValueError("a marker names a hash that is not committed")
                seen.add(location)
                unique.append(marker)
            batch_shas = defaultdict(set)
            for marker in unique:
                batch_shas[marker["s3_key"]].add(marker["sha256"])
            now = utc_now()
            rows = []
            for marker in unique:
                key = marker["s3_key"]
                others = sorted((identity.shas_by_key.get(key, set()) | batch_shas[key]) - {marker["sha256"]})
                rows.append(dict(marker, uri_overwritten=bool(others), other_sha256_at_uri=others,
                                 recorded_at=now))
        return rows


def export_until_committed(store: ParquetStore, stop: threading.Event, unit_directories: list[Path],
                           files: list[dict], markers: list[dict], identity: LakeIdentity, work: Path,
                           started_at: datetime, triggered_by: str) -> dict | None:
    """upload_chunk once, then commit_chunk until it commits (the result) or stop is set (None). A put lost to
    another commit is retried with the same parts after a random wait, so concurrent tasks don't collide again in
    step; another transient failure (S3) is retried with jittered backoff, while the files' messages stay hidden. Only
    if another writer committed some of the chunk's files meanwhile is it abandoned and uploaded again. A permanent
    failure (is_permanent: the lake refused, access or the KMS key denied) raises: the exporter dies, the task exits
    and the messages return to the queue, whose redrive policy dead-letters them if the task keeps failing. A chunk
    not committed by then is abandoned (its parts recorded as orphaned at the next commit). After a commit the identity holds the committed hashes
    and markers."""
    failed_attempts, chunk = 0, None
    try:
        while not stop.is_set():
            try:
                if chunk is None:
                    chunk = store.upload_chunk(unit_directories, files, markers, work / uuid.uuid4().hex, identity,
                                               started_at, triggered_by)
                result = store.commit_chunk(chunk, identity)
            except StaleChunk:
                log.info("another writer committed some of this chunk's files meanwhile; uploading it again",
                         chunk_id=chunk.chunk_id)
                store.abandon(chunk)
                chunk = None
                continue
            except Exception as error:                    # noqa: BLE001 - retried unless permanent
                if is_permanent(error):
                    log.critical("export failed permanently; stopping the task", files=len(files),
                                 markers=len(markers), failed_attempts=failed_attempts + 1, exc_info=error)
                    raise
                failed_attempts += 1
                if isinstance(error, ManifestConflict):
                    retry_in = random.uniform(0, MANIFEST_CONFLICT_RETRY_MAX_SECONDS)
                    log.info("manifest put lost to another commit; putting the same parts again",
                             chunk_id=chunk.chunk_id, attempt=failed_attempts, retry_in_seconds=round(retry_in, 1))
                else:
                    retry_in = (min(EXPORT_RETRY_MAX_SECONDS, EXPORT_RETRY_SECONDS * 2 ** (failed_attempts - 1))
                                * random.uniform(0.5, 1))
                    log.error("export failed; retrying", files=len(files), markers=len(markers),
                              attempt=failed_attempts, retry_in_seconds=round(retry_in, 1), exc_info=error)
                stop.wait(retry_in)
                continue
            chunk = None
            identity.record_commit(result["chunk_id"], result["committed_files"], result["marker_rows"])
            return result | {"failed_attempts": failed_attempts}
        log.warning("export abandoned at stop; its messages return to the queue", files=len(files),
                    markers=len(markers), failed_attempts=failed_attempts)
        return None
    finally:
        if chunk is not None:                             # uncommitted: its parts go to orphaned_silver_keys
            store.abandon(chunk)
