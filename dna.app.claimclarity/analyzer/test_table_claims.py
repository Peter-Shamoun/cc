import pytest

from analyzer.b1_commands import B1Run
from analyzer.test_tools import InMemoryOpener
from analyzer.tools import ToolError

SQL = "SELECT n1_pr_payer_name AS payer FROM gold.claim_835 ORDER BY 1"


def answered_run(payer_count: int) -> tuple[B1Run, dict]:
    run = B1Run(InMemoryOpener([f"PAYER {number:03d}" for number in range(payer_count)]))
    return run, run.command_answer(SQL, table="result")


def test_a_long_table_names_its_first_and_last_shown_rows():
    assert answered_run(67)[1]["table_shows"] == {
        "rows": "1-50 of 67", "first_row": {"payer": "PAYER 000"}, "last_row": {"payer": "PAYER 049"},
        "csv_attached": True}


def test_a_short_table_shows_all_its_rows():
    assert answered_run(10)[1]["table_shows"] == {"rows": "all 10", "csv_attached": False}


@pytest.mark.parametrize("text", [
    "The table lists each payer with its denial rate.",
    "See the full list below.",
    "The complete breakdown is in the table.",
    "The table shows all payers.",
    "Every payer with a denial is listed in the table.",
])
def test_whole_table_claims_are_rejected_for_a_long_table(text):
    run, _ = answered_run(67)
    with pytest.raises(ToolError, match="rows 1-50 of 67.*CSV has all 67.*payer=PAYER 049"):
        run.command_say(text)


@pytest.mark.parametrize("text", [
    "The table shows the first 50 payers; the attached CSV has all 67.",
    "PAYER 000 has the most claims.",
])
def test_accurate_table_statements_are_allowed(text):
    run, _ = answered_run(67)
    assert run.command_say(text) == {"recorded": True}


def test_whole_table_claims_are_allowed_when_the_table_shows_every_row():
    run, _ = answered_run(10)
    assert run.command_say("The table lists each payer.") == {"recorded": True}
