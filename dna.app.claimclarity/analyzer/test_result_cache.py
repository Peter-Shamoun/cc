import duckdb

from analyzer.config import AnalyzerConfig
from analyzer.opener import SessionHandle
from analyzer.result_cache import MAX_CACHED_RESULT_ROWS, cached_result, result_key
from analyzer.tools import ToolLayer


class VersionedOpener:
    def __init__(self, version: str, rows: int):
        self.version = version
        self.con = duckdb.connect()
        self.con.execute("CREATE SCHEMA gold")
        self.con.execute(f"CREATE TABLE gold.claim_835 AS SELECT range AS claim_number FROM range({rows})")

    def open(self, escalate: bool) -> SessionHandle:
        return SessionHandle("cache-test", "analyst@mock.example", self.version, self.con)


def test_the_same_sql_is_answered_from_the_cache_in_a_later_question_of_the_same_lake_version():
    opener = VersionedOpener("v-cache-hit", 3)
    sql = "SELECT count(*) AS claims FROM gold.claim_835"
    ToolLayer(opener).run_sql(sql)
    later = ToolLayer(opener)
    assert later.run_sql("SELECT count(*)   AS claims\n FROM gold.claim_835")["rows"] == [[3]]
    assert later.audit[-1]["reused_earlier_result"] is True and later.audit[-1]["seconds"] == 0.0
    assert later.query_seconds_used == 0.0


def test_a_result_of_another_lake_version_is_not_reused():
    sql = "SELECT count(*) AS claims FROM gold.claim_835"
    ToolLayer(VersionedOpener("v-cache-old", 3)).run_sql(sql)
    newer = ToolLayer(VersionedOpener("v-cache-new", 5))
    assert newer.run_sql(sql)["rows"] == [[5]]
    assert "reused_earlier_result" not in newer.audit[-1]


def test_a_result_above_the_row_cap_is_not_stored():
    rows = MAX_CACHED_RESULT_ROWS + 1
    config = AnalyzerConfig(row_limit=rows + 1)
    sql = "SELECT claim_number FROM gold.claim_835"
    assert ToolLayer(VersionedOpener("v-cache-large", rows), config).run_sql(sql)["row_count"] == rows
    assert cached_result(result_key("cache-test", "v-cache-large", False, config.row_limit, sql)) is None
    assert cached_result(result_key("cache-test", "v-cache-large", False, config.final_row_limit, sql)) is None
