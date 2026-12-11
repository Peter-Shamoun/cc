"""SQS -> downloads to ephemeral disk -> parser processes -> staged slots -> lossless Parquet on S3.

Run from the repository root: python -m ingestion.task.ingestion_task --config ...

The pipeline (LCA_CC_IO.txt), with every stage bounded. A raw file is identified by its sha256 (lake_identity.py):
  SQS manager      receives notifications while the URI queue has room and keeps in-flight messages hidden
                   (visibility heartbeats). Each object is planned cheapest check first: its (key, ETag) already
                   recorded (nothing to do), its ETag a committed hash (a KNOWN_HASH marker, no download), or
                   downloaded. A message is deleted once every object it names is committed
  downloaders      stream each object to <ephemeral>/raw/, hashing as they go and waiting while the ephemeral directory
                   is over disk_cap_bytes. Bytes already in the lake (or claimed by another file of this run) become a
                   KNOWN_HASH marker; a new hash is claimed once and parsed
  parser processes memory-map the raw file and parse it chunk by chunk. Consecutive small files are gathered into
                   one staged unit (one LZ4 .arrow file per table, typed by the schema); a large file streams its rows
                   every UNIT_MAX_SEGMENTS segments. A raw file is deleted once its unit is written. A file that
                   fails to parse or stage is REJECTED: the same bytes would fail again
  stager           moves units into slot A or B; a slot is exported at slot_size_limit_bytes, once nothing has
                   arrived for slot_idle_export_seconds and nothing is waiting to be staged, or once its first file
                   was staged slot_max_age_seconds ago
  exporter         export_until_committed: one chunk of the live silver in jobs/edi_load.py's layout (skip committed
                   hashes, Parquet per table per received_month, edi.source_uri markers, one conditional put of
                   silver/_manifest.json, put again with the same parts if another task's commit wins), then the
                   slot's messages are deleted and its directory wiped; a transient export failure is retried while
                   the messages stay hidden, a
                   permanent one (access, KMS, a refused lake) ends the task. Markers waiting
                   without a slot are committed after slot_idle_export_seconds
  archive          (archive.py) a background pool fed by each commit moves the committed raw files from their source
                   prefix to the processed or rejected prefix; files left there (a crash, the drain deadline) are
                   for the separate backfill job
A file whose download fails leaves its message undeleted: SQS redelivers it and, after the queue's redrive limit,
moves it to the dead-letter queue. Logs are JSON lines (logging_setup.py): S3 keys, counts and sizes, and a caught
error's full traceback, except for a file the parser rejects, logged by its reason code, fixed detail, envelope context
and error location only (errors.rejection_reason; its message may hold EDI values). Per-file events are DEBUG;
per-message problems, slots, exports and the task's lifecycle are INFO+.
"""
from __future__ import annotations

import argparse
import contextlib
import gc
import hashlib
import json
import mmap
import multiprocessing
import os
import queue
import shutil
import signal
import tempfile
import threading
import time
import uuid
from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import unquote_plus

import boto3
import pyarrow as pa
import structlog
from botocore.config import Config

from .archive import ArchiveWorker
from .errors import error_location, rejection_message, rejection_reason
from .logging_setup import configure_logging
from .lake_identity import LakeIdentity, clean_etag, file_id_of, uri_marker
from .parquet_store import ParquetStore, export_until_committed, split_uri, utc_now
from .parser import SEGMENT_FIELDS, ParseError, TableRows, parse_file
from .parser_hl7 import hl7_file_datetime, looks_like_hl7
from .schema import conform
from .settings import AWS_REGION, SOURCE_SYSTEM, Settings, load_settings
from .sqs_consumer import SqsQueue

log = structlog.get_logger(__name__)
PARSED_FILE_OPTIONS = pa.ipc.IpcWriteOptions(compression="lz4")
PARSER_IDLE_SECONDS_BEFORE_UNIT_IS_WRITTEN = 1.0
POLL_SECONDS = 0.2
IN_MEMORY_QUEUE_MAX_FILES = 64                            # bound of the URI and raw file queues
UNIT_RAW_BYTES_LIMIT = 8 * 1024**2                        # small files gathered into one staged unit
UNIT_MAX_SEGMENTS = 50_000                                # ... and a large file's rows written every N segments
PROGRESS_SECONDS = 30
TRIGGERED_BY = "ingestion.task.sqs"                       # edi.ingest_run.triggered_by
SHUTDOWN_JOIN_SECONDS = 30.0                              # all workers' joins at stop, before the archive drain
HEAD_BYTES = 8192                                         # the start of a raw file, where its ISA (or FHS) envelope is


def interchange_datetime(head: bytes) -> datetime | None:
    """ISA09/ISA10 of the file's first interchange: received_at and so received_month, as jobs/edi_load.py dates a file
    (None: no readable envelope; the file is dated by its S3 arrival)."""
    start = head.find(b"ISA", 0, 512)
    if start < 0:
        return None
    header = head[start:start + 4096].replace(b"\r", b"").replace(b"\n", b"")
    try:
        elements = header.split(header[3:4])
        return datetime.strptime((elements[9] + elements[10]).decode("ascii"), "%y%m%d%H%M")
    except (IndexError, ValueError, UnicodeDecodeError):
        return None


