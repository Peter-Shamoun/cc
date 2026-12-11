"""The SQL guard every model-written query passes."""
import pytest

from analyzer.sql_guard import GuardError, guard


@pytest.mark.parametrize("sql", [
    "SELECT * FROM read_parquet('s3://x')", "SELECT * FROM 's3://x/y.parquet'", "SELECT * FROM duckdb_secrets()",
    "DROP VIEW sem.claims", "SELECT 1; SELECT 2", "COPY (SELECT 1) TO 'x'", "SELECT getenv('HOME')",
    "SELECT * FROM lossless.edi_entity", "SELECT * FROM memory.sem.claims", "ATTACH 'x.db'", "CREATE SECRET s (TYPE s3)",
    "SELECT * FROM glob('*')", "INSTALL httpfs", "SET threads=1", "SELECT * FROM sem.claims, read_csv('x')",
    "SELECT current_setting('s3_secret_access_key')", "PRAGMA version", "SELECT * FROM (SELECT * FROM read_text('x'))",
    "WITH x AS (SELECT * FROM read_blob('y')) SELECT * FROM x", "SELECT * FROM main.claims",
    # review round 3: scope-blind CTE names and SUMMARIZE inside a subquery
    'SELECT * FROM (WITH "/snap/truth.json" AS (SELECT 1) SELECT 1) s, "/snap/truth.json"',
    """SELECT 1 WHERE EXISTS (WITH meta AS (SELECT 1) SELECT 1) AND (SELECT count(*) FROM meta) > 0""",
    "SELECT * FROM (SUMMARIZE '/snap/truth.json')", "SELECT * FROM (DESCRIBE sem.claims)",
    "SELECT * FROM \"/snap/x.parquet\"",
])
def test_guard_blocks(sql):
    with pytest.raises(GuardError):
        guard(sql)


def test_guard_allows_analysis_sql():
    guard("WITH x AS (SELECT claim_key FROM sem.claims) SELECT count(*) FROM x JOIN sem.remit_claims USING (claim_key)")
    guard("SELECT * FROM (WITH y AS (SELECT 1 AS a) SELECT a FROM y) z")
    guard("FROM sem.claims SELECT count(*)")
    guard("WITH a AS (SELECT 1 AS v), b AS (SELECT v FROM a) SELECT * FROM b")
    guard("SELECT * FROM lossless.edi_source_file", escalate=True)


# ----------------------------------------------------------------- the Strands-route scorer (bench/strands_eval.py)
from bench.strands_eval import compare_answer  # noqa: E402

RATES = (["payer", "claims", "denial_rate"], [["Aetna", 10, 0.25], ["Cigna", 4, 0.5]])


def test_columns_match_by_value_not_name_and_rows_in_any_order():
    ok, _ = compare_answer(["p", "n", "r"], [["cigna", 4, 0.5], ["AETNA", 10, 0.25]], *RATES, {"tol": 0.0005})
    assert ok


def test_extra_numeric_column_fails_strict_but_passes_lenient():
    agent = (["payer", "claims", "denied", "denial_rate"], [["Aetna", 10, 3, 0.25], ["Cigna", 4, 2, 0.5]])
    assert not compare_answer(*agent, *RATES, {"tol": 0.0005})[0]
    assert compare_answer(*agent, *RATES, {"tol": 0.0005}, lenient=True)[0]


def test_percentage_only_where_the_question_allows_it_unless_lenient():
    agent = (["payer", "claims", "pct"], [["Aetna", 10, 25.0], ["Cigna", 4, 50.0]])
    assert not compare_answer(*agent, *RATES, {"tol": 0.0005})[0]
    assert compare_answer(*agent, *RATES, {"tol": 0.0005, "percent_cols": [2]})[0]
    assert compare_answer(*agent, *RATES, {"tol": 0.0005}, lenient=True)[0]


def test_swapped_measures_fail():
    swapped = (["payer", "denial_rate", "claims"], [["Aetna", 0.25, 10], ["Cigna", 0.5, 4]])
    assert compare_answer(*swapped, *RATES, {"tol": 0.0005})[0] is False


def test_a_more_precise_value_that_rounds_to_the_expected_one_passes():
    assert compare_answer(["rate_pct"], [[12.34]], ["rate_pct"], [[12.3]], {"tol": 0.01})[0]
    assert not compare_answer(["rate_pct"], [[12.5]], ["rate_pct"], [[12.3]], {"tol": 0.01})[0]


def test_month_as_year_month_matches_first_of_month_date():
    assert compare_answer(["m", "n"], [["2026-07", 3]], ["month", "n"], [["2026-07-01", 3]], None)[0]


def test_topn_accepts_the_full_ranking_or_any_tie_at_the_cut_off():
    expected = (["cpt", "denials"], [["A", 9], ["B", 7], ["C", 5], ["D", 5], ["E", 1]])
    spec = {"tol": 0.01, "order": "topn", "n": 3, "metric_col": 1}
    assert compare_answer(["cpt", "denials"], [["A", 9], ["B", 7], ["D", 5]], *expected, spec)[0]
    assert compare_answer(*expected, *expected, spec)[0]
    assert not compare_answer(["cpt", "denials"], [["B", 7], ["A", 9], ["C", 5]], *expected, spec)[0]
    assert not compare_answer(["cpt", "denials"], [["A", 9], ["C", 5], ["D", 5]], *expected, spec)[0]


def test_labels_ignore_case_and_separators_and_lenient_ignores_measure_order():
    assert compare_answer(["family", "n"], [["Other lab", 3]], ["test_family", "lines"], [["other_lab", 3]], None)[0]
    reordered = (["payer", "jul_n", "aug_n", "jul_pct", "aug_pct"], [["Aetna", 27, 11, 72.7, 79.3]])
    expected = (["payer", "jul_n", "jul_pct", "aug_n", "aug_pct"], [["Aetna", 27, 72.7, 11, 79.3]])
    assert not compare_answer(*reordered, *expected, None)[0]
    assert compare_answer(*reordered, *expected, None, lenient=True)[0]
