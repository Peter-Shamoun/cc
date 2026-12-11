"""jobs/edi_load.py end to end on synthetic EDI: silver, gold, resume, and the customer binding. S3 is an in-memory
fake; DuckDB reads and writes Parquet under tmp_path (edi_load.uri_of_key). Local-only: it uses claimclarity_sim."""
import io
import json
from datetime import datetime, timezone
from types import SimpleNamespace

import pytest
from botocore.exceptions import ClientError

import jobs.edi_load as edi_load
from claimclarity_sim.edi_mock import Scenario, generate


class FakeS3:
    """get/put/list of one bucket: JSON and raw objects in memory, Parquet written by DuckDB under parquet_root."""

    def __init__(self, parquet_root):
        self.objects, self.parquet_root, self.puts = {}, parquet_root, []

    def _object(self, key):
        if key in self.objects:
            return self.objects[key]
        path = self.parquet_root / key
        if path.is_file():
            body = path.read_bytes()
            return dict(body=body, etag=f'"{hash(body)}"', modified=datetime(2026, 1, 1, tzinfo=timezone.utc))
        raise ClientError({"Error": {"Code": "NoSuchKey"}}, "GetObject")

    def get_object(self, Bucket, Key, IfMatch=None):
        item = self._object(Key)
        if IfMatch is not None and IfMatch != item["etag"]:
            raise ClientError({"Error": {"Code": "PreconditionFailed"}}, "GetObject")
        return {"Body": io.BytesIO(item["body"]), "ETag": item["etag"], "LastModified": item["modified"],
                "VersionId": None}

    def put_object(self, Bucket, Key, Body, ContentType=None, IfMatch=None, IfNoneMatch=None):
        current = self.objects.get(Key)
        if (IfNoneMatch == "*" and current is not None) or (IfMatch is not None and (current is None or current["etag"] != IfMatch)):
            raise ClientError({"Error": {"Code": "PreconditionFailed"}}, "PutObject")
        etag = f'"{len(self.puts)}"'
        self.objects[Key] = dict(body=Body, etag=etag, modified=datetime(2026, 1, 2, tzinfo=timezone.utc))
        self.puts.append(Key)
        return {"ETag": etag}

    def get_paginator(self, name):
        def paginate(Bucket, Prefix):
            contents = [{"Key": k, "Size": len(v["body"]), "ETag": v["etag"], "LastModified": v["modified"]}
                        for k, v in self.objects.items() if k.startswith(Prefix)]
            contents += [{"Key": str(p.relative_to(self.parquet_root)), "Size": p.stat().st_size, "ETag": '"p"',
                          "LastModified": datetime(2026, 1, 1, tzinfo=timezone.utc)}
                         for p in self.parquet_root.rglob("*") if p.is_file()
                         and str(p.relative_to(self.parquet_root)).startswith(Prefix)]
            yield {"Contents": sorted(contents, key=lambda item: item["Key"])}
        return SimpleNamespace(paginate=paginate)


@pytest.fixture(scope="module")
def synthetic_edi(tmp_path_factory):
    """A few days of synthetic 837s and 835s, loadable ones only, plus one file that is not X12."""
    out = tmp_path_factory.mktemp("edi")
    truth = generate(out, Scenario(days=30, volume_scale=.02, seed=5), ["labcorp"], return_claims=False)
    files = [(f["kind"], (out / f"labcorp/raw/received_date={f['day']}/{f['kind']}/{f['name']}").read_bytes())
             for f in truth["tenants"]["labcorp"]["files"] if f["expect"] != "rejected"]
    return files + [("835", b"not an X12 interchange")]


