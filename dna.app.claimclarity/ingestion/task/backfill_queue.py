"""Sends every object already under the task's input prefixes to its SQS queue, as EventBridge "Object Created" events.

Run from the repository root: python -m ingestion.task.backfill_queue [--dry-run] [--bucket B] [--org-alias A] [--queue-url U]

Bucket, org alias and queue URL come from Settings (the BUCKET, ORG_ALIAS and QUEUE_URL environment variables, as for
the task), so the backfill and the task cannot disagree about the prefixes: the task drops objects outside its own.
A flag overrides its variable. A rerun sends every object again; the task ignores keys it has recorded.
In ECS, run it from a task definition whose container `entryPoint` is `["python", "-m", "ingestion.task.backfill_queue"]`:
a run-time `command` override cannot replace the image's ENTRYPOINT, which starts the ingestion task.
Needs s3:ListBucket on the bucket and sqs:SendMessage on the queue.
"""
from __future__ import annotations

import argparse
import json
import os
import time
from collections.abc import Iterator

import boto3
import structlog
from botocore.config import Config

from .lake_identity import clean_etag
from .logging_setup import configure_logging
from .parquet_store import split_uri
from .settings import AWS_REGION, Settings

log = structlog.get_logger(__name__)
SQS_BATCH_SIZE = 10                                       # SendMessageBatch's maximum
SEND_MAX_ATTEMPTS = 5
PROGRESS_EVERY_OBJECTS = 10_000


def object_created_body(bucket: str, key: str, size_bytes: int, etag: str) -> str:
    """The message EventBridge sends for an upload; keys are not URL-encoded there (see message_objects)."""
    return json.dumps({"source": "aws.s3", "detail-type": "Object Created",
                       "detail": {"bucket": {"name": bucket},
                                  "object": {"key": key, "size": size_bytes, "etag": clean_etag(etag)}}})


def list_objects(s3, bucket: str, prefix: str) -> Iterator[dict]:
    for page in s3.get_paginator("list_objects_v2").paginate(Bucket=bucket, Prefix=prefix):
        for item in page.get("Contents", []):
            if not item["Key"].endswith("/"):             # a console-made folder marker, not a file
                yield item


def send_batch(sqs, queue_url: str, bodies: list[str], max_attempts: int = SEND_MAX_ATTEMPTS) -> None:
    """Resends only the entries SQS reports as failed, after a growing pause (a throttled or unavailable queue needs
    time). A sender fault would fail again, and a run cannot resume, so both end in an error naming the codes."""
    entries = [{"Id": str(index), "MessageBody": body} for index, body in enumerate(bodies)]
    for attempt in range(1, max_attempts + 1):
        failures = sqs.send_message_batch(QueueUrl=queue_url, Entries=entries).get("Failed", [])
        if not failures:
            return
        codes = sorted({failure["Code"] for failure in failures})
        if attempt == max_attempts or any(failure["SenderFault"] for failure in failures):
            raise RuntimeError(f"{len(failures)} message(s) not sent after {attempt} attempt(s): {', '.join(codes)}")
        log.warning("batch entries failed; retrying them", failed=len(failures), attempt=attempt, codes=codes)
        failed_ids = {failure["Id"] for failure in failures}
        entries = [entry for entry in entries if entry["Id"] in failed_ids]
        time.sleep(0.5 * 2 ** attempt)


def backfill(settings: Settings, s3, sqs, dry_run: bool) -> dict:
    listed = sent = 0
    batch: list[str] = []

    def flush():
        nonlocal sent, batch
        if batch:
            send_batch(sqs, settings.queue_url, batch)
            sent += len(batch)
            batch = []

    for prefix_uri in settings.source_prefixes:
        bucket, prefix = split_uri(prefix_uri)
        for item in list_objects(s3, bucket, prefix):
            listed += 1
            if not dry_run:
                batch.append(object_created_body(bucket, item["Key"], item["Size"], item["ETag"]))
                if len(batch) == SQS_BATCH_SIZE:
                    flush()
            if listed % PROGRESS_EVERY_OBJECTS == 0:
                log.info("progress", listed=listed, sent=sent)
    flush()
    return {"listed": listed, "sent": sent}


def settings_from_args(argv: list[str] | None = None) -> tuple[Settings, argparse.Namespace]:
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--bucket", help="overrides BUCKET")
    cli.add_argument("--org-alias", help="overrides ORG_ALIAS")
    cli.add_argument("--queue-url", help="overrides QUEUE_URL")
    cli.add_argument("--dry-run", action="store_true", help="count the objects without sending anything")
    args = cli.parse_args(argv)
    # Settings lets an environment variable beat a constructor value, so a flag is set as one.
    for variable, value in (("BUCKET", args.bucket), ("ORG_ALIAS", args.org_alias), ("QUEUE_URL", args.queue_url)):
        if value:
            os.environ[variable] = value
    return Settings(), args


def main(argv: list[str] | None = None) -> None:
    configure_logging()
    settings, args = settings_from_args(argv)
    log.info("backfill starting", bucket=settings.bucket, org_alias=settings.org_alias,
             prefixes=settings.source_prefixes, queue_url=settings.queue_url, dry_run=args.dry_run)
    s3 = boto3.client("s3", region_name=AWS_REGION, config=Config(connect_timeout=10, read_timeout=60,
                                                                  retries={"max_attempts": 3}))
    sqs = boto3.client("sqs", region_name=AWS_REGION, config=Config(connect_timeout=10, read_timeout=30,
                                                                    retries={"max_attempts": 3}))
    log.info("backfill finished", **backfill(settings, s3, sqs, args.dry_run))


if __name__ == "__main__":
    main()