def received_datetime(head: bytes, accept_hl7: bool) -> datetime | None:
    """The date a raw file carries itself, from its first bytes: received_at and so received_month. An X12 file's
    is ISA09/ISA10; with accept_hl7, an HL7 file's is FHS-7 (else BHS-7, else its first MSH-7)."""
    if accept_hl7 and looks_like_hl7(head):
        return hl7_file_datetime(head)
    return interchange_datetime(head)


def directory_size_bytes(directory: Path) -> int:
    total = 0
    for path in directory.rglob("*"):
        try:
            total += path.stat().st_size if path.is_file() else 0
        except FileNotFoundError:                     # deleted by a parser or the exporter meanwhile
            pass
    return total


def rss_bytes(pid: int) -> int:
    try:
        return int(Path(f"/proc/{pid}/statm").read_text().split()[1]) * os.sysconf("SC_PAGE_SIZE")
    except OSError:
        return 0


def message_objects(body: str, settings: Settings) -> list[dict]:
    """Accept S3 notifications, EventBridge S3 events, SNS-wrapped versions of either, or
    {s3_uri, version_id, etag, size_bytes} (the last three optional). An object's ETag lets a
    known hash be recorded without a download. Objects outside the input prefixes are dropped, so a message naming
    only those is deleted rather than redelivered."""
    payload = json.loads(body)
    if not isinstance(payload, dict):
        raise ValueError("message is not a JSON object")
    if "Message" in payload:
        payload = json.loads(payload["Message"])
        if not isinstance(payload, dict):
            raise ValueError("SNS Message is not a JSON object")
    if payload.get("Event") == "s3:TestEvent":
        return []
    if "s3_uri" in payload:
        bucket, key = split_uri(payload["s3_uri"])
        objects = [{"bucket": bucket, "key": key, "version_id": payload.get("version_id"),
                    "etag": clean_etag(payload.get("etag")), "size_bytes": payload.get("size_bytes")}]
    elif payload.get("source") == "aws.s3" and "detail" in payload:
        if payload.get("detail-type") != "Object Created":
            raise ValueError("unexpected S3 event")
        detail = payload["detail"]
        source = detail["object"]
        # EventBridge keys are not URL-encoded, so unquoting would corrupt keys containing '+' or '%'.
        objects = [{"bucket": detail["bucket"]["name"],
                    "key": source["key"],
                    "version_id": source.get("version-id"),
                    "etag": clean_etag(source.get("etag")),
                    "size_bytes": source.get("size")}]
    else:
        records = payload.get("Records")
        if not records:
            raise ValueError("message has no S3 objects")
        objects = []
        for record in records:
            if not record.get("eventName", "").startswith("ObjectCreated:"):
                raise ValueError("unexpected S3 event")
            source = record["s3"]
            objects.append({"bucket": source["bucket"]["name"],
                            "key": unquote_plus(source["object"]["key"]),
                            "version_id": source["object"].get("versionId"),
                            "etag": clean_etag(source["object"].get("eTag")),
                            "size_bytes": source["object"].get("size")})
    inputs = [item for item in objects
              if any(f"s3://{item['bucket']}/{item['key']}".startswith(prefix) for prefix in settings.source_prefixes)]
    if len(inputs) < len(objects):                        # e.g. the archive's processed/ copies: not this task's
        log.warning("ignored message objects outside the input prefixes", ignored=len(objects) - len(inputs),
                    ignored_keys=[item["key"] for item in objects if item not in inputs][:5])
    return inputs


# --- a parser process -------------------------------------------------------------------------------------------
class RawFileOnDisk:
    """The raw file as the bytes-like object the parser reads, backed by a memory map: the operating system pages it
    in as the parser walks it, so a parser's memory does not grow with the file's size."""

    def __init__(self, mapped: mmap.mmap):
        self._mapped = mapped

    def __len__(self):
        return len(self._mapped)

    def __getitem__(self, key):
        return self._mapped[key]

    def startswith(self, prefix: bytes) -> bool:
        return self._mapped[:len(prefix)] == prefix


class UnitRows(TableRows):
    """Rows of every file a parser gathers, written as one staged unit: one LZ4 .arrow file per table, conformed to
    the schema (NOT NULL checked). A large file, alone in its unit, also writes every UNIT_MAX_SEGMENTS segments;
    each table's latest row stays in memory, since the parser may still change it."""

    def __init__(self, parsed_root: Path):
        super().__init__()
        self.parsed_root = parsed_root
        self.stream_rows_within_file = False
        self.unit_directory: Path | None = None
        self.writers: dict[str, tuple[pa.OSFile, pa.ipc.RecordBatchFileWriter]] = {}

    def buffered_segments(self) -> int:
        return len(self.rows["edi.segment"]) + len(self.rows["hl7.segment"])

    def after_chunk(self):
        if self.stream_rows_within_file and self.buffered_segments() >= UNIT_MAX_SEGMENTS:
            self.write(final=False)

    def write(self, final: bool):
        for table, rows in self.rows.items():
            if table == "edi.source_file":
                continue
            count = len(rows) if final or table == "edi.segment" else max(0, len(rows) - 1)
            if not count:
                continue
            values = [dict(zip(SEGMENT_FIELDS, row, strict=True)) for row in rows[:count]] \
                if table == "edi.segment" else rows[:count]
            data = conform(table, values)
            del rows[:count]                              # in place: the parser's adders append to these lists
            if self.unit_directory is None:
                self.unit_directory = self.parsed_root / f"unit_{uuid.uuid4().hex}"
                self.unit_directory.mkdir(parents=True)
            if table not in self.writers:
                sink = pa.OSFile(str(self.unit_directory / f"{table}.arrow"), "wb")
                self.writers[table] = (sink, pa.ipc.new_file(sink, data.schema, options=PARSED_FILE_OPTIONS))
            self.writers[table][1].write_table(data)

    def buffered_row_counts(self) -> dict[str, int]:
        return {table: len(rows) for table, rows in self.rows.items()}

    def discard_rows_buffered_after(self, row_counts: dict[str, int]):
        for table, row_count in row_counts.items():
            del self.rows[table][row_count:]

    def write_unit(self) -> Path | None:
        self.write(final=True)
        unit_directory = self.unit_directory
        self._close()
        return unit_directory

    def discard_unit(self):
        self.discard_rows_buffered_after({table: 0 for table in self.rows})
        unit_directory = self.unit_directory
        self._close()
        if unit_directory is not None:
            shutil.rmtree(unit_directory, ignore_errors=True)

    def _close(self):
        for sink, writer in self.writers.values():
            writer.close()
            sink.close()
        self.writers, self.unit_directory = {}, None


