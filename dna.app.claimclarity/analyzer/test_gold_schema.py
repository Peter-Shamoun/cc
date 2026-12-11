import re
from types import SimpleNamespace

import duckdb
import pytest

from analyzer.gold_schema import data_coverage_line, gold_schema_block
from analyzer.opener import SessionHandle
from analyzer.tools import ToolLayer
from jobs.build_gold import GOLD_FAMILIES, GOLD_TABLES


def block_of(*families: str) -> str:
    relations = [f"gold.{table}" for family in families for table in GOLD_FAMILIES[family]]
    return gold_schema_block(SimpleNamespace(list_relations=lambda charge: relations))


@pytest.mark.parametrize("families", [("835_837",), ("835_837", "277"), ("835_837", "277", "hl7"), ("hl7",)])
def test_the_block_names_exactly_the_tables_of_the_families_the_lake_holds(families):
    block = block_of(*families)
    named = set(re.findall(r"gold\.(\w+)", block))
    reference_tables = {"carc_code", "rarc_code", "procedure_code"} if "835_837" in families else set()
    assert named == {table for family in families for table in GOLD_FAMILIES[family]} | reference_tables
    assert "NOT_IN_GOLD" not in block and "<!--" not in block


def test_every_table_section_of_the_full_block_is_a_gold_table():
    block = block_of(*GOLD_FAMILIES)
    assert set(re.findall(r"^## gold\.(\w+):", block, re.MULTILINE)) == set(GOLD_TABLES)


def test_coverage_gives_each_family_tables_row_count_in_family_order():
    con = duckdb.connect()
    con.execute("CREATE SCHEMA gold")
    con.execute("CREATE TABLE gold.line_835 AS SELECT range AS line_number FROM range(1200)")
    con.execute("CREATE TABLE gold.claim_835 AS SELECT DATE '2025-01-01' + range::INTEGER AS bpr16_effective_date "
                "FROM range(3)")
    opener = SimpleNamespace(open=lambda _escalate: SessionHandle("coverage-test", "analyst", "v-coverage", con))
    assert data_coverage_line(ToolLayer(opener)) == (
        "This customer's data covers 2025-01-01 to 2025-01-03 (by payment date). Rows: claim_835 3; line_835 1,200.")
