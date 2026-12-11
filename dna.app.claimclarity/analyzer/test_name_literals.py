from analyzer.name_literals import name_literals, unknown_name_message

PAYER_NAMES = frozenset({"HUMANA INC", "HUMANA HEALTH PLAN", "AETNA"})


def test_literals_compared_by_equals_are_found():
    sql = "SELECT count(*) FROM gold.payment_835 WHERE n1_pr_payer_name = 'Humana' AND payee <> 'X'"
    assert name_literals(sql) == [("n1_pr_payer_name", "Humana", False)]


def test_literals_in_a_list_are_found_but_not_excluded_ones():
    sql = ("SELECT 1 FROM gold.claim_837 c WHERE c.nm1_pr_payer_name IN ('AETNA', 'CIGNA') "
           "AND nm1_pr_payer_name NOT IN ('X') AND nm1_pr_payer_name != 'Y'")
    assert name_literals(sql) == [("nm1_pr_payer_name", "AETNA", False), ("nm1_pr_payer_name", "CIGNA", False)]


def test_a_column_wrapped_in_upper_is_compared_case_insensitively():
    sql = "SELECT 1 FROM gold.payment_835 WHERE upper(trim(n1_pr_payer_name)) = 'AETNA'"
    assert name_literals(sql) == [("n1_pr_payer_name", "AETNA", True)]
    assert unknown_name_message("n1_pr_payer_name", "aetna", PAYER_NAMES, case_insensitive=True) is None


def test_an_unstored_name_lists_the_stored_values_that_contain_it():
    message = unknown_name_message("n1_pr_payer_name", "Humana", PAYER_NAMES)
    assert message.startswith("no n1_pr_payer_name equals 'Humana'. Stored values that contain it: ")
    assert "'HUMANA INC'" in message and "'HUMANA HEALTH PLAN'" in message and "AETNA" not in message


def test_a_stored_name_passes():
    assert unknown_name_message("n1_pr_payer_name", "HUMANA INC", PAYER_NAMES) is None
    assert unknown_name_message("n1_pr_payer_name", "humana inc", PAYER_NAMES) is not None
