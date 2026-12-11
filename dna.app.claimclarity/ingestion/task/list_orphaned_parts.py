"""List the silver chunk parts that no manifest will ever commit; read-only (listings, the manifest, _pending.json).

Before ParquetStore.commit_chunk reused a chunk's parts, every manifest put lost to a concurrent task uploaded the chunk
again under a new tag, and left the earlier attempt's parts in silver, unrecorded. Readers that go through the manifest
never read them, but anything reading silver/** directly sees them. A part is orphaned when its chunk is not in the
manifest's complete_chunks, not in _edi_load/_pending.json (an edi_load batch waiting to be published), and it was
last modified more than --min-age-hours ago (a task may still be committing a newer one). Prints counts and bytes per
table, how many are already in orphaned_silver_keys, and with --keys every key, for whoever may delete them.

    python -m ingestion.task.list_orphaned_parts --silver-uri s3://<bucket>/<lake>/silver/ [--keys]
"""
from __future__ import annotations

import argparse
import json
from collections import Counter
from datetime import UTC, datetime, timedelta

import boto3
from botocore.exceptions import ClientError

from .parquet_store import CHUNK_PART, SELECTION_PREFIX, split_uri
from .settings import AWS_REGION, CUSTOMER_CODE


def read_json(s3, bucket: str, key: str, optional: bool = False) -> dict | None:
    try:
        with s3.get_object(Bucket=bucket, Key=key)["Body"] as body:
            return json.loads(body.read())
    except ClientError as error:
        if optional and error.response["Error"]["Code"] in ("NoSuchKey", "404"):
            return None
        raise


def orphaned_parts(s3, bucket: str, prefix: str, min_age: timedelta) -> list[dict]:
    """{key, size, table, recorded} of every part no manifest will commit (the module docstring); recorded: listed in
    orphaned_silver_keys."""
    manifest = read_json(s3, bucket, prefix + "_manifest.json")
    if manifest.get("customer") != CUSTOMER_CODE:
        raise SystemExit(f"silver/_manifest.json belongs to {manifest.get('customer')!r}, not {CUSTOMER_CODE}")
    pending = read_json(s3, bucket, prefix.removesuffix("silver/") + "_edi_load/_pending.json", optional=True)
    kept = set(manifest["complete_chunks"]) | {entry["chunk_id"] for entry in (pending or {}).get("chunks", [])}
    recorded = set(manifest.get("orphaned_silver_keys", []))
    newest = datetime.now(UTC) - min_age
    orphans = []
    for page in s3.get_paginator("list_objects_v2").paginate(Bucket=bucket, Prefix=prefix):
        for item in page.get("Contents", []):
            key = item["Key"]
            if not key.endswith(".parquet") or key.removeprefix(prefix).startswith(SELECTION_PREFIX):
                continue
            match = CHUNK_PART.fullmatch(key.rsplit("/", 1)[-1])
            if match is None:
                raise SystemExit(f"a Parquet filename is outside the chunk layout: {key}")
            if f"{match[1]}_c{match[2]}" not in kept and item["LastModified"] < newest:
                orphans.append({"key": key, "size": item["Size"], "table": key.removeprefix(prefix).split("/", 1)[0],
                                "recorded": key in recorded})
    return orphans


def main():
    cli = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    cli.add_argument("--silver-uri", required=True, help="the lake's silver/ prefix, holding _manifest.json")
    cli.add_argument("--min-age-hours", type=float, default=24.0,
                     help="only parts last modified longer ago than this (default 24)")
    cli.add_argument("--keys", action="store_true", help="also print every orphaned key")
    args = cli.parse_args()
    bucket, prefix = split_uri(args.silver_uri)
    if not prefix.endswith("silver/"):
        raise SystemExit("--silver-uri must end with silver/")
    s3 = boto3.client("s3", region_name=AWS_REGION)
    orphans = orphaned_parts(s3, bucket, prefix, timedelta(hours=args.min_age_hours))
    parts, sizes = Counter(part["table"] for part in orphans), Counter()
    for part in orphans:
        sizes[part["table"]] += part["size"]
    for table in sorted(parts):
        print(f"{table}: {parts[table]:,} parts, {sizes[table]:,} bytes")
    chunks = len({CHUNK_PART.fullmatch(part["key"].rsplit("/", 1)[-1])[1] for part in orphans})
    print(f"orphaned: {len(orphans):,} parts in {chunks:,} chunks, {sum(sizes.values()):,} bytes; "
          f"{sum(part['recorded'] for part in orphans):,} of them in orphaned_silver_keys")
    if args.keys:
        for part in orphans:
            print(part["key"])


if __name__ == "__main__":
    main()
