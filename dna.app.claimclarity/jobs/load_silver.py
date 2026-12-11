"""Raw 835/837/277 EDI and HL7 -> silver parquet, for any customer: an ad hoc run of ingestion/task's parser and
exporter.

    python jobs/load_silver.py --input-uris s3://bucket/raw/835/ s3://bucket/raw/277/ \\
        --silver-uri s3://bucket/claimclarity_duckdb/SONICCPL/silver/ --customer-name SONICCPL

    python jobs/load_silver.py --accept-hl7 --input-uris s3://bucket/raw/HL7/ \\
        --silver-uri s3://bucket/claimclarity_duckdb/SONICCPL/silver/ --customer-name SONICCPL

The silver is the one ingestion/task writes for LABCORP (its schema, layout, manifest and hash identity), plus the
a277.* tables of ingestion/task/schema/02_a277_schema.sql (this job sets the task's accept_277) and, with
--accept-hl7 (the task's accept_hl7), the hl7.* tables of schema/03_hl7_schema.sql. A table gets parts only where
its files were loaded, so a lake that never saw a 277 or an HL7 file is LABCORP's silver. Without --accept-hl7 an
HL7 file is REJECTED like any object that is not X12, and a rejected hash is never parsed again: point the job at
an HL7 folder only with the flag. Only the task's SQS and archive stages are replaced. The input folders are listed
instead, and nothing is moved out of them:

    list        every object under --input-uris, planned as the task plans a queue message (LakeIdentity.plan_object):
                its (key, ETag) already recorded (skipped), its ETag a committed hash (an edi.source_uri KNOWN_HASH
                marker, no download), or downloaded
    download    to the ephemeral directory, hashed; bytes already in the lake, or already claimed in this run, become
                a KNOWN_HASH marker and are not parsed again
    parse       the task's UnitBuilder in --number-of-workers processes: staged .arrow units, REJECTED files
    export      the task's ParquetStore.export_slot: one committed chunk per --chunk-raw-megabytes of raw files
                (Parquet per table per received_month, edi.source_file, edi.source_uri, edi.ingest_run, then one
                conditional put of silver/_manifest.json)

A run that stops has committed its finished chunks; run the command again for the rest.
"""
from __future__ import annotations

import argparse
import contextlib
import hashlib
import logging
import multiprocessing
import os
import re
import shutil
import sys
import tempfile
import threading
import time
from concurrent.futures import ProcessPoolExecutor, ThreadPoolExecutor
from datetime import UTC
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT))

import boto3  # noqa: E402
import structlog  # noqa: E402
from botocore.exceptions import ClientError  # noqa: E402
from pydantic import ValidationError  # noqa: E402

from ingestion.task import ingestion_task  # noqa: E402
from ingestion.task.lake_identity import LakeIdentity, clean_etag, file_id_of, uri_marker  # noqa: E402
from ingestion.task.parquet_store import (LakeRefused, ParquetStore, export_until_committed, is_conflict,  # noqa: E402
                                          split_uri, utc_now)
from ingestion.task.settings import Settings  # noqa: E402

TRIGGERED_BY = "claimclarity.jobs.load_silver"            # edi.ingest_run.triggered_by
DOWNLOAD_THREADS = 8
DEFAULT_CHUNK_RAW_MEGABYTES = 2048


class LoadRefused(RuntimeError):
    pass


def log(message: str) -> None:
    print(f"{utc_now():%Y-%m-%dT%H:%M:%SZ} {message}", flush=True)


def quiet_task_logs() -> None:
    """The task's per-file DEBUG lines stay out of this job's output; its warnings (a rejected file) and errors show."""
    structlog.configure(wrapper_class=structlog.make_filtering_bound_logger(logging.INFO))