class UnitBuilder:
    """One parser process's work: parse raw files on disk and hand them on in staged units. A file that fails to
    parse leaves no row in any unit and is handed on alone, rejected. If a unit cannot be written (a NULL in a
    NOT NULL column shows only then), its files are parsed again one unit each, and only the bad file is rejected."""

    def __init__(self, settings: Settings, parsed_root: str, hand_on):
        self.settings, self.hand_on = settings, hand_on
        self.rows = UnitRows(Path(parsed_root))
        self.files: list[dict] = []
        self.raw_bytes = 0
        self.first_gathered_at = 0.0

    def add_raw_file(self, file: dict):
        is_large = file["provenance"]["size_bytes"] >= UNIT_RAW_BYTES_LIMIT
        if is_large:
            self.write_unit()
        started = time.monotonic()
        before = self.rows.buffered_row_counts()
        self.rows.stream_rows_within_file = is_large
        try:
            with open(file["raw_path"], "rb") as raw, mmap.mmap(raw.fileno(), 0, access=mmap.ACCESS_READ) as mapped:
                if mapped[:4].startswith((b"\x1f\x8b", b"PK\x03\x04")):
                    raise ParseError("COMPRESSED_INPUT", "compressed input is not supported; send uncompressed EDI objects")
                # ingest_run_id and ingested_at are set by the exporter, when the file's slot is committed
                parse_file(RawFileOnDisk(mapped), file["file_id"], self.settings.customer_code, file["provenance"],
                           "not-exported-yet", datetime.now(UTC).replace(tzinfo=None), sink=self.rows,
                           accept_277=self.settings.accept_277, accept_hl7=self.settings.accept_hl7)
        except Exception as error:                        # noqa: BLE001 - any parse failure rejects the file
            if is_large:
                self.rows.discard_unit()
            else:
                self.rows.discard_rows_buffered_after(before)
            self._hand_on_alone(file, reject(file, "parse", error), started)
            return
        file["source_row"] = self.rows.rows["edi.source_file"].pop()   # complete: the parser is done with it
        file["seconds"]["parse"] = time.monotonic() - started
        if not self.files:
            self.first_gathered_at = time.monotonic()
        self.files.append(file)
        self.raw_bytes += file["provenance"]["size_bytes"]
        if (is_large or self.raw_bytes >= UNIT_RAW_BYTES_LIMIT
                or self.rows.buffered_segments() >= UNIT_MAX_SEGMENTS
                or time.monotonic() - self.first_gathered_at >= self.settings.unit_max_age_seconds):
            self.write_unit()

    def write_unit(self):
        if not self.files:
            return
        files, self.files, self.raw_bytes = self.files, [], 0
        started = time.monotonic()
        try:
            unit_directory = self.rows.write_unit()
        except Exception as error:                        # noqa: BLE001 - some file's rows cannot be staged
            self.rows.discard_unit()
            if len(files) == 1:
                self._hand_on_alone(files[0], reject(files[0], "stage", error), started)
            else:                                         # which file's? Each again, in a unit of its own
                log.warning("unit could not be staged; staging its files one unit each to find the bad one",
                            files=len(files), error=error_location(error))
                for file in files:
                    file.pop("source_row", None)
                    self.add_raw_file(file)
                    self.write_unit()
            return
        for file in files:
            Path(file["raw_path"]).unlink()               # staged: the raw file leaves the disk
        log.debug("unit written", files=len(files), seconds=round(time.monotonic() - started, 2))
        self.hand_on({"directory": str(unit_directory) if unit_directory else None, "files": files,
                      "write_seconds": time.monotonic() - started, "parser_rss": rss_bytes(os.getpid())})

    def _hand_on_alone(self, file: dict, rejected: str, started: float):
        Path(file["raw_path"]).unlink(missing_ok=True)
        file["rejected"] = rejected
        file["seconds"]["parse"] = time.monotonic() - started
        self.hand_on({"directory": None, "files": [file], "write_seconds": 0.0, "parser_rss": rss_bytes(os.getpid())})