@pytest.fixture
def lake(tmp_path, monkeypatch, synthetic_edi):
    parquet_root = tmp_path / "s3"
    s3 = FakeS3(parquet_root)
    brli = edi_load.CUSTOMER_LAKES["BRLI"]
    for number, (kind, body) in enumerate(synthetic_edi):
        transaction = "837" if kind.startswith("837") else "835"
        s3.objects[f"{brli.raw_prefixes[transaction]}file-{number:04d}"] = dict(
            body=body, etag=f'"raw{number}"', modified=datetime(2026, 1, 1, tzinfo=timezone.utc))

    def local_uri(key):
        path = parquet_root / key
        (path if key.endswith("/") else path.parent).mkdir(parents=True, exist_ok=True)
        return str(path) + ("/" if key.endswith("/") else "")
    monkeypatch.setattr(edi_load, "uri_of_key", local_uri)
    monkeypatch.setattr(edi_load, "key_of_uri", lambda uri: str(__import__("pathlib").Path(uri).relative_to(parquet_root)))
    monkeypatch.setattr(edi_load, "configure_s3", lambda connection: None)
    return SimpleNamespace(s3=s3, store=edi_load.LakeStore(s3, brli), brli=brli, raw_files=len(synthetic_edi))


def silver(lake, **overrides):
    edi_load.load_silver(lake.store, **({"workers": 1, "memory_limit": "2GB", "chunk_bytes": 200_000,
                                         "chunk_max_files": 15} | overrides))


def gold(lake):
    edi_load.load_gold(lake.store, memory_limit="2GB", threads=2, slices=2)


def manifest(lake, key):
    return json.loads(lake.s3.objects[key]["body"])


def test_an_empty_customer_root_is_bootstrapped_and_published_with_every_input_accounted_for(lake):
    silver(lake)
    gold(lake)
    gold_manifest = manifest(lake, lake.brli.gold_manifest_key)
    silver_manifest = manifest(lake, lake.brli.silver_manifest_key)
    assert gold_manifest["silver_manifest"] == silver_manifest
    assert silver_manifest["customer"] == gold_manifest["customer"] == "BRLI"
    assert silver_manifest["files_seen"] == lake.raw_files
    assert silver_manifest["files_loaded"] + silver_manifest["files_rejected"] == lake.raw_files
    assert silver_manifest["files_rejected"] == 1
    assert gold_manifest["denial_carc_rule_version"] == "v5-includes-co24"
    assert gold_manifest["sort_columns"] == ["claim_key"]
    assert gold_manifest["relations"]["sem.remit_claims"]["rows"] > 0
    assert gold_manifest["relations"]["sem.claims"]["rows"] > 0
    assert gold_manifest["join_coverage"]["remit_claim_keys_with_submission"] > 0
    every_key = list(lake.s3.objects) + [f for entry in gold_manifest["relations"].values() for f in entry["files"]]
    assert all(key.startswith(lake.brli.output_root) or lake.brli.is_raw_key(key) for key in every_key)
    assert manifest(lake, lake.brli.pending_key)["status"] == "published"


def test_gold_has_no_global_payer_columns_and_counts_co24_as_a_denial(lake):
    silver(lake)
    gold(lake)
    import duckdb
    files = manifest(lake, lake.brli.gold_manifest_key)["relations"]["sem.adjustments"]["files"]
    con = duckdb.connect()
    columns = {c for (c,) in con.execute(f"SELECT column_name FROM (DESCRIBE SELECT * FROM "
                                         f"read_parquet({[edi_load.uri_of_key(f) for f in files]!r}))").fetchall()}
    assert columns.isdisjoint(edi_load.GLOBAL_PAYER_COLUMNS)
    assert "24" in edi_load.reference_codes.DENIAL_CARCS


def test_a_rerun_with_nothing_new_writes_nothing(lake):
    silver(lake)
    gold(lake)
    puts = len(lake.s3.puts)
    silver(lake)
    gold(lake)
    assert len(lake.s3.puts) == puts