def task_settings(silver_uri: str, customer: str, ephemeral_directory: Path, number_of_workers: int,
                  accept_hl7: bool) -> Settings:
    """The task's settings for this run. The queue is never used. The task lets an environment variable override a
    setting; here that would silently change what the command was asked to do, so it is refused."""
    asked = dict(silver_uri=silver_uri, customer_code=customer, accept_277=True, accept_hl7=accept_hl7,
                 archive_raw_files=False)
    try:
        settings = Settings(queue_url="https://sqs.invalid/jobs-load-silver", ephemeral_directory=ephemeral_directory,
                            parser_processes=number_of_workers, **asked)
    except ValidationError as error:
        raise LoadRefused("; ".join(item["msg"] for item in error.errors())) from error
    overridden = sorted(name.upper() for name, value in asked.items() if getattr(settings, name) != value)
    if overridden:
        raise LoadRefused(f"environment variables override this command's arguments; unset {', '.join(overridden)}")
    return settings


def input_folder(uri: str) -> tuple[str, str]:
    if not uri.endswith("/"):
        raise LoadRefused(f"{uri!r} must be an s3:// folder URI with a prefix and a trailing '/'")
    try:
        bucket, prefix = split_uri(uri)
    except ValueError as error:
        raise LoadRefused(f"{uri!r} must be an s3:// folder URI with a prefix and a trailing '/'") from error
    if not prefix:
        raise LoadRefused(f"{uri!r} must be an s3:// folder URI with a prefix and a trailing '/'")
    return bucket, prefix


def list_raw_objects(client, bucket: str, prefix: str) -> list[dict]:
    return [{"bucket": bucket, "key": item["Key"], "etag": clean_etag(item["ETag"]), "size_bytes": item["Size"],
             "last_modified": item["LastModified"].astimezone(UTC).replace(tzinfo=None)}
            for page in client.get_paginator("list_objects_v2").paginate(Bucket=bucket, Prefix=prefix)
            for item in page.get("Contents", []) if not item["Key"].endswith("/") and item["Size"]]


def download(client, item: dict, raw_directory: Path, region: str, accept_hl7: bool) -> dict:
    """The task's downloader for one listed object: streamed to disk and hashed, with the task's provenance. The
    object must still be the one that was listed."""
    started = time.monotonic()
    raw_path = raw_directory / hashlib.sha1(f"{item['bucket']}/{item['key']}".encode()).hexdigest()
    try:
        response = client.get_object(Bucket=item["bucket"], Key=item["key"], IfMatch=f'"{item["etag"]}"')
    except ClientError as error:
        if is_conflict(error):
            raise LoadRefused(f"s3://{item['bucket']}/{item['key']} changed after it was listed") from error
        raise
    sha, size, head, is_ascii = hashlib.sha256(), 0, b"", True
    with open(raw_path, "wb") as raw, contextlib.closing(response["Body"]) as body:
        for chunk in body.iter_chunks(1 << 20):
            size += len(chunk)
            raw.write(chunk)
            sha.update(chunk)
            is_ascii = is_ascii and chunk.isascii()
            if len(head) < ingestion_task.HEAD_BYTES:
                head += chunk[:ingestion_task.HEAD_BYTES - len(head)]
    if size != item["size_bytes"]:
        raise LoadRefused(f"s3://{item['bucket']}/{item['key']} changed after it was listed")
    key, version_id, sha256 = item["key"], response.get("VersionId"), sha.hexdigest()
    provenance = dict(
        s3_uri=f"s3://{item['bucket']}/{key}", s3_bucket=item["bucket"], s3_key=key, s3_version_id=version_id,
        s3_etag=item["etag"], s3_last_modified=item["last_modified"],
        s3_storage_class=response.get("StorageClass", "STANDARD"), s3_region=region,
        kms_key_arn=response.get("SSEKMSKeyId"), original_filename=key.rsplit("/", 1)[-1],
        source_system=f"s3:{item['bucket']}", size_bytes=size, sha256=sha256, compression="none",
        character_encoding="ascii" if is_ascii else "latin-1",
        received_at=ingestion_task.received_datetime(head, accept_hl7) or item["last_modified"])
    return {"bucket": item["bucket"], "key": key, "raw_path": str(raw_path), "provenance": provenance,
            "sha256": sha256, "file_id": file_id_of(key, version_id),
            "seconds": {"download": time.monotonic() - started}}


