"""Archive raw files once they are committed: <source prefix><name> -> <processed prefix><name>.<sha256> (PARSED)
or <rejected prefix><name>.<sha256> (REJECTED), the prefixes paired by position in the settings. Once moved, a later upload with the same name can't overwrite a
file we loaded, so its raw ground truth stays traceable. The original name is an exact prefix of the archived one.

The move never loses a file:
  1 copy   CopyObject(dest, CopySourceIfMatch=<committed ETag>, IfNoneMatch="*"): only the bytes we loaded, and
           never over an existing object. On 412, HEAD the destination: there with the right size means an earlier
           run copied it, so carry on; missing means the source changed, so it stays in its source prefix for the next load
  2 delete DeleteObject(source, IfMatch=<committed ETag>): a same-name upload landing between copy and delete is
           neither copied nor deleted
  3 record an ARCHIVED edi.source_uri marker for the destination, committed with the next export
A crash between any two steps is finished by a rerun of the move (a redelivery, or the backfill job).

The archive is off ingestion's critical path. ArchiveWorker is fed from commits: the exporter hands it every file
it has just published. A small thread pool moves them while ingestion goes on, and nothing in ingestion waits for
it. A file is never moved before its hash is committed. This task archives live intake only. Files left in a source
prefix (a crash, the drain deadline, a denied delete) are for the separate backfill job.
"""
from __future__ import annotations

import concurrent.futures
import threading
import time
from collections import Counter
from datetime import UTC

import boto3
import structlog
from botocore.config import Config
from botocore.exceptions import ClientError

from .errors import error_location
from .lake_identity import LakeIdentity, clean_etag, uri_marker
from .parquet_store import split_uri
from .settings import AWS_REGION, Settings

log = structlog.get_logger(__name__)
# a move that left the source in place: the backfill job or the next load sees it
INCOMPLETE_ARCHIVE_OUTCOMES = {"source_changed", "destination_differs", "delete_denied", "copied_source_changed"}
ARCHIVE_DRAIN_SECONDS = 20                              # at stop; keep under the ECS stopTimeout


def source_bucket(settings: Settings) -> str:
    return split_uri(settings.source_prefixes[0])[0]


def archive_folders(settings: Settings) -> list[tuple[str, str, str]]:
    """(source, processed, rejected) key prefixes, paired by position (settings validates one bucket, equal lengths)."""
    return [tuple(split_uri(prefix)[1] for prefix in prefixes)
            for prefixes in zip(settings.source_prefixes, settings.processed_prefixes, settings.rejected_prefixes)]


def archive_key(key: str, sha256: str, status: str, folders: list[tuple[str, str, str]]) -> str | None:
    """<source><name> -> <processed><name>.<sha256> (<rejected> for a REJECTED hash); None for a key that isn't
    directly in a source folder. A raw key is ~212 bytes at most and this adds at most 69; S3 allows 1,024."""
    match = next((folder for folder in folders if key.startswith(folder[0])), None)
    if match is None or "/" in key[len(match[0]):]:
        return None
    source, processed, rejected = match
    return f"{rejected if status == 'REJECTED' else processed}{key[len(source):]}.{sha256}"


def archive_client(threads: int):
    """One S3 client shared by the archive threads (clients are thread-safe). Adaptive retries back off on SlowDown;
    S3 allows ~3,500 copies/deletes per second per prefix, far above these pools."""
    return boto3.session.Session().client("s3", region_name=AWS_REGION, config=Config(
        connect_timeout=10, read_timeout=60, max_pool_connections=threads + 8,
        retries={"max_attempts": 10, "mode": "adaptive"}))


