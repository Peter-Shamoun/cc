from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from typing import Callable

from ingestion.task.parquet_store import CHUNK_PART, SELECTION_PREFIX
from jobs.build_gold import GOLD_FAMILIES, gold_families, sql_list

from .semantic_layer import APPEND_RELATIONS, EmptyDdlCatalog, ESCALATION
from .session import LakeViews

SILVER_READ_OPTIONS = "hive_partitioning=false, union_by_name=true"
SILVER_TABLE_NAME_PATTERN = re.compile(r"\b(" + "|".join(re.escape(table) for table in ESCALATION) + r")\b")


class RealLakeNotReady(RuntimeError):
    pass

BUCKET = "xifin-dl-curated-dev"
REGION = "us-west-2"
GOLD_PREFIX_NAME = "gold_refactor/"
LAKE_PARENT = "next_best_action/claimclarity_duckdb/"


@dataclass(frozen=True)
class CustomerLake:
    customer: str

    @property
    def output_root(self) -> str:
        return f"{LAKE_PARENT}{self.customer}/"

    @property
    def silver_manifest_key(self) -> str:
        return self.output_root + "silver/_manifest.json"


@dataclass
class RealCustomerLake:
    s3_client: object
    lake: CustomerLake
    uri_of_key: Callable[[str], str] = field(default=lambda key: f"s3://{BUCKET}/{key}")
    duckdb_extensions: tuple[str, ...] = ("httpfs", "aws")

    @classmethod
    def from_default_credential_chain(cls, customer: str) -> "RealCustomerLake":
        import boto3
        return cls(boto3.client("s3", region_name=REGION), CustomerLake(customer))

    def secret_sql(self, scope_prefix: str, secret_name: str) -> str:
        return (f"CREATE SECRET {secret_name} (TYPE s3, PROVIDER credential_chain, REGION '{REGION}', "
                f"SCOPE '{scope_prefix}')")

    def read_manifest(self, key: str) -> dict:
        try:
            return json.loads(self.s3_client.get_object(Bucket=BUCKET, Key=key)["Body"].read())
        except Exception as unreadable:
            raise RealLakeNotReady(f"real lake {self.lake.customer}: s3://{BUCKET}/{key} could not be read "
                                   f"({type(unreadable).__name__}); has the gold job published it?") from unreadable

    def gold_manifest(self) -> dict:
        manifest = self.read_manifest(self.lake.output_root + GOLD_PREFIX_NAME + "_manifest.json")
        tables = self.gold_tables(manifest)
        if not tables:
            raise RealLakeNotReady(f"real lake {self.lake.customer}: gold has no tables")
        for table in tables:
            parts = [part["path"] for month_parts in manifest["tables"].get(table, {}).values() for part in month_parts]
            if not parts:
                raise RealLakeNotReady(f"real lake {self.lake.customer}: gold has no parts for {table}")
            if any(not path.startswith(f"{table}/") for path in parts):
                raise RealLakeNotReady(f"real lake {self.lake.customer}: {table} lists a file outside its gold prefix")
        return manifest

    @staticmethod
    def gold_tables(manifest: dict) -> list[str]:
        return [table for family in gold_families(manifest["tables"]) for table in GOLD_FAMILIES[family]]

    def live_silver_keys_by_table(self) -> dict[str, list[str]]:
        manifest = self.read_manifest(self.lake.silver_manifest_key)
        if manifest.get("customer") != self.lake.customer or "complete_chunks" not in manifest:
            raise RealLakeNotReady(f"real lake {self.lake.customer}: silver/_manifest.json is another customer's "
                                   "or has no complete_chunks")
        silver_prefix = self.lake.output_root + "silver/"
        complete = set(manifest["complete_chunks"])
        keys, count, size = {}, 0, 0
        for page in self.s3_client.get_paginator("list_objects_v2").paginate(Bucket=BUCKET, Prefix=silver_prefix):
            for item in page.get("Contents", []):
                name = item["Key"].removeprefix(silver_prefix)
                if not name.endswith(".parquet") or name.startswith(SELECTION_PREFIX):
                    continue
                match = CHUNK_PART.fullmatch(name.rsplit("/", 1)[-1])
                if match is None:
                    raise RealLakeNotReady(
                        f"real lake {self.lake.customer}: silver has a Parquet file outside its chunk layout")
                if f"{match[1]}_c{match[2]}" in complete:
                    keys.setdefault(name.split("/", 1)[0], []).append(item["Key"])
                    count += 1
                    size += item["Size"]
        if (count, size) != (manifest["silver_files"], manifest["silver_bytes"]):
            raise RealLakeNotReady(
                f"real lake {self.lake.customer}: silver files or bytes do not match the committed manifest")
        return keys

    def session_views(self, escalate: bool) -> LakeViews:
        gold_prefix = self.lake.output_root + GOLD_PREFIX_NAME
        gold_manifest = self.gold_manifest()
        empty_catalog = EmptyDdlCatalog()
        view_sql_by_relation, allowed_prefixes = {}, []
        for table in self.gold_tables(gold_manifest):
            files = sorted(self.uri_of_key(gold_prefix + part["path"])
                           for month_parts in gold_manifest["tables"][table].values() for part in month_parts)
            view_sql_by_relation[f"gold.{table}"] = (
                f"SELECT * FROM read_parquet({sql_list(files)}, hive_partitioning=true, "
                "hive_types={'received_month': VARCHAR}, union_by_name=true)")
            allowed_prefixes.append(self.uri_of_key(f"{gold_prefix}{table}/"))
        if escalate:
            silver_prefix = self.lake.output_root + "silver/"
            keys_by_table = self.live_silver_keys_by_table()

            def silver_table_sql(table: str) -> str:
                files = [self.uri_of_key(key) for key in keys_by_table.get(table, [])]
                return (f"SELECT * FROM read_parquet({files!r}, {SILVER_READ_OPTIONS})" if files
                        else empty_catalog.typed_empty_select(f"SELECT * FROM {table}"))

            for relation, projection_sql in APPEND_RELATIONS.items():
                view_sql_by_relation[relation] = SILVER_TABLE_NAME_PATTERN.sub(
                    lambda name: f"({silver_table_sql(name[1])})", projection_sql)
            allowed_prefixes += [self.uri_of_key(f"{silver_prefix}{table}/") for table in ESCALATION]
        return LakeViews(version=str(gold_manifest["next_part_number"]), view_sql_by_relation=view_sql_by_relation,
                         allowed_prefixes=allowed_prefixes,
                         secret_sql=self.secret_sql, extensions_to_load=self.duckdb_extensions,
                         session_memory_limit="3GB", preserve_insertion_order=False)
