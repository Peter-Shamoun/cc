"""Ingestion task deployment location overrides; no AWS clients or customer data.

The candidate selector moved to AgentFlow (agentflow.labcorp_candidate_selection),
which has its own override tests.
"""
from pathlib import Path

import pytest

from ingestion.task.settings import load_settings


ROOT = Path(__file__).resolve().parents[1]
PIPELINE = ROOT / "ingestion/task/config.yaml"


@pytest.fixture(autouse=True)
def clean_environment(monkeypatch):
    import os
    for name in os.environ:
        if name.startswith("CLAIMCLARITY_"):
            monkeypatch.delenv(name)


def test_yaml_defaults():
    assert load_settings(PIPELINE).silver_uri == "s3://example-labcorp/silver/"


def test_environment_overrides_source_and_silver(monkeypatch):
    for name, value in {
        "SOURCE_BUCKET": "example-labcorp",
        "ORG_ALIAS": "example-org",
        "SILVER_BUCKET": "example-silver",
        "SILVER_PREFIX": "labcorp/silver",
    }.items():
        monkeypatch.setenv(f"CLAIMCLARITY_{name}", value)
    ingestion = load_settings(PIPELINE)
    assert ingestion.source_prefixes == ["s3://example-labcorp/example-org/ai_remits/input/",
                                         "s3://example-labcorp/example-org/ai_submissions/input/"]
    assert ingestion.silver_uri == "s3://example-silver/labcorp/silver/"


@pytest.mark.parametrize("bucket,prefix", [
    ("example", None), (None, "silver"), ("", "silver"), ("example", ""),
    ("s3://example", "silver"), ("example", "/"), ("example", "s3://other/silver"),
])
def test_invalid_or_partial_override_fails(monkeypatch, bucket, prefix):
    for suffix, value in (("BUCKET", bucket), ("PREFIX", prefix)):
        if value is not None:
            monkeypatch.setenv(f"CLAIMCLARITY_SILVER_{suffix}", value)
    with pytest.raises(ValueError):
        load_settings(PIPELINE)


@pytest.mark.parametrize("bucket,org_alias", [
    ("example", None), (None, "org"), ("", "org"), ("example", ""), ("s3://example", "org"), ("example", "a/b"),
    ("example", ".."),
])
def test_source_override_needs_a_bucket_and_one_folder(monkeypatch, bucket, org_alias):
    for name, value in (("SOURCE_BUCKET", bucket), ("ORG_ALIAS", org_alias)):
        if value is not None:
            monkeypatch.setenv(f"CLAIMCLARITY_{name}", value)
    with pytest.raises(ValueError):
        load_settings(PIPELINE)


def test_environment_still_enforces_disjoint_paths(monkeypatch):
    monkeypatch.setenv("CLAIMCLARITY_SILVER_BUCKET", "example-labcorp")
    monkeypatch.setenv("CLAIMCLARITY_SILVER_PREFIX", "example-org/ai_remits/input/silver")
    with pytest.raises(ValueError, match="disjoint"):
        load_settings(PIPELINE)


def test_defaults_are_the_labcorp_deployment(tmp_path):
    config = tmp_path / "config.yaml"
    config.write_text('queue_url: "https://sqs.us-west-2.amazonaws.com/000000000000/synthetic"\n')
    settings = load_settings(config)
    assert settings.silver_uri == "s3://xifin-dl-curated-dev/next_best_action/claimclarity_duckdb/LABCORP/silver/"
    assert [len(settings.source_prefixes), len(settings.processed_prefixes), len(settings.rejected_prefixes)] == [2, 2, 2]


def test_a_slot_max_age_past_the_sqs_visibility_limit_fails(tmp_path):
    config = tmp_path / "config.yaml"
    config.write_text(PIPELINE.read_text() + "\nslot_max_age_seconds: 42400\n")
    with pytest.raises(ValueError, match="12 h visibility"):
        load_settings(config)


def test_production_config_rejects_mapping_csv(tmp_path):
    config = tmp_path / "config.yaml"
    config.write_text(PIPELINE.read_text() + "\nmapping_s3_uri: s3://example/mapping.csv\n")
    with pytest.raises(ValueError, match="Extra inputs are not permitted"):
        load_settings(config)