def move_one(s3, bucket: str, move: dict) -> tuple[str, dict | None]:
    """Copy, then delete, conditioned on the committed ETag. Returns (outcome, marker or None).
    move holds key, etag, size, sha256, file_id and dest."""
    source, dest = move["key"], move["dest"]
    try:
        copied = s3.copy_object(Bucket=bucket, Key=dest, CopySource={"Bucket": bucket, "Key": source},
                                CopySourceIfMatch=f'"{move["etag"]}"', IfNoneMatch="*")["CopyObjectResult"]
        etag, modified = clean_etag(copied["ETag"]), copied["LastModified"]
    except ClientError as error:
        if error.response["Error"]["Code"] not in ("PreconditionFailed", "412"):
            raise
        try:                                            # an earlier run's copy, or the source changed
            head = s3.head_object(Bucket=bucket, Key=dest)
        except ClientError as head_error:
            if head_error.response["Error"]["Code"] not in ("404", "NoSuchKey", "NotFound"):
                raise
            return "source_changed", None               # stays in place; the next load sees the new bytes
        if head["ContentLength"] != move["size"]:
            return "destination_differs", None
        etag, modified = clean_etag(head["ETag"]), head["LastModified"]
    try:
        s3.delete_object(Bucket=bucket, Key=source, IfMatch=f'"{move["etag"]}"')
        outcome = "moved"
    except ClientError as error:
        code = error.response["Error"]["Code"]
        if code == "AccessDenied":
            return "delete_denied", None                # copied, source kept, no marker: a rerun finishes it
        if code not in ("PreconditionFailed", "412", "NoSuchKey"):
            raise
        outcome = "moved" if code == "NoSuchKey" else "copied_source_changed"
    marker = uri_marker(bucket, dest, None, etag, move["size"], modified.astimezone(UTC).replace(tzinfo=None), True,
                        move["sha256"], move["file_id"], "ARCHIVED", moved_from_s3_uri=f"s3://{bucket}/{source}")
    return outcome, marker


class ArchiveWorker:
    """The background archive, fed from commits. submit() takes a file whose hash is committed and queues its move.
    Each marker goes to on_marker, so the exporter commits it with its next export; nothing here writes the manifest.
    Memory is O(files in this run). CPU is about 2.5 ms per file: 8 threads ≈ 0.1 vCPU."""

    def __init__(self, settings: Settings, identity: LakeIdentity, on_marker, s3=None):
        self.bucket, self.folders = source_bucket(settings), archive_folders(settings)
        self.identity, self.on_marker = identity, on_marker
        self.s3 = s3 or archive_client(settings.archive_threads)
        self.pool = concurrent.futures.ThreadPoolExecutor(settings.archive_threads, thread_name_prefix="archive")
        self.lock = threading.Lock()
        self.futures: list[concurrent.futures.Future] = []
        self.destinations: set[str] = set()
        self.outcomes, self.failures = Counter(), Counter()

    def submit(self, key: str, etag: str | None, size: int | None, sha256: str):
        with self.identity.lock:
            status = self.identity.status_of_sha[sha256]  # KeyError: only committed hashes may move
            file_id = self.identity.file_id_of_sha[sha256]
            dest = archive_key(key, sha256, status, self.folders)
        if not etag or size is None or dest is None:     # outside a source folder, or unknown ETag: left for backfill
            log.debug("archive skipped; left for the backfill job", s3_key=key, has_etag=bool(etag),
                      has_size=size is not None, in_source_folder=dest is not None)
            return
        with self.lock:
            if dest in self.destinations:
                return
            self.destinations.add(dest)
            move = {"key": key, "etag": clean_etag(etag), "size": size, "sha256": sha256, "file_id": file_id,
                    "dest": dest}
            self.futures.append(self.pool.submit(self._move, move))

    def _move(self, move: dict):
        try:
            outcome, marker = move_one(self.s3, self.bucket, move)
        except Exception as error:                      # noqa: BLE001 - the file stays in place for the backfill job
            outcome, marker = "failed", None
            log.error("archive move failed; the file stays in its source prefix for the backfill job",
                      s3_key=move["key"], destination_key=move["dest"], exc_info=error)
            with self.lock:
                self.failures[error_location(error)] += 1
        else:
            if outcome in INCOMPLETE_ARCHIVE_OUTCOMES:
                log.warning("archive move incomplete", outcome=outcome, s3_key=move["key"],
                            destination_key=move["dest"])
            else:
                log.debug("archive move done", outcome=outcome, s3_key=move["key"], destination_key=move["dest"])
        with self.lock:
            self.outcomes[outcome] += 1
        if marker:
            self.on_marker(marker)

    def drain(self, deadline_seconds: float = ARCHIVE_DRAIN_SECONDS) -> dict:
        """At task end: wait for queued moves up to the deadline; the rest stay in place for the backfill job."""
        begun = time.monotonic()
        with self.lock:
            futures = list(self.futures)
        log.info("archive draining", queued_moves=sum(not future.done() for future in futures),
                 deadline_seconds=deadline_seconds)
        _, late = concurrent.futures.wait(futures, timeout=deadline_seconds)
        for future in late:
            future.cancel()
        self.pool.shutdown(wait=True, cancel_futures=True)
        with self.lock:
            return {"submitted": len(futures), "outcomes": dict(self.outcomes), "failures": dict(self.failures),
                    "cancelled_at_deadline": sum(future.cancelled() for future in late),
                    "drain_seconds": round(time.monotonic() - begun, 1)}
