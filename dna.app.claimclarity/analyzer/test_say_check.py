from analyzer.say_check import unsupported_statements

COLUMNS = ["payer", "claim_count", "charges", "denial_rate"]
ROWS = [["IBC", 2727, 1234.56, 0.123], ["AETNA", 40, 82270000.0, 0.5], ["CIGNA", 12, 99.0, 0.05]]


def check(text):
    return unsupported_statements(text, COLUMNS, ROWS, len(ROWS))


def test_money_matches_a_cell_rounded_to_cents():
    assert check("IBC billed $1,234.56.") == []
    assert check("IBC billed $1,234.57.") == ["$1,234.57 does not match any value in the result, a column sum "
                                              "or the row count"]


def test_money_with_a_scale_suffix_matches_the_scaled_cell():
    assert check("AETNA billed $82.27M.") == []
    assert check("AETNA billed $82.3M.") == []
    assert len(check("AETNA billed $81.27M.")) == 1


def test_percentages_match_fractions_or_whole_percent_cells():
    assert check("IBC denies 12.3% and AETNA 50%.") == []
    assert len(check("IBC denies 13.3%.")) == 1


def test_plain_numbers_match_cells_sums_and_row_count():
    assert check("IBC has 2,727 claims of 2,779 in total across 3 payers.") == []
    assert len(check("IBC has 2,728 claims.")) == 1


def test_ignored_numbers():
    assert check('In 2024 the top 5 of "PLAN 4455" with CARC 45, CO-97 and code 4455 had 7 rows.') == []


def test_a_count_written_as_money_is_rejected():
    assert check("IBC has $2,727.00.") == ["$2,727.00 is a count in column claim_count: write it without $"]
    assert check("IBC has 2,727 claims.") == []


def test_a_superlative_must_name_a_highest_or_lowest_row():
    assert check("AETNA has the largest charges.") == []
    assert check("IBC has the largest charges.") == []
    rows = [["IBC", 50, 300.0, 0.2], ["AETNA", 40, 900.0, 0.5], ["CIGNA", 12, 99.0, 0.05], ["HUMANA", 45, 150.0, 0.3]]
    assert unsupported_statements("IBC has the largest charges.", COLUMNS, rows, 4) == []
    assert unsupported_statements("HUMANA has the largest charges.", COLUMNS, rows, 4) == [
        "HUMANA is not the highest or lowest of any column; highest claim_count is IBC"]


def test_money_written_without_cents_matches_the_rounded_value():
    assert unsupported_statements("Paid was $1,234.", ["paid"], [[1234.37]], 1) == []


def test_the_transaction_set_numbers_are_not_checked():
    assert unsupported_statements("An 835 is a remittance; 837 is a claim.", ["paid"], [[10.5]], 1) == []


def test_a_sentence_naming_several_rows_is_not_checked_for_superlatives():
    rows = [["AETNA", 30], ["CIGNA", 20], ["HUMANA", 10]]
    assert unsupported_statements("The largest are AETNA and CIGNA.", ["payer", "claims"], rows, 3) == []
    assert unsupported_statements("CIGNA is the largest.", ["payer", "claims"], rows, 3) != []
