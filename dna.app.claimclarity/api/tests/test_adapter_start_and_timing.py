import pytest

from api.live import STAGES, partition_ms


@pytest.mark.parametrize("raw,total", [
    ({"plan": 72.4, "sql": 7.6, "repair": 0, "checks": 1.2, "render": 85.9}, 150),
    ({"plan": 10.5}, 400),
    ({}, 0), ({"sql": 3.3, "render": 3.3, "checks": 3.4}, 10), ({"plan": -1, "sql": 5}, 3)])
def test_partition_is_exact_and_non_negative(raw, total):
    out = partition_ms(raw, total)
    assert list(out) == list(STAGES) and sum(out.values()) == total and min(out.values()) >= 0


def test_partition_keeps_shape_when_drift_is_small():
    raw = {"plan": 100.2, "sql": 50.4, "repair": 0.0, "checks": 10.1, "render": 39.0}
    out = partition_ms(raw, 200)
    assert all(abs(out[k] - raw[k]) <= 1 for k in STAGES)