def test_an_overwritten_loaded_object_is_refused_or_with_skip_overwritten_left_out_of_a_new_keys_batch(lake):
    silver(lake)
    gold(lake)
    overwritten = next(key for key in sorted(lake.s3.objects) if key.startswith(lake.brli.raw_prefixes["835"]))
    lake.s3.objects[overwritten] |= dict(etag='"recopied"', modified=datetime(2026, 2, 1, tzinfo=timezone.utc))
    added = f"{lake.brli.raw_prefixes['835']}file-9999"
    lake.s3.objects[added] = dict(body=lake.s3.objects[overwritten]["body"] + b"\n", etag='"new"',
                                  modified=datetime(2026, 2, 1, tzinfo=timezone.utc))
    with pytest.raises(edi_load.LoadRefused, match="1 previously loaded EDI objects were overwritten"):
        silver(lake)
    silver(lake, skip_overwritten=True)
    pending = manifest(lake, lake.brli.pending_key)
    assert [item["key"] for item in pending["raw_objects"]] == [added]
    assert pending["skipped_overwritten_keys"] == [overwritten]


def test_publish_silver_only_switches_silver_leaves_gold_and_blocks_the_next_batch_until_gold(lake):
    silver(lake)
    gold(lake)
    gold_before = lake.s3.objects[lake.brli.gold_manifest_key]["body"]
    base = manifest(lake, lake.brli.silver_manifest_key)
    sample = next(key for key in sorted(lake.s3.objects) if key.startswith(lake.brli.raw_prefixes["835"]))
    lake.s3.objects[f"{lake.brli.raw_prefixes['835']}file-9999"] = dict(
        body=lake.s3.objects[sample]["body"] + b"\n", etag='"new"', modified=datetime(2026, 2, 1, tzinfo=timezone.utc))
    silver(lake)
    edi_load.publish_silver_only(lake.store)
    published = manifest(lake, lake.brli.silver_manifest_key)
    assert published["files_seen"] == base["files_seen"] + 1
    assert set(base["complete_chunks"]) < set(published["complete_chunks"])
    assert lake.s3.objects[lake.brli.gold_manifest_key]["body"] == gold_before
    assert edi_load.active_lake(lake.store).silver_manifest == published
    assert manifest(lake, lake.brli.pending_key)["status"] == "silver_published"
    puts = len(lake.s3.puts)
    edi_load.publish_silver_only(lake.store)
    assert len(lake.s3.puts) == puts
    with pytest.raises(edi_load.LoadRefused, match="published to silver without gold"):
        silver(lake)
    with pytest.raises(edi_load.LoadRefused, match="published to silver without gold"):
        gold(lake)


