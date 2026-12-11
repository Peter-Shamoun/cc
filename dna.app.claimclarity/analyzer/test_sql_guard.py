import pytest

from analyzer.sql_guard import has_date_predicate, relations_read


def test_relations_read_names_the_schema_qualified_tables_and_not_the_ctes():
    sql = ("WITH paid AS (SELECT * FROM gold.claim_835) "
           "SELECT * FROM paid JOIN Gold.Line_835 USING (claim_payment_uid)")
    assert relations_read(sql) == {"gold.claim_835", "gold.line_835"}


@pytest.mark.parametrize("sql", [
    "SELECT count(*) FROM gold.line_835 WHERE dtm472_service_date >= DATE '2025-01-01'",
    "SELECT count(*) FROM gold.claim_835 c WHERE c.bpr16_effective_date BETWEEN '2025-01-01' AND '2025-12-31'",
    "SELECT count(*) FROM gold.line_835 WHERE claim_payment_uid IN "
    "(SELECT claim_payment_uid FROM gold.claim_835 WHERE CAST(bpr16_effective_date AS DATE) < '2025-06-01')",
    "SELECT count(*) FROM gold.status_277 WHERE received_month = '2025-03'",
])
def test_a_comparison_on_a_date_column_is_a_date_predicate(sql):
    assert has_date_predicate(sql)


@pytest.mark.parametrize("sql", [
    "SELECT count(*) FROM gold.line_835",
    "SELECT max(dtm472_service_date) FROM gold.line_835",
    "SELECT count(*) FROM gold.claim_835 WHERE n1_pr_payer_name = 'EXAMPLE'",
])
def test_a_statement_without_a_date_comparison_has_no_date_predicate(sql):
    assert not has_date_predicate(sql)