def reject(file: dict, stage: str, error: BaseException) -> str:
    """Log a rejected file and return its parse_messages entry: the reason code, fixed detail, envelope context and
    location (errors.rejection_reason), never the error's own message, which may quote EDI values."""
    reason = rejection_reason(error)
    log.warning("file rejected", stage=stage, s3_key=file["key"], file_id=file["file_id"], sha256=file["sha256"],
                size_bytes=file["provenance"]["size_bytes"], reason=reason["reason"], detail=reason["detail"],
                **reason["context"], error=reason["location"])
    return rejection_message(stage, reason)


def parser_process(settings: Settings, parsed_root: str, raw_file_queue, parsed_unit_queue):
    """Runs in its own process until it reads None, then writes what it gathered and exits."""
    signal.signal(signal.SIGTERM, signal.SIG_DFL)
    signal.signal(signal.SIGINT, signal.SIG_IGN)          # the task process decides when the parsers stop
    configure_logging()                                   # a spawned process starts without the task's logging
    log.info("parser process started")
    try:
        parse_until_stopped(settings, parsed_root, raw_file_queue, parsed_unit_queue)
    except BaseException:
        log.critical("parser process failed", exc_info=True)
        raise
    log.info("parser process stopped")


def parse_until_stopped(settings: Settings, parsed_root: str, raw_file_queue, parsed_unit_queue):
    gc.disable()                                          # parsing allocates millions of short-lived, acyclic rows
    builder = UnitBuilder(settings, parsed_root, parsed_unit_queue.put)
    raw_bytes_since_collection = 0
    while True:
        try:                                              # gathered files do not wait long for a file to join them
            file = raw_file_queue.get(timeout=PARSER_IDLE_SECONDS_BEFORE_UNIT_IS_WRITTEN if builder.files else None)
        except queue.Empty:
            builder.write_unit()
            continue
        if file is None:
            builder.write_unit()
            return
        builder.add_raw_file(file)
        raw_bytes_since_collection += file["provenance"]["size_bytes"]
        if raw_bytes_since_collection >= 64 * 1024**2:    # a collection takes ~30 ms: not after every small file
            gc.collect()
            raw_bytes_since_collection = 0


# --- the task process -------------------------------------------------------------------------------------------
class Pipeline:
    """Counters and the hand-offs between threads."""

    def __init__(self, settings: Settings, ephemeral: Path, identity: LakeIdentity):
        self.settings, self.ephemeral, self.identity = settings, ephemeral, identity
        self.archiver: ArchiveWorker | None = None
        self.stop = threading.Event()
        self.lock = threading.Lock()
        self.uri_queue: queue.Queue = queue.Queue(IN_MEMORY_QUEUE_MAX_FILES)
        self.resolved: queue.Queue = queue.Queue()        # files committed or failed, for the SQS manager
        self.slots_to_export: queue.Queue = queue.Queue()
        self.counts = {name: 0 for name in ("received", "already_recorded", "known_hash", "downloaded", "staged",
                                            "failed", "committed", "rejected", "markers",
                                            "messages_deleted")}
        self.awaiting_staging = 0                         # files to download not yet staged, marked or failed
        self.pending_markers: list[dict] = []             # {"marker", "file" (its SQS object, or None)} to commit
        self.markers_waiting_since: float | None = None
        self.disk_bytes = 0
        self.peaks = {"disk": 0, "rss": 0}
        self.last_activity = time.monotonic()

    def add(self, name: str, n: int = 1):
        with self.lock:
            self.counts[name] += n
            self.last_activity = time.monotonic()

    def add_marker(self, marker: dict, file: dict | None = None):
        """An edi.source_uri row for the exporter's next commit; file's message is deleted once it is committed."""
        with self.lock:
            self.pending_markers.append({"marker": marker, "file": file})
            self.markers_waiting_since = self.markers_waiting_since or time.monotonic()
            self.last_activity = time.monotonic()

    def take_ready_markers(self, slot_shas: set[str]) -> list[dict]:
        """Pending markers whose hash is committed, or is committed by the slot being exported; the others (their
        hash is claimed by a file not yet committed) wait."""
        ready, waiting = [], []
        with self.lock, self.identity.lock:
            for item in self.pending_markers:
                sha256 = item["marker"]["sha256"]
                (ready if sha256 in self.identity.status_of_sha or sha256 in slot_shas else waiting).append(item)
            self.pending_markers = waiting
            self.markers_waiting_since = time.monotonic() if waiting else None
        return ready


class VisibilityKeeper(threading.Thread):
    """Heartbeats are independent of download, parse and export backpressure."""

    def __init__(self, sqs_queue: SqsQueue, settings: Settings, stop: threading.Event):
        super().__init__(name="sqs-visibility", daemon=True)
        self.sqs_queue, self.settings, self.stop = sqs_queue, settings, stop
        self.receipts: set[str] = set()
        self.lock = threading.Lock()

    def track(self, receipt: str, active: bool = True):
        with self.lock:
            (self.receipts.add if active else self.receipts.discard)(receipt)

    def run(self):
        while not self.stop.wait(self.settings.visibility_timeout_seconds / 3):
            with self.lock:
                receipts = list(self.receipts)
            self.sqs_queue.extend_visibility(receipts)


