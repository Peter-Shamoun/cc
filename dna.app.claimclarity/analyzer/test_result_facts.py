from analyzer.result_facts import column_facts, row_objects, sorted_by

COLUMNS = ["payer", "claims", "charges"]
ROWS = [["AETNA", 10, 500.5], ["IBC", 30, 200.0], ["CIGNA", 20, 900.25]]


def test_column_facts_cover_every_numeric_column_over_all_rows():
    facts = column_facts(COLUMNS, ROWS)
    assert set(facts) == {"claims", "charges"}
    assert facts["claims"]["sum"] == 60
    assert facts["charges"]["sum"] == 1600.75
    assert facts["charges"]["highest"] == {"value": 900.25, "row": {"payer": "CIGNA"}}
    assert facts["claims"]["lowest"] == {"value": 10, "row": {"payer": "AETNA"}}


def test_column_facts_omit_all_none_and_bool_columns():
    facts = column_facts(["name", "empty", "flag", "n"], [["a", None, True, 1], ["b", None, False, None]])
    assert set(facts) == {"n"}
    assert facts["n"]["highest"]["row"] == {"name": "a", "empty": None, "flag": True}


def test_sorted_by_names_the_first_monotonic_numeric_or_date_column():
    assert sorted_by(COLUMNS, ROWS) == "no column"
    assert sorted_by(COLUMNS, sorted(ROWS, key=lambda row: -row[2])) == "charges descending"
    assert sorted_by(["month", "paid"], [["2024-01-01", 5], ["2024-02-01", 3]]) == "month ascending"
    assert sorted_by(["payer", "paid"], [["A", 5], ["B", 5]]) == "no column"


def test_row_objects_pair_columns_with_values():
    assert row_objects(COLUMNS, ROWS[:1]) == [{"payer": "AETNA", "claims": 10, "charges": 500.5}]