def test_parallel_chunks_checkpoint_in_order_and_publish_like_sequential_chunks(lake, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    monkeypatch.setattr(edi_load, "chunk_executor", lambda parallel_chunks: ThreadPoolExecutor(parallel_chunks))
    monkeypatch.setattr(edi_load, "chunk_store", lambda customer: lake.store)
    silver(lake, parallel_chunks=3, workers=4)
    pending = manifest(lake, lake.brli.pending_key)
    seen = [item["key"] for item in pending["raw_objects"]]
    assert pending["status"] == "silver_ready" and len(pending["chunks"]) > 3
    assert sum(entry["files_seen"] for entry in pending["chunks"]) == len(seen) == lake.raw_files
    gold(lake)
    assert manifest(lake, lake.brli.silver_manifest_key)["files_seen"] == lake.raw_files


def test_a_stopped_silver_run_resumes_after_its_last_checkpointed_chunk(lake, monkeypatch):
    real_parse_chunk, calls = edi_load.parse_chunk, []

    def stop_after_two_chunks(*args, **kwargs):
        if len(calls) == 2:
            raise KeyboardInterrupt
        calls.append(1)
        return real_parse_chunk(*args, **kwargs)
    monkeypatch.setattr(edi_load, "parse_chunk", stop_after_two_chunks)
    with pytest.raises(KeyboardInterrupt):
        silver(lake)
    assert len(manifest(lake, lake.brli.pending_key)["chunks"]) == 2
    with pytest.raises(edi_load.LoadRefused, match="silver is incomplete"):
        gold(lake)
    monkeypatch.setattr(edi_load, "parse_chunk", real_parse_chunk)
    silver(lake)
    gold(lake)
    assert manifest(lake, lake.brli.silver_manifest_key)["files_seen"] == lake.raw_files


def test_writes_and_reads_outside_the_customer_are_refused(lake):
    with pytest.raises(edi_load.LoadRefused):
        lake.store.put_json("next_best_action/claimclarity_duckdb/SONICCPL/x.json", {})
    with pytest.raises(edi_load.LoadRefused):
        lake.store.raw_bytes({"key": edi_load.CUSTOMER_LAKES["SONICCPL"].raw_prefixes["835"] + "f", "etag": "e",
                              "size": 1, "last_modified": ""})
    with pytest.raises(edi_load.LoadRefused):
        edi_load.parquet_scan(lake.brli, ["next_best_action/claimclarity_duckdb/LABCORP/silver/x.parquet"])
    with pytest.raises(edi_load.LoadRefused):
        edi_load.customer_lake("brli")


def test_another_customers_pending_batch_is_refused(lake):
    lake.store.put_json(lake.brli.pending_key, {"customer": "SONICCPL", "status": "staging"})
    with pytest.raises(edi_load.LoadRefused, match="another customer"):
        silver(lake)


def test_customer_bindings_must_stay_separate():
    with pytest.raises(edi_load.LoadRefused):
        edi_load.CustomerLake("BRLI", (("835", "next_best_action/raw/edi/SONICCPL/835/x/"),
                                       ("837", "next_best_action/raw/edi/BRLI/837/x/")), source_system="s")
    a = edi_load.CustomerLake("AAA", (("835", "raw/a/"), ("837", "raw/b/")), source_system="s")
    b = edi_load.CustomerLake("BBB", (("835", "raw/a/sub/"), ("837", "raw/c/")), source_system="s")
    with pytest.raises(edi_load.LoadRefused, match="overlap"):
        edi_load.check_customer_lakes_are_disjoint({"AAA": a, "BBB": b})


def add_synthetic_277(lake, name, body):
    key = lake.brli.raw_prefixes["277"] + name
    lake.s3.objects[key] = dict(body=body, etag=f'"{name}"', modified=datetime(2026, 10, 1, tzinfo=timezone.utc))


def test_277_appends_and_rebuilds_without_changing_existing_gold_or_reparsing_835_837(lake):
    from claimclarity_lake.test_parser_277 import report_277
    silver(lake)
    gold(lake)
    baseline = manifest(lake, lake.brli.silver_manifest_key)
    old_gold = manifest(lake, lake.brli.gold_manifest_key)
    add_synthetic_277(lake, "ack", report_277())
    add_synthetic_277(lake, "status", report_277(implementation="005010X212", category="P0", line=True))
    # Existing entry point deliberately ignores new 277 inputs.
    assert edi_load.plan_silver(lake.store) == []
    silver(lake, transactions=("277",))
    pending = manifest(lake, lake.brli.pending_key)
    assert pending["input_transactions"] == ["277"]
    assert sum(chunk["files_seen"] for chunk in pending["chunks"]) == 2
    assert pending["chunks"][0]["transaction_counts"] == {"005010X214": 1, "005010X212": 1}
    assert manifest(lake, lake.brli.silver_manifest_key) == baseline
    edi_load.load_gold(lake.store, memory_limit="2GB", threads=2, slices=2, expected_transactions=("277",))
    rebuilt = manifest(lake, lake.brli.gold_manifest_key)
    committed = manifest(lake, lake.brli.silver_manifest_key)
    assert committed["complete_chunks"][:len(baseline["complete_chunks"])] == baseline["complete_chunks"]
    assert committed["files_seen"] == baseline["files_seen"] + 2
    assert rebuilt["relations"]["sem.claim_acknowledgments"]["rows"] == 1
    assert rebuilt["relations"]["sem.claim_status_reports"]["rows"] == 1
    assert rebuilt["relations"]["sem.claim_status_reasons"]["rows"] == 2
    assert rebuilt["schema_version"] == 2
    assert set(rebuilt["existing_gold_validation"]) == {f"sem.{name}" for name in edi_load.LEGACY_SEM_TABLES}
    for relation in rebuilt["existing_gold_validation"]:
        assert rebuilt["relations"][relation]["rows"] == old_gold["relations"][relation]["rows"]
    puts = len(lake.s3.puts)
    silver(lake, transactions=("277",))
    assert len(lake.s3.puts) == puts


def test_a_277_wrapper_cannot_resume_an_835_837_batch_or_publish_it(lake):
    silver(lake)
    with pytest.raises(edi_load.LoadRefused, match="another input family"):
        silver(lake, transactions=("277",))
    with pytest.raises(edi_load.LoadRefused, match="staged 277 batch"):
        edi_load.load_gold(lake.store, memory_limit="2GB", threads=2, slices=2, expected_transactions=("277",))


def test_277_resume_after_a_checkpoint_and_record_rejections(lake, monkeypatch):
    from claimclarity_lake.test_parser_277 import report_277
    silver(lake)
    gold(lake)
    for number in range(3):
        add_synthetic_277(lake, f"ack-{number}", report_277(claim=f"SYN-{number}"))
    add_synthetic_277(lake, "unsupported", report_277().replace(b"005010X214", b"005010X999"))
    original = edi_load.parse_chunk
    calls = 0
    def stop_after_one(*args, **kwargs):
        nonlocal calls
        calls += 1
        if calls == 2:
            raise RuntimeError("synthetic interruption")
        return original(*args, **kwargs)
    monkeypatch.setattr(edi_load, "parse_chunk", stop_after_one)
    with pytest.raises(RuntimeError, match="synthetic interruption"):
        silver(lake, transactions=("277",), chunk_max_files=1)
    first_chunk = manifest(lake, lake.brli.pending_key)["chunks"][0]
    monkeypatch.setattr(edi_load, "parse_chunk", original)
    silver(lake, transactions=("277",), chunk_max_files=1)
    pending = manifest(lake, lake.brli.pending_key)
    assert pending["chunks"][0] == first_chunk
    assert sum(chunk["files_loaded"] for chunk in pending["chunks"]) == 3
    assert sum(chunk["files_rejected"] for chunk in pending["chunks"]) == 1


def test_277_cli_defaults_are_local_and_old_defaults_are_preserved():
    import argparse
    local = argparse.ArgumentParser()
    edi_load.add_step_arguments(local, "silver", ("277",))
    args = local.parse_args([])
    assert (args.transactions, args.workers, args.memory_limit, args.chunk_mb) == (("277",), 1, "2GB", 25)
    existing = argparse.ArgumentParser()
    edi_load.add_step_arguments(existing, "silver")
    args = existing.parse_args([])
    assert args.transactions is None and args.chunk_mb == 100 and args.memory_limit == "8GB"


def test_277_append_requires_a_published_base_lake(lake):
    puts = len(lake.s3.puts)
    with pytest.raises(edi_load.LoadRefused, match="published 835/837 lake"):
        silver(lake, transactions=("277",))
    assert len(lake.s3.puts) == puts


def test_stability_validation_refuses_changed_rows_with_the_same_row_count(lake):
    import duckdb
    from claimclarity_lake.semantic_layer import EmptyDdlCatalog
    silver(lake)
    gold(lake)
    previous = manifest(lake, lake.brli.gold_manifest_key)
    catalog = EmptyDdlCatalog()
    with duckdb.connect() as con:
        con.execute("CREATE SCHEMA sem")
        for name in edi_load.LEGACY_SEM_TABLES:
            relation = f"sem.{name}"
            entry = previous["relations"][relation]
            sql = ("SELECT * FROM " + edi_load.parquet_scan(lake.brli, entry["files"]) if entry["files"]
                   else catalog.typed_empty_select(f"SELECT * FROM {relation}"))
            con.execute(f"CREATE VIEW {relation} AS {sql}")
        assert edi_load.validate_existing_gold(con, lake.brli, previous, previous["relations"])
        payer_files = previous["relations"]["sem.payers"]["files"]
        con.execute("CREATE OR REPLACE VIEW sem.payers AS SELECT * REPLACE ('Changed synthetic payer' AS payer_name) "
                    "FROM " + edi_load.parquet_scan(lake.brli, payer_files))
        with pytest.raises(edi_load.LoadRefused, match="changed existing rows"):
            edi_load.validate_existing_gold(con, lake.brli, previous, previous["relations"])


def add_raw_file(lake, name="file-9999"):
    sample = next(key for key in sorted(lake.s3.objects) if key.startswith(lake.brli.raw_prefixes["835"]))
    lake.s3.objects[f"{lake.brli.raw_prefixes['835']}{name}"] = dict(
        body=lake.s3.objects[sample]["body"] + b"\n", etag=f'"{name}"', modified=datetime(2026, 2, 1, tzinfo=timezone.utc))


def commit_selection(lake, run_id):
    """What AgentFlow's selector does: a selection.* part, then the manifest's selection key, ETag-conditional."""
    part = f"{lake.brli.output_root}silver/selection.candidate/_runs/{run_id}/part-{run_id}.parquet"
    lake.s3.objects[part] = dict(body=b"synthetic ledger part", etag=f'"{run_id}"',
                                 modified=datetime(2026, 2, 1, tzinfo=timezone.utc))
    key = lake.brli.silver_manifest_key
    current = lake.s3.objects[key]
    body = json.loads(current["body"])
    body.setdefault(edi_load.SELECTION_KEY, {"tables": {}, "runs": {}})["runs"][run_id] = {"candidates": 1}
    lake.s3.put_object(Bucket=edi_load.BUCKET, Key=key, Body=json.dumps(body).encode(), IfMatch=current["etag"])
    return part


@pytest.mark.parametrize("publish", ["gold", "silver_only"])
def test_the_selection_ledger_survives_a_load_and_both_publish_paths(lake, publish):
    silver(lake)
    gold(lake)
    part = commit_selection(lake, "run1")
    add_raw_file(lake)
    silver(lake)
    gold(lake) if publish == "gold" else edi_load.publish_silver_only(lake.store)
    published = manifest(lake, lake.brli.silver_manifest_key)
    assert published[edi_load.SELECTION_KEY]["runs"] == {"run1": {"candidates": 1}} and part in lake.s3.objects
    assert edi_load.SELECTION_KEY not in manifest(lake, lake.brli.gold_manifest_key)["silver_manifest"]
    assert edi_load.SELECTION_KEY not in manifest(lake, lake.brli.pending_key).get("base_silver_manifest", {})
    assert "selection.candidate" not in edi_load.live_silver_keys_by_table(lake.store, published)


def test_a_selection_commit_between_staging_and_publish_does_not_block_the_batch(lake):
    silver(lake)
    gold(lake)
    add_raw_file(lake)
    silver(lake)                                        # staged against the manifest without a ledger
    commit_selection(lake, "run2")
    gold(lake)
    published = manifest(lake, lake.brli.silver_manifest_key)
    assert manifest(lake, lake.brli.pending_key)["status"] == "published"
    assert published[edi_load.SELECTION_KEY]["runs"] == {"run2": {"candidates": 1}}
    assert edi_load.edi_part(published) == manifest(lake, lake.brli.gold_manifest_key)["silver_manifest"]
    add_raw_file(lake, "file-9998")                     # and the next batch starts on the ledger-carrying silver
    silver(lake)


def test_another_edi_load_moving_silver_is_still_refused(lake):
    silver(lake)
    gold(lake)
    add_raw_file(lake)
    silver(lake)
    key = lake.brli.silver_manifest_key
    moved = json.loads(lake.s3.objects[key]["body"]) | {"run_id": "another edi_load batch"}
    lake.s3.put_object(Bucket=edi_load.BUCKET, Key=key, Body=json.dumps(moved).encode(),
                       IfMatch=lake.s3.objects[key]["etag"])
    with pytest.raises(edi_load.LoadRefused, match="changed since this batch started"):
        gold(lake)