def sqs_manager_thread(pipeline: Pipeline, sqs_queue: SqsQueue, keeper: VisibilityKeeper):
    """Receives while the URI queue has room; deletes a message when all its objects are committed, and stops
    hiding it as soon as one fails, so SQS redelivers it (then its redrive policy dead-letters it)."""
    settings = pipeline.settings
    messages: dict[str, dict] = {}                        # receipt -> remaining objects, failed
    while not pipeline.stop.is_set():
        while True:
            try:
                file = pipeline.resolved.get_nowait()
            except queue.Empty:
                break
            message = messages[file["receipt"]]
            message["remaining"] -= 1
            if "failure" in file and not message["failed"]:
                message["failed"] = True
                keeper.track(file["receipt"], False)
                log.warning("message left for redelivery: one of its files failed", message_id=message["message_id"],
                            s3_key=file["key"], failure=file["failure"])
            if not message["remaining"]:
                if not message["failed"]:
                    if sqs_queue.delete(file["receipt"]):
                        pipeline.add("messages_deleted")
                        log.debug("message deleted: all its files are committed", message_id=message["message_id"])
                    keeper.track(file["receipt"], False)
                del messages[file["receipt"]]
        room = IN_MEMORY_QUEUE_MAX_FILES - pipeline.uri_queue.qsize()  # full: downloads are the bottleneck
        if room < 10:
            pipeline.stop.wait(POLL_SECONDS)
            continue
        for message in sqs_queue.receive(max_messages=10, wait_seconds=2):
            receipt, message_id = message["ReceiptHandle"], message.get("MessageId")
            try:
                objects = message_objects(message["Body"], settings)
            except (ValueError, KeyError, TypeError) as error:
                log.error("invalid queue message; left for redelivery/dead-letter queue", message_id=message_id,
                          exc_info=error)
                continue
            if not objects:
                log.info("message names no input objects; deleting it", message_id=message_id)
                sqs_queue.delete(receipt)
                continue
            log.debug("message received", message_id=message_id, s3_keys=[item["key"] for item in objects])
            keeper.track(receipt)
            messages[receipt] = {"remaining": len(objects), "failed": False, "message_id": message_id}
            pipeline.add("received", len(objects))
            for item in objects:
                plan_object(pipeline, {"receipt": receipt, **item})


def plan_object(pipeline: Pipeline, file: dict):
    """Cheapest check first: recorded at this key (resolved now), a known ETag (a marker, no download), or download."""
    plan, sha256, file_id = pipeline.identity.plan_object(file["key"], file["etag"])
    log.debug("object planned", s3_key=file["key"], plan=plan)
    if plan == "recorded":                                # e.g. a redelivery after its commit
        pipeline.add("already_recorded")
        pipeline.resolved.put(file)
        if pipeline.archiver:                             # committed; it may still be in its source prefix
            pipeline.archiver.submit(file["key"], file["etag"], file["size_bytes"], sha256)
    elif plan == "known":
        pipeline.add("known_hash")
        pipeline.add_marker(uri_marker(file["bucket"], file["key"], file["version_id"], file["etag"],
                                       file["size_bytes"], None, None, sha256, file_id, "KNOWN_HASH"), file)
    else:
        with pipeline.lock:
            pipeline.awaiting_staging += 1
        pipeline.uri_queue.put(file)


def fail(pipeline: Pipeline, file: dict, failure: str, error: BaseException):
    log.error("file failed; its message will be redelivered", s3_key=file["key"], failure=failure, exc_info=error)
    file["failure"] = failure
    with pipeline.lock:
        pipeline.awaiting_staging -= 1
    pipeline.add("failed")
    pipeline.resolved.put(file)


