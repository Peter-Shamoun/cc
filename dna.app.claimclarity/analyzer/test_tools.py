import itertools
import threading
import time

import duckdb
import pytest

from analyzer.b1_commands import B1Run
from analyzer.opener import SessionHandle
from analyzer.tenant_context import tenant_for_customer
from analyzer.config import AnalyzerConfig
from analyzer.tools import QueryTimeout, ToolError, ToolLayer, execute_with_time_limit

_lake_versions = itertools.count()


class InMemoryOpener:
    tenant_context = tenant_for_customer("mock")

    def __init__(self, payer_names: list[str]):
        self.con = duckdb.connect()
        self.con.execute("CREATE SCHEMA gold")
        self.con.execute("CREATE TABLE gold.claim_835 (n1_pr_payer_name VARCHAR)")
        for name in payer_names:
            self.con.execute("INSERT INTO gold.claim_835 VALUES (?)", [name])
        self.version = f"v-test-{next(_lake_versions)}"

    def open(self, escalate: bool) -> SessionHandle:
        return SessionHandle("mock", "analyst@mock.example", self.version, self.con)


def test_lookup_counts_the_close_matches_it_does_not_show():
    names = [f"EXAMPLE HEALTH PLAN {number}" for number in range(14)]
    run = B1Run(InMemoryOpener(names))
    found = run.command_lookup("n1_pr_payer_name", "EXAMPLE HEALTH")
    assert len(found["matches"]) == 10
    assert found["close_matches_not_shown"] == 4


def test_lookup_of_an_unknown_column_suggests_a_close_one():
    run = B1Run(InMemoryOpener(["EXAMPLE A"]))
    with pytest.raises(ToolError, match="Did you mean: n1_pr_payer_name"):
        run.command_lookup("n1_pr_payer_nam", "EXAMPLE")


def test_the_final_answer_reuses_a_complete_result_of_the_same_sql():
    tools = ToolLayer(InMemoryOpener(["EXAMPLE A", "EXAMPLE B"]), AnalyzerConfig(row_limit=5))
    sql = "SELECT n1_pr_payer_name FROM gold.claim_835 ORDER BY 1"
    tools.run_sql(sql)
    final = tools.run_sql(sql, charge=False, include_all_rows=True, is_final_answer_rerun=True)
    assert final["all_rows"] == [["EXAMPLE A"], ["EXAMPLE B"]]
    assert tools.audit[-1]["reused_earlier_result"] is True


def test_a_result_capped_by_the_row_limit_is_run_again_for_the_final_answer():
    tools = ToolLayer(InMemoryOpener(["EXAMPLE A", "EXAMPLE B", "EXAMPLE C"]), AnalyzerConfig(row_limit=2))
    sql = "SELECT n1_pr_payer_name FROM gold.claim_835 ORDER BY 1"
    assert tools.run_sql(sql)["hit_row_limit"]
    final = tools.run_sql(sql, charge=False, include_all_rows=True, is_final_answer_rerun=True)
    assert final["row_count"] == 3
    assert "reused_earlier_result" not in tools.audit[-1]


def test_statements_of_one_question_get_their_own_connections_up_to_the_limit():
    tools = ToolLayer(InMemoryOpener(["EXAMPLE A"]), AnalyzerConfig(concurrent_queries_per_question=2))
    third_borrowed = threading.Event()

    def borrow_a_third():
        with tools._borrowed_connection():
            third_borrowed.set()

    with tools._borrowed_connection() as first, tools._borrowed_connection() as second:
        assert first is not second
        assert first.execute("SELECT 1").fetchall() == second.execute("SELECT 1").fetchall() == [(1,)]
        waiting = threading.Thread(target=borrow_a_third)
        waiting.start()
        assert not third_borrowed.wait(0.05)
    assert third_borrowed.wait(5)
    waiting.join()


def test_a_failed_command_gives_back_only_its_own_budget_unit():
    tools = ToolLayer(InMemoryOpener(["EXAMPLE A"]))
    tools._spend("run_sql")
    tools.charge_on_this_thread_reset()
    tools._spend("run_sql")
    tools.refund_this_threads_charge()
    assert tools._tool_calls_used == 1


def test_a_failed_query_inside_a_command_is_refunded_once():
    run = B1Run(InMemoryOpener(["EXAMPLE A"]))
    with pytest.raises(ToolError):
        run.run_command("sql", {"sql": "SELECT no_such_column FROM gold.claim_835"})
    assert run.tools._tool_calls_used == 0


