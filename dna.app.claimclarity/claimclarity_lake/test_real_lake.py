import io
import json
from types import SimpleNamespace

import pytest

from claimclarity_lake.local_snapshot_lake import LocalSnapshotLake
from claimclarity_lake.real_lake import CustomerLake, RealCustomerLake, RealLakeNotReady
from jobs.build_gold import GOLD_FAMILIES, GOLD_TABLES


def reader_manifest(tables=tuple(GOLD_TABLES)):
    manifest = {"silver_chunks_built": [], "next_part_number": 7,
                "tables": {table: {"2026-09": [{"path": f"{table}/received_month=2026-09/part-00000001.parquet",
                                                "rows": 1}]} for table in tables}}
    s3 = SimpleNamespace(get_object=lambda **kwargs: {"Body": io.BytesIO(json.dumps(manifest).encode())})
    return RealCustomerLake(s3, CustomerLake("BRLI")), manifest


def test_session_views_read_every_gold_table_part_from_the_manifest():
    reader, _ = reader_manifest()
    views = reader.session_views(False)
    assert views.version == "7"
    assert set(views.view_sql_by_relation) == {f"gold.{table}" for table in GOLD_TABLES}
    sql = views.view_sql_by_relation["gold.claim_835"]
    assert "gold/claim_835/received_month=2026-09/part-00000001.parquet" in sql
    assert "hive_partitioning=true" in sql
    assert any(prefix.endswith("gold/claim_835/") for prefix in views.allowed_prefixes)


def test_a_lake_without_277_and_hl7_gets_only_its_own_tables():
    reader, _ = reader_manifest(GOLD_FAMILIES["835_837"])
    assert set(reader.session_views(False).view_sql_by_relation) == {f"gold.{table}" for table in GOLD_FAMILIES["835_837"]}


def test_a_manifest_without_parts_for_a_table_is_not_ready():
    reader, manifest = reader_manifest()
    manifest["tables"]["line_837"] = {}
    with pytest.raises(RealLakeNotReady, match="no parts for line_837"):
        reader.gold_manifest()


def test_a_part_outside_its_table_prefix_is_not_ready():
    reader, manifest = reader_manifest()
    manifest["tables"]["claim_835"]["2026-09"][0]["path"] = "../SONICCPL/claim_835/part.parquet"
    with pytest.raises(RealLakeNotReady, match="outside its gold prefix"):
        reader.gold_manifest()


def test_snapshot_mounts_gold_and_escalation_relations(tmp_path):
    (tmp_path / "meta.json").write_text(json.dumps({"customer": "mock", "gold_version": "synthetic", "relations": []}))
    views = LocalSnapshotLake(tmp_path).session_views(True)
    assert views.version == "synthetic" and views.view_sql_by_relation == {}
    assert views.allowed_prefixes == [f"{tmp_path.resolve() / 'data' / schema}/" for schema in ("gold", "lossless")]