def parse_files_into_units(files: list[dict], parsed_directory: str, settings: Settings) -> list[dict]:
    """One parser process's share of a chunk: the staged units the task's UnitBuilder hands on (a rejected file is
    handed on alone, without a unit)."""
    units: list[dict] = []
    builder = ingestion_task.UnitBuilder(settings, parsed_directory, units.append)
    for file in files:
        builder.add_raw_file(file)
    builder.write_unit()
    return units


def chunks_of(objects: list[dict], chunk_raw_bytes: int) -> list[list[dict]]:
    chunks, current, size = [], [], 0
    for item in objects:
        if current and size + item["size_bytes"] > chunk_raw_bytes:
            chunks.append(current)
            current, size = [], 0
        current.append(item)
        size += item["size_bytes"]
    return chunks + [current] if current else chunks


def load_silver(*, input_uris: list[str], silver_uri: str, customer: str, number_of_workers: int,
                chunk_raw_megabytes: int, ephemeral_directory: Path, region: str, accept_hl7: bool = False,
                client=None) -> dict:
    """Returns the run's totals. client replaces the S3 client (tests)."""
    settings = task_settings(silver_uri, customer, ephemeral_directory, number_of_workers, accept_hl7)
    folders = [input_folder(uri) for uri in input_uris]
    silver_bucket, silver_prefix = split_uri(settings.silver_uri)
    for bucket, prefix in folders:
        if bucket == silver_bucket and (prefix.startswith(silver_prefix) or silver_prefix.startswith(prefix)):
            raise LoadRefused("an input folder and the silver folder must not contain each other")
    client = client or boto3.client("s3", region_name=region)
    store, identity = ParquetStore(settings), LakeIdentity()
    store.s3 = client
    try:
        store.catch_up(identity)                          # every committed chunk's source files and markers
    except LakeRefused as error:
        raise LoadRefused(str(error)) from error

    listing = {(item["bucket"], item["key"]): item
               for bucket, prefix in folders for item in list_raw_objects(client, bucket, prefix)}
    to_download, markers, recorded = [], [], 0
    for item in sorted(listing.values(), key=lambda item: (item["bucket"], item["key"])):
        plan, sha256, original_file_id = identity.plan_object(item["key"], item["etag"])
        if plan == "recorded":
            recorded += 1
        elif plan == "known":
            markers.append(uri_marker(item["bucket"], item["key"], None, item["etag"], item["size_bytes"],
                                      item["last_modified"], None, sha256, original_file_id, "KNOWN_HASH"))
        else:
            to_download.append(item)
    log(f"{len(listing):,} raw files listed: {recorded:,} already recorded in silver, {len(markers):,} with a known "
        f"hash, {len(to_download):,} to download ({sum(item['size_bytes'] for item in to_download) / 1e6:.1f} MB)")

    totals = {"chunks": 0, "files": 0, "loaded": 0, "rejected": 0, "known_hash": 0, "markers": 0}
    chunks = chunks_of(to_download, chunk_raw_megabytes * 1024**2) or ([[]] if markers else [])
    if not chunks:
        return totals
    settings.ephemeral_directory.mkdir(parents=True, exist_ok=True)
    never_stopped = threading.Event()
    with tempfile.TemporaryDirectory(dir=settings.ephemeral_directory, prefix="load-silver-") as root, \
            ThreadPoolExecutor(DOWNLOAD_THREADS) as downloaders, \
            ProcessPoolExecutor(number_of_workers, mp_context=multiprocessing.get_context("spawn"),
                                initializer=quiet_task_logs) as parsers:
        raw_directory, parsed_directory = Path(root, "raw"), Path(root, "parsed")
        raw_directory.mkdir()
        for number, chunk in enumerate(chunks, 1):
            started_at = utc_now()
            files = []
            # Claimed in listing order, so the first of two files with the same bytes is the one that is loaded.
            for file in downloaders.map(lambda item: download(client, item, raw_directory, region, accept_hl7), chunk):
                provenance = file["provenance"]
                original_file_id = identity.claim(file["sha256"], provenance["s3_etag"], file["file_id"])
                if original_file_id is None:
                    files.append(file)
                    continue
                Path(file["raw_path"]).unlink()
                markers.append(uri_marker(file["bucket"], file["key"], provenance["s3_version_id"],
                                          provenance["s3_etag"], provenance["size_bytes"],
                                          provenance["s3_last_modified"], None, file["sha256"], original_file_id,
                                          "KNOWN_HASH"))
            shares = [share for share in (files[worker::number_of_workers] for worker in range(number_of_workers))
                      if share]
            units = [unit for share_units in parsers.map(parse_files_into_units, shares,
                                                         [str(parsed_directory)] * len(shares),
                                                         [settings] * len(shares))
                     for unit in share_units]
            result = export_until_committed(
                store, never_stopped, [Path(unit["directory"]) for unit in units if unit["directory"]],
                [file for unit in units for file in unit["files"]], markers, identity, Path(root, "export"),
                started_at, TRIGGERED_BY)
            markers = []
            shutil.rmtree(parsed_directory, ignore_errors=True)
            totals["chunks"] += result["chunk_id"] is not None
            for name in ("files", "loaded", "rejected", "known_hash", "markers"):
                totals[name] += result[name]
            log(f"chunk {number}/{len(chunks)} {result['chunk_id']}: {result['loaded']:,} loaded, "
                f"{result['rejected']:,} rejected, {result['known_hash']:,} known hashes, {result['parts']:,} parts, "
                f"{result['rows']:,} rows"
                + (f"; rejected by reason {result['rejections']}" if result.get("rejections") else ""))
    log(f"silver committed: {totals['chunks']:,} chunks, {totals['loaded']:,} files loaded, "
        f"{totals['rejected']:,} rejected, {totals['known_hash']:,} known hashes")
    return totals