def downloader_thread(pipeline: Pipeline, raw_file_queue):
    """Streams an object to disk while hashing it. The hash decides: bytes already in the lake, or claimed by another
    file of this run, become a KNOWN_HASH marker and leave the disk; a new hash is claimed and parsed."""
    settings = pipeline.settings
    s3 = boto3.session.Session().client("s3", region_name=AWS_REGION, config=Config(
        connect_timeout=10, read_timeout=60, retries={"max_attempts": 3}))
    while not pipeline.stop.is_set():
        try:
            item = pipeline.uri_queue.get(timeout=POLL_SECONDS)
        except queue.Empty:
            continue
        if pipeline.disk_bytes > settings.disk_cap_bytes:
            log.info("ephemeral disk over its cap; download waits", disk_bytes=pipeline.disk_bytes,
                     disk_cap_bytes=settings.disk_cap_bytes)
        while pipeline.disk_bytes > settings.disk_cap_bytes and not pipeline.stop.is_set():
            time.sleep(POLL_SECONDS)                      # the parsers and the exporter free disk
        started = time.monotonic()
        raw_path = pipeline.ephemeral / "raw" / uuid.uuid4().hex
        try:
            response = s3.get_object(Bucket=item["bucket"], Key=item["key"],
                                     **({"VersionId": item["version_id"]} if item["version_id"] else {}))
            sha, size, head, is_ascii = hashlib.sha256(), 0, b"", True
            # closing(), not `with response["Body"]`: StreamingBody.__enter__ returns the raw urllib3 stream,
            # which has no iter_chunks and skips botocore's content-length check
            with open(raw_path, "wb") as raw, contextlib.closing(response["Body"]) as body:
                for chunk in body.iter_chunks(1 << 20):
                    size += len(chunk)
                    raw.write(chunk)
                    sha.update(chunk)
                    is_ascii = is_ascii and chunk.isascii()
                    if len(head) < HEAD_BYTES:
                        head += chunk[:HEAD_BYTES - len(head)]
            if size != response["ContentLength"]:
                raise ValueError("incomplete S3 body")
        except Exception as error:                        # noqa: BLE001 - any download failure is a failed file
            raw_path.unlink(missing_ok=True)
            fail(pipeline, item, f"download: {error_location(error)}", error)
            continue
        modified = response["LastModified"].astimezone(UTC).replace(tzinfo=None)
        version_id, etag, sha256 = response.get("VersionId"), clean_etag(response["ETag"]), sha.hexdigest()
        provenance = dict(s3_uri=f"s3://{item['bucket']}/{item['key']}", s3_bucket=item["bucket"],
            s3_key=item["key"], s3_version_id=version_id, s3_etag=etag,
            s3_last_modified=modified, s3_storage_class=response.get("StorageClass", "STANDARD"),
            s3_region=AWS_REGION, kms_key_arn=response.get("SSEKMSKeyId"),
            original_filename=item["key"].rsplit("/", 1)[-1], source_system=SOURCE_SYSTEM,
            size_bytes=size, sha256=sha256, compression="none",
            character_encoding="ascii" if is_ascii else "latin-1",
            received_at=received_datetime(head, pipeline.settings.accept_hl7) or modified)
        file_id = file_id_of(item["key"], version_id)
        pipeline.add("downloaded")
        known_file_id = pipeline.identity.claim(sha256, etag, file_id)
        log.debug("downloaded", s3_key=item["key"], size_bytes=size, sha256=sha256,
                  seconds=round(time.monotonic() - started, 2), known_hash=known_file_id is not None)
        if known_file_id is not None:
            raw_path.unlink()
            with pipeline.lock:
                pipeline.awaiting_staging -= 1
            pipeline.add("known_hash")
            pipeline.add_marker(uri_marker(item["bucket"], item["key"], version_id, etag, size, modified, None,
                                           sha256, known_file_id, "KNOWN_HASH"), item)
            continue
        raw_file_queue.put({**item, "raw_path": str(raw_path), "provenance": provenance, "sha256": sha256,
                            "file_id": file_id, "seconds": {"download": time.monotonic() - started}})


class Slot:
    """A directory on ephemeral storage holding the staged units of one export, and their files."""

    def __init__(self, name: str, directory: Path):
        self.name, self.directory = name, directory / f"slot_{name}"
        self.is_free = threading.Event()
        self._open()

    def _open(self):
        self.directory.mkdir(parents=True)
        self.units: list[Path] = []
        self.files: list[dict] = []
        self.staged_bytes = 0
        self.first_staged_at: datetime | None = None
        self.first_staged_monotonic: float | None = None
        self.is_free.set()

    def stage(self, unit: dict):
        if unit["directory"] is not None:
            staged = self.directory / Path(unit["directory"]).name
            Path(unit["directory"]).rename(staged)
            self.units.append(staged)
            self.staged_bytes += directory_size_bytes(staged)
        self.files += unit["files"]
        self.first_staged_at = self.first_staged_at or datetime.now(UTC).replace(tzinfo=None)
        if self.first_staged_monotonic is None:
            self.first_staged_monotonic = time.monotonic()

    def wipe(self):
        shutil.rmtree(self.directory)
        self._open()


def slot_due(slot: "Slot", last_unit_at: float, awaiting_staging: int, settings: Settings, now: float) -> bool:
    """Whether a slot with files is exported before it is full: nothing has arrived for slot_idle_export_seconds
    and nothing waits to be staged, or its first file was staged slot_max_age_seconds ago (a steady trickle never
    goes idle, and SQS can't hold its messages past 12 h)."""
    if not slot.files:
        return False
    if awaiting_staging == 0 and now - last_unit_at >= settings.slot_idle_export_seconds:
        return True
    return slot.first_staged_monotonic is not None and now - slot.first_staged_monotonic >= settings.slot_max_age_seconds


def stager_thread(pipeline: Pipeline, slots: list[Slot], parsed_unit_queue):
    settings = pipeline.settings
    filling = slots[0]
    last_unit_at = time.monotonic()

    def export_filling_slot_and_switch(reason: str):
        nonlocal filling
        log.info("slot ready for export", slot=filling.name, reason=reason, files=len(filling.files),
                 units=len(filling.units), staged_bytes=filling.staged_bytes,
                 age_seconds=round(time.monotonic() - filling.first_staged_monotonic, 1))
        filling.is_free.clear()
        pipeline.slots_to_export.put(filling)
        filling = slots[(slots.index(filling) + 1) % len(slots)]
        if not filling.is_free.is_set():
            log.info("every slot is exporting; staging waits", next_slot=filling.name)
        while not filling.is_free.wait(POLL_SECONDS):     # every slot is exporting: ingestion waits here
            if pipeline.stop.is_set():
                return

    while not pipeline.stop.is_set():
        try:
            unit = parsed_unit_queue.get(timeout=POLL_SECONDS)
        except queue.Empty:
            if slot_due(filling, last_unit_at, pipeline.awaiting_staging, settings, time.monotonic()):
                export_filling_slot_and_switch("due")
            continue
        last_unit_at = time.monotonic()
        filling.stage(unit)                               # rejected files too: their REJECTED rows are committed
        with pipeline.lock:
            pipeline.awaiting_staging -= len(unit["files"])
        pipeline.add("staged", len(unit["files"]))
        if filling.staged_bytes >= settings.slot_size_limit_bytes:
            export_filling_slot_and_switch("full")
        elif slot_due(filling, last_unit_at, pipeline.awaiting_staging, settings, time.monotonic()):
            export_filling_slot_and_switch("due")


