from api.contract import gen_ts


def test_generated_ts_is_current():
    assert gen_ts.main(["--check"]) == 0, "run: python -m api.contract.gen_ts"