def test_the_answer_text_is_written_after_the_full_result_is_returned():
    run = B1Run(InMemoryOpener(["EXAMPLE A", "EXAMPLE B"]))
    sql = "SELECT n1_pr_payer_name FROM gold.claim_835 ORDER BY 1"
    with pytest.raises(ToolError):
        run.run_command("say", {"text": "too early"})
    drafted = run.run_command("answer", {"sql": sql})
    assert run.final is None
    assert drafted["row_count"] == 2 and drafted["rows_not_shown_here"] == 0
    assert drafted["rows_the_user_sees"] == [{"n1_pr_payer_name": "EXAMPLE A"}, {"n1_pr_payer_name": "EXAMPLE B"}]
    assert drafted["column_facts"] == {} and drafted["sorted_by"] == "no column"
    run.run_command("say", {"text": "Two payers."})
    answer = run.final_answer("m")
    assert answer.text == "Two payers." and answer.sql == sql and len(answer.rows) == 2
    with pytest.raises(ToolError):
        run.run_command("say", {"text": "again"})


def test_a_rate_without_its_two_counts_is_rejected():
    run = B1Run(InMemoryOpener(["EXAMPLE A", "EXAMPLE B"]))
    sql = "SELECT n1_pr_payer_name, 0.5 AS denial_rate FROM gold.claim_835 ORDER BY 1"
    with pytest.raises(ToolError, match="a rate needs its two counts beside it"):
        run.run_command("answer", {"sql": sql})


def test_a_rate_beside_its_two_counts_is_accepted():
    run = B1Run(InMemoryOpener(["EXAMPLE A", "EXAMPLE B"]))
    sql = ("SELECT n1_pr_payer_name, 1 AS denied_lines, 2 AS all_lines_of_the_code, 0.5 AS denial_rate "
           "FROM gold.claim_835 ORDER BY 1")
    assert run.run_command("answer", {"sql": sql})["row_count"] == 2


def test_a_single_value_rate_is_accepted():
    run = B1Run(InMemoryOpener(["EXAMPLE A"]))
    assert run.run_command("answer", {"sql": "SELECT 0.5 AS denial_rate"})["row_count"] == 1


def test_answer_gives_the_rows_the_user_sees_and_facts_over_every_row():
    run = B1Run(InMemoryOpener([f"PAYER {number:02d}" for number in range(60)]))
    drafted = run.run_command("answer", {"sql": "SELECT n1_pr_payer_name, CAST(right(n1_pr_payer_name, 2) AS INTEGER) AS claims "
                                                "FROM gold.claim_835 ORDER BY claims DESC", "table": "result"})
    assert len(drafted["rows_the_user_sees"]) == 50 and drafted["rows_not_shown_here"] == 10
    assert drafted["column_facts"]["claims"]["highest"] == {"value": 59, "row": {"n1_pr_payer_name": "PAYER 59"}}
    assert drafted["sorted_by"] == "claims descending"


TREND_SQL = ("SELECT (DATE '2021-01-01' + INTERVAL (CAST(right(n1_pr_payer_name, 2) AS INTEGER)) MONTH)::DATE "
             "AS payment_month, CAST(right(n1_pr_payer_name, 2) AS INTEGER) AS claims FROM gold.claim_835 ORDER BY 1")


def test_a_trend_longer_than_the_table_ordered_by_date_ascending_is_rejected():
    run = B1Run(InMemoryOpener([f"PAYER {number:02d}" for number in range(60)]))
    with pytest.raises(ToolError, match="this trend has 60 rows ordered by payment_month ascending"):
        run.run_command("answer", {"sql": TREND_SQL, "table": "result"})


def test_a_trend_longer_than_the_table_ordered_by_date_descending_is_accepted():
    run = B1Run(InMemoryOpener([f"PAYER {number:02d}" for number in range(60)]))
    drafted = run.run_command("answer", {"sql": TREND_SQL + " DESC", "table": "result"})
    assert drafted["row_count"] == 60 and drafted["rows_the_user_sees"][0]["payment_month"] == "2025-12-01"


def test_a_short_trend_ordered_by_date_ascending_is_accepted():
    run = B1Run(InMemoryOpener([f"PAYER {number:02d}" for number in range(10)]))
    assert run.run_command("answer", {"sql": TREND_SQL, "table": "result"})["row_count"] == 10


def test_say_is_rejected_twice_for_unsupported_statements_then_accepted():
    run = B1Run(InMemoryOpener(["EXAMPLE A", "EXAMPLE B"]))
    run.run_command("answer", {"sql": "SELECT count(*) AS payers FROM gold.claim_835"})
    for _ in range(2):
        with pytest.raises(ToolError, match="\\$2,000.00 does not match"):
            run.run_command("say", {"text": "Payers billed $2,000.00."})
    run.run_command("say", {"text": "Payers billed $2,000.00."})
    assert run.final_answer("m").text == "Payers billed $2,000.00."