def exporter_thread(pipeline: Pipeline, store: ParquetStore):
    """Exports each slot together with the markers ready by then. Without a slot, it commits markers once they have
    waited slot_idle_export_seconds. After a commit it resolves the messages and feeds the archive."""
    settings = pipeline.settings
    while not pipeline.stop.is_set():
        try:
            slot: Slot | None = pipeline.slots_to_export.get(timeout=POLL_SECONDS)
        except queue.Empty:
            slot = None
            with pipeline.lock:
                waiting_since = pipeline.markers_waiting_since
            if waiting_since is None or time.monotonic() - waiting_since < settings.slot_idle_export_seconds:
                continue
        files = slot.files if slot else []
        items = pipeline.take_ready_markers({file["sha256"] for file in files})
        if slot is None and not items:
            continue
        started = time.monotonic()
        log.info("export started", slot=slot.name if slot else None, files=len(files), markers=len(items))
        result = export_until_committed(store, pipeline.stop, slot.units if slot else [], files,
                                        [item["marker"] for item in items], pipeline.identity,
                                        pipeline.ephemeral / "export",
                                        (slot.first_staged_at if slot else None) or utc_now(), TRIGGERED_BY)
        if result is None:
            return                                        # stopping: the messages return to the queue
        del result["committed_files"], result["marker_rows"]   # export_until_committed recorded them already
        result |= {"slot": slot.name if slot else None, "staged_bytes": slot.staged_bytes if slot else 0,
                   "units": len(slot.units) if slot else 0,
                   "raw_bytes": sum(file["provenance"]["size_bytes"] for file in files),
                   "export_seconds": round(time.monotonic() - started, 2)}
        log.info("export committed", **result)
        pipeline.add("committed", result["files"])
        for name in ("rejected", "markers"):
            pipeline.add(name, result[name])
        for file in files + [item["file"] for item in items if item["file"]]:
            pipeline.resolved.put(file)                   # the SQS manager deletes the committed files' messages
        if pipeline.archiver:                             # published: their raw files can leave the source now
            for file in files:
                pipeline.archiver.submit(file["key"], file["provenance"]["s3_etag"],
                                         file["provenance"]["size_bytes"], file["sha256"])
            for marker in (item["marker"] for item in items if item["marker"]["marker_kind"] == "KNOWN_HASH"):
                pipeline.archiver.submit(marker["s3_key"], marker["s3_etag"], marker["size_bytes"], marker["sha256"])
        if slot:
            slot.wipe()


def monitor_thread(pipeline: Pipeline):
    """Measures the ephemeral directory and the task's memory once a second; the downloaders check the disk cap
    against the last measurement (walking the directory before every download made each file wait)."""
    last_log = time.monotonic()
    while not pipeline.stop.wait(1.0):
        pipeline.disk_bytes = directory_size_bytes(pipeline.ephemeral)
        children = [int(pid) for pid in os.listdir("/proc") if pid.isdigit() and _parent_of(int(pid)) == os.getpid()]
        rss = rss_bytes(os.getpid()) + sum(map(rss_bytes, children))
        pipeline.peaks["disk"] = max(pipeline.peaks["disk"], pipeline.disk_bytes)
        pipeline.peaks["rss"] = max(pipeline.peaks["rss"], rss)
        if time.monotonic() - last_log >= PROGRESS_SECONDS:
            last_log = time.monotonic()
            log.info("progress", **pipeline.counts, awaiting_staging=pipeline.awaiting_staging,
                     pending_markers=len(pipeline.pending_markers), ephemeral_bytes=pipeline.disk_bytes,
                     peak_ephemeral_bytes=pipeline.peaks["disk"], memory_bytes=rss,
                     peak_memory_bytes=pipeline.peaks["rss"])


def _parent_of(pid: int) -> int | None:
    try:
        return int(Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()[1])
    except (OSError, IndexError, ValueError):
        return None


