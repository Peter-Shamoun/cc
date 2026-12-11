"""Hash identity: a raw file IS its sha256, not its S3 key.

A name can be reused with new bytes, so "this key is in the lake" means nothing. "Already loaded" means the hash
is in a committed edi.source_file row (a REJECTED hash counts too: the same bytes, with the same parser, would be
rejected again). Bytes already in the lake that are seen at another key are not parsed or written again. They get one
edi.source_uri KNOWN_HASH marker, and a key seen with more than one hash is flagged uri_overwritten.

The identity is read from the live silver chunk by chunk (ParquetStore.catch_up): the edi.source_file and
edi.source_uri parts of every committed chunk it has not read yet. A chunk another writer commits is read at the
next export, so the task never loads bytes committed meanwhile.

Per object, cheapest check first (plan_object):
  recorded   (key, ETag) already has a marker: nothing to do
  known      the ETag maps to a committed hash (SSE-S3: a single-part ETag is the bytes' MD5): marker only, no download
  download   otherwise: download and hash; LakeIdentity.claim then decides between marker only and parse
"""
from __future__ import annotations

import hashlib
import threading
from collections import defaultdict


def clean_etag(etag: str | None) -> str | None:
    return (etag or "").strip('"') or None


def file_id_of(key: str, version_id: str | None) -> str:
    """sha1(key#version_id)[:16], the live silver's rule. With
    versioning suspended every object's version is "null", so a key reused with new bytes gets the same file_id as
    before (the known collisions in silver_schema/silver_schema.md). Identity is still the sha256: trace and look up
    files by sha256 through edi.source_file / edi.source_uri, not by recomputing file_id."""
    return hashlib.sha1(f"{key}#{version_id}".encode()).hexdigest()[:16]


def uri_marker(bucket: str, key: str, version_id: str | None, etag: str | None, size_bytes: int | None,
               last_modified, is_latest: bool | None, sha256: str, file_id: str, kind: str,
               moved_from_s3_uri: str | None = None) -> dict:
    """An edi.source_uri row without its commit fields (uri_overwritten, other_sha256_at_uri, recorded_at,
    ingest_run_id), which ParquetStore.export_slot sets when it commits the row."""
    return {"s3_uri": f"s3://{bucket}/{key}", "s3_bucket": bucket, "s3_key": key, "s3_version_id": version_id,
            "s3_etag": clean_etag(etag), "size_bytes": size_bytes, "s3_last_modified": last_modified,
            "is_latest": is_latest, "sha256": sha256, "file_id": file_id, "marker_kind": kind,
            "moved_from_s3_uri": moved_from_s3_uri}


class LakeIdentity:
    """What the lake holds, by content. The downloaders, the SQS manager, the exporter and the archive share it under
    lock. It starts empty; ParquetStore.catch_up fills it from the committed chunks."""

    def __init__(self):
        self.lock = threading.Lock()
        self.chunks: set[str] = set()                   # committed chunks already read into this identity
        self.status_of_sha: dict[str, str] = {}         # committed hashes: PARSED if any load parsed, else REJECTED
        self.file_id_of_sha: dict[str, str] = {}        # each hash's original: PARSED before REJECTED, then not a copy
        self._original_rank: dict[str, tuple[bool, bool]] = {}
        self.etag_sha: dict[str, str] = {}
        self.uri_seen: set[tuple[str, str | None]] = set()
        self.shas_by_key: dict[str, set[str]] = defaultdict(set)
        self.claimed: dict[str, str] = {}               # sha256 -> file_id of a downloaded file not yet committed

    def _commit_file(self, sha256: str, file_id: str, status: str, is_copy: bool = False):
        rank = (status == "REJECTED", is_copy)
        if sha256 not in self._original_rank or rank < self._original_rank[sha256]:
            self._original_rank[sha256], self.file_id_of_sha[sha256] = rank, file_id
        if status != "REJECTED":
            self.status_of_sha[sha256] = "PARSED"
        else:
            self.status_of_sha.setdefault(sha256, "REJECTED")
        self.claimed.pop(sha256, None)

    def _see(self, key: str, etag: str | None, sha256: str):
        etag = clean_etag(etag)
        if etag:
            self.etag_sha.setdefault(etag, sha256)
        self.uri_seen.add((key, etag))
        self.shas_by_key[key].add(sha256)

    def record_lake(self, chunk_ids: set[str], source_files: list[dict], markers: list[dict]):
        """Rows read from committed chunks: edi.source_file (file_id, s3_key, s3_etag, sha256, parse_status,
        duplicate_of_file_id) and edi.source_uri (s3_key, s3_etag, sha256)."""
        with self.lock:
            for row in source_files:
                self._commit_file(row["sha256"], row["file_id"], row["parse_status"],
                                  row["duplicate_of_file_id"] is not None)
                self._see(row["s3_key"], row["s3_etag"], row["sha256"])
            for marker in markers:
                self._see(marker["s3_key"], marker["s3_etag"], marker["sha256"])
            self.chunks |= chunk_ids

    def plan_object(self, key: str, etag: str | None) -> tuple[str, str | None, str | None]:
        """(plan, sha256, file_id): ("recorded", ...), ("known", ...) or ("download", None, None)."""
        etag = clean_etag(etag)
        with self.lock:
            sha256 = self.etag_sha.get(etag) if etag else None
            if sha256 in self.status_of_sha:
                plan = "recorded" if (key, etag) in self.uri_seen else "known"
                return plan, sha256, self.file_id_of_sha[sha256]
        return "download", None, None

    def claim(self, sha256: str, etag: str | None, file_id: str) -> str | None:
        """After a download: the file_id already holding these bytes (committed, or claimed by another file of this
        run), or None if this file is the first and must be parsed. Each hash is claimed once."""
        with self.lock:
            if etag:
                self.etag_sha.setdefault(clean_etag(etag), sha256)
            if sha256 in self.status_of_sha:
                return self.file_id_of_sha[sha256]
            if sha256 in self.claimed:
                return self.claimed[sha256]
            self.claimed[sha256] = file_id
            return None

    def record_commit(self, chunk_id: str | None, files: list[tuple[str, str, str]], markers: list[dict]):
        """After this task's manifest put: files are (sha256, file_id, status); markers are the committed
        edi.source_uri rows. chunk_id is None when nothing was written (every file was committed meanwhile)."""
        with self.lock:
            for sha256, file_id, status in files:
                self._commit_file(sha256, file_id, status)
            for marker in markers:
                self._see(marker["s3_key"], marker["s3_etag"], marker["sha256"])
            if chunk_id:
                self.chunks.add(chunk_id)