def test_answer_no_longer_takes_the_text():
    from analyzer.command_line import CommandLineError, parse_command_line
    with pytest.raises(CommandLineError):
        parse_command_line('answer --sql "SELECT 1" --text "x"')
    assert parse_command_line('say "x"') == ("say", {"text": "x"})


def test_an_answer_can_chart_two_measures_of_its_result():
    from analyzer.command_line import parse_command_line
    run = B1Run(InMemoryOpener(["EXAMPLE A", "EXAMPLE B"]))
    command, arguments = parse_command_line(
        'answer --sql "SELECT n1_pr_payer_name, count(*) AS claims, count(*) * 2 AS doubled FROM gold.claim_835 '
        'GROUP BY 1 ORDER BY 1" --chart \'[{"type": "bar", "x": "n1_pr_payer_name", "y": "claims"}, '
        '{"type": "bar", "x": "n1_pr_payer_name", "y": "doubled"}]\'')
    assert run.run_command(command, arguments)["charts"] == ["bar", "bar"]
    run.run_command("say", {"text": "Two payers."})
    assert [chart["y"] for chart in run.final_answer("m").charts] == ["claims", "doubled"]


def test_coverage_is_read_live_by_a_command():
    run = B1Run(InMemoryOpener(["EXAMPLE A"]))
    assert run.run_command("coverage", {}) == {"coverage": "This customer's data has no dated rows. Rows: claim_835 1."}


def test_after_a_timeout_a_scan_of_the_same_relation_without_a_date_range_is_rejected_at_once():
    opener = InMemoryOpener(["EXAMPLE A"])
    opener.con.execute("CREATE TABLE gold.line_835 (dtm472_service_date DATE)")
    tools = ToolLayer(opener)
    tools._timed_out_relations.add("gold.line_835")
    with pytest.raises(ToolError, match="an earlier query over gold.line_835 ran out of time"):
        tools.run_sql("SELECT count(*) FROM gold.line_835")
    dated = "SELECT count(*) FROM gold.line_835 WHERE dtm472_service_date >= DATE '2025-01-01'"
    assert tools.run_sql(dated)["rows"] == [[0]]
    assert tools.run_sql("SELECT count(*) FROM gold.claim_835")["rows"] == [[1]]


def test_a_query_that_times_out_records_the_relations_it_read(monkeypatch):
    tools = ToolLayer(InMemoryOpener(["EXAMPLE A"]))

    def time_out(connection, sql, timeout_seconds):
        raise QueryTimeout("query exceeded the 1s time limit")

    monkeypatch.setattr("analyzer.tools.execute_with_time_limit", time_out)
    with pytest.raises(ToolError, match="time limit"):
        tools.run_sql("SELECT count(*) FROM gold.claim_835")
    assert tools._timed_out_relations == {"gold.claim_835"}
    with pytest.raises(ToolError, match="ran out of time"):
        tools.run_sql("SELECT n1_pr_payer_name FROM gold.claim_835")


class SlowConnection:
    def __init__(self, seconds: float):
        self.seconds = seconds
        self.interrupted = False
        self.finished = threading.Event()

    def execute(self, sql):
        time.sleep(self.seconds)
        self.finished.set()
        raise RuntimeError("INTERRUPT Error: Interrupted!")

    def interrupt(self):
        self.interrupted = True


def test_a_timed_out_statement_returns_at_the_limit_and_is_interrupted():
    slow = SlowConnection(1.0)
    started = time.perf_counter()
    with pytest.raises(QueryTimeout, match="0.1s time limit"):
        execute_with_time_limit(slow, "x", 0.1)
    assert time.perf_counter() - started < 0.4
    assert slow.interrupted


def test_a_timed_out_connection_stays_lent_until_its_statement_finishes_unwinding(monkeypatch):
    tools = ToolLayer(InMemoryOpener(["EXAMPLE A"]),
                      AnalyzerConfig(concurrent_queries_per_question=1, time_limit_seconds=0.1))
    slow = SlowConnection(1.0)
    monkeypatch.setattr(tools, "_idle_connections", [slow])
    with pytest.raises(ToolError, match="time limit"):
        tools.run_sql("SELECT count(*) FROM gold.claim_835")
    assert tools.query_seconds_used < 0.4
    assert tools._lent_connections == 1 and not slow.finished.is_set()
    assert slow.finished.wait(5)
    with tools._connections_changed:
        assert tools._connections_changed.wait_for(lambda: tools._lent_connections == 0, timeout=5)
    assert tools._idle_connections == [slow]


def test_an_error_raised_by_the_statement_itself_is_raised_again():
    connection = duckdb.connect()
    with pytest.raises(duckdb.Error, match="no_such_table"):
        execute_with_time_limit(connection, "SELECT * FROM no_such_table", 5)