def run(settings: Settings, stop: threading.Event):
    """Runs until stop is set (ECS stops the task when the service is scaled to zero), or with
    exit_when_idle_seconds (unless null) once nothing has arrived or been in flight for that long."""
    log.info("ingestion task starting", **settings.model_dump(mode="json"))
    settings.ephemeral_directory.mkdir(parents=True, exist_ok=True)
    store = ParquetStore(settings)
    identity = LakeIdentity()
    store.catch_up(identity)                              # every committed chunk's source files and markers
    sqs = boto3.client("sqs", region_name=AWS_REGION,
                       config=Config(connect_timeout=10, read_timeout=30, retries={"max_attempts": 3}))
    spawn = multiprocessing.get_context("spawn")          # no fork of a process that runs threads and DuckDB
    with tempfile.TemporaryDirectory(dir=settings.ephemeral_directory, prefix="ingestion-") as root:
        ephemeral = Path(root)
        for name in ("raw", "parsed", "slots", "export"):
            (ephemeral / name).mkdir()
        pipeline = Pipeline(settings, ephemeral, identity)
        if settings.archive_raw_files:
            pipeline.archiver = ArchiveWorker(settings, identity, pipeline.add_marker)
        raw_file_queue = spawn.Queue(IN_MEMORY_QUEUE_MAX_FILES)
        parsed_unit_queue = spawn.Queue()
        slots = [Slot(name, ephemeral / "slots") for name in ("a", "b")]
        sqs_queue = SqsQueue(sqs, settings.queue_url, settings.visibility_timeout_seconds, pipeline.stop)
        keeper = VisibilityKeeper(sqs_queue, settings, pipeline.stop)
        parsers = [spawn.Process(target=parser_process, name=f"parser-{n}", daemon=True,
                                 args=(settings, str(ephemeral / "parsed"), raw_file_queue, parsed_unit_queue))
                   for n in range(settings.parser_processes)]
        threads = [keeper,
                   threading.Thread(target=sqs_manager_thread, name="sqs", daemon=True, args=(pipeline, sqs_queue, keeper)),
                   threading.Thread(target=monitor_thread, name="monitor", daemon=True, args=(pipeline,)),
                   threading.Thread(target=stager_thread, name="stager", daemon=True,
                                    args=(pipeline, slots, parsed_unit_queue)),
                   threading.Thread(target=exporter_thread, name="exporter", daemon=True, args=(pipeline, store))]
        threads += [threading.Thread(target=downloader_thread, name=f"downloader-{n}", daemon=True,
                                     args=(pipeline, raw_file_queue)) for n in range(settings.download_threads)]
        for worker in parsers + threads:
            worker.start()
        log.info("ingestion task up", parser_processes=settings.parser_processes,
                 download_threads=settings.download_threads, slots=len(slots),
                 slot_size_limit_bytes=settings.slot_size_limit_bytes, disk_cap_bytes=settings.disk_cap_bytes,
                 known_hashes=len(identity.status_of_sha), archive=pipeline.archiver is not None)
        try:
            while not stop.wait(POLL_SECONDS):
                dead = [worker.name for worker in parsers + threads if not worker.is_alive()]
                if dead:                                  # their own tracebacks were logged as they ended
                    log.critical("task workers died; the task exits and ECS replaces it", dead_workers=dead)
                    raise RuntimeError(f"task workers died: {dead}")   # the task exits; ECS replaces it
                idle = (pipeline.awaiting_staging == 0 and pipeline.slots_to_export.empty()
                        and not pipeline.pending_markers
                        and all(slot.is_free.is_set() and not slot.files for slot in slots))
                if (settings.exit_when_idle_seconds and idle
                        and time.monotonic() - pipeline.last_activity >= settings.exit_when_idle_seconds):
                    log.info("idle; stopping", idle_seconds=settings.exit_when_idle_seconds)
                    break
        finally:
            log.info("ingestion task stopping", awaiting_staging=pipeline.awaiting_staging,
                     pending_markers=len(pipeline.pending_markers),
                     slots_with_files=[slot.name for slot in slots if slot.files])
            pipeline.stop.set()
            for _ in parsers:
                raw_file_queue.put(None)
            deadline = time.monotonic() + SHUTDOWN_JOIN_SECONDS   # one budget for all, inside ECS's stopTimeout
            for worker in threads + parsers:
                worker.join(timeout=max(0.0, deadline - time.monotonic()))
            still_alive = [worker.name for worker in threads + parsers if worker.is_alive()]
            if still_alive:
                log.warning("workers still running after the shutdown join deadline; parsers are terminated",
                            workers=still_alive, join_seconds=SHUTDOWN_JOIN_SECONDS)
            for worker in parsers:
                if worker.is_alive():
                    worker.terminate()
            if pipeline.archiver:
                log.info("archive drained", **pipeline.archiver.drain())
                commit_archive_markers(pipeline, store)
            log.info("ingestion task stopped", **pipeline.counts, peak_ephemeral_bytes=pipeline.peaks["disk"],
                     peak_memory_bytes=pipeline.peaks["rss"])


def commit_archive_markers(pipeline: Pipeline, store: ParquetStore):
    """At stop, one attempt to commit the archive's last markers. If it fails, the destinations exist anyway and the
    backfill job records them (its copy gets 412, HEAD confirms the destination)."""
    items = [item for item in pipeline.take_ready_markers(set()) if item["file"] is None]
    if not items:
        return
    try:
        result = store.export_slot([], [], [item["marker"] for item in items],
                                   pipeline.ephemeral / "export" / uuid.uuid4().hex, pipeline.identity, utc_now(),
                                   f"{TRIGGERED_BY}.archive")
    except Exception as error:                            # noqa: BLE001 - the backfill job records them
        log.error("archive markers not committed at stop; the backfill job records them", markers=len(items),
                  exc_info=error)
        return
    pipeline.identity.record_commit(result["chunk_id"], result["committed_files"], result["marker_rows"])
    pipeline.add("markers", result["markers"])
    log.info("archive markers committed at stop", chunk_id=result["chunk_id"], markers=result["markers"])


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--config", required=True)
    args = cli.parse_args()
    configure_logging()                                   # first: a settings error is logged as JSON too
    settings = load_settings(args.config)
    stop = threading.Event()

    def request_stop(signal_number, _frame):
        log.info("stop signal received", signal=signal.Signals(signal_number).name)
        stop.set()

    for sig in (signal.SIGTERM, signal.SIGINT):
        signal.signal(sig, request_stop)
    run(settings, stop)


if __name__ == "__main__":
    main()