def positive_integer(value: str) -> int:
    number = int(value)
    if number < 1:
        raise argparse.ArgumentTypeError("use a positive integer")
    return number


def customer_name_argument(value: str) -> str:
    if not re.fullmatch(r"[A-Z][A-Z0-9]{1,39}", value):
        raise argparse.ArgumentTypeError("use an upper-case customer name such as BRLI")
    return value


def main(argv: list[str] | None = None) -> None:
    cli = argparse.ArgumentParser(description=__doc__.split("\n", 1)[0])
    cli.add_argument("--input-uris", nargs="+", required=True, help="s3:// folders of raw 835/837/277 EDI (and HL7, with --accept-hl7)")
    cli.add_argument("--silver-uri", required=True, help="s3:// folder of the silver lake, ending in silver/")
    cli.add_argument("--customer-name", required=True, type=customer_name_argument)
    cli.add_argument("--accept-hl7", action="store_true",
                     help="parse HL7 v2 batch files into the hl7.* tables; without it an HL7 file is REJECTED")
    cli.add_argument("--number-of-workers", type=positive_integer, default=os.cpu_count() or 1,
                     help="parser processes")
    cli.add_argument("--chunk-raw-megabytes", type=positive_integer, default=DEFAULT_CHUNK_RAW_MEGABYTES,
                     help="raw EDI downloaded, parsed and committed as one chunk; bounds the ephemeral disk used")
    cli.add_argument("--ephemeral-directory", type=Path, default=Path(tempfile.gettempdir(), "claimclarity-load-silver"),
                     help="local directory for raw downloads and staged units")
    cli.add_argument("--region", default="us-west-2")
    args = cli.parse_args(argv)
    quiet_task_logs()
    try:
        load_silver(input_uris=args.input_uris, silver_uri=args.silver_uri, customer=args.customer_name,
                    number_of_workers=args.number_of_workers, chunk_raw_megabytes=args.chunk_raw_megabytes,
                    ephemeral_directory=args.ephemeral_directory, region=args.region, accept_hl7=args.accept_hl7)
    except (LoadRefused, LakeRefused) as error:
        cli.error(str(error))


if __name__ == "__main__":
    main()
