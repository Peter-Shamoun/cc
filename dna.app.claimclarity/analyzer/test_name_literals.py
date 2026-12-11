from analyzer.name_literals import name_literals, unknown_name_message

PAYER_NAMES = {"HUMANA INC": 40, "HUMANA HEALTH PLAN": 1852, "AETNA": 900}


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


def test_an_unstored_name_lists_the_stored_values_that_contain_it_by_rows():
    message = unknown_name_message("n1_pr_payer_name", " Humana ", PAYER_NAMES)
    assert message.startswith("no n1_pr_payer_name equals ' Humana '. Stored values that contain it: "
                              "'HUMANA HEALTH PLAN' (1852 rows), 'HUMANA INC' (40 rows). ")
    assert "AETNA" not in message and "more" not in message
    assert message.endswith("run lookup n1_pr_payer_name \" Humana \" for the full list, "
                            "filter on every value that fits, and say which you used.")


def test_more_than_ten_containing_values_are_counted():
    values = {f"HUMANA {number}": number for number in range(1, 13)}
    message = unknown_name_message("n1_pr_payer_name", "Humana", values)
    assert "'HUMANA 12' (12 rows), 'HUMANA 11' (11 rows)" in message
    assert "'HUMANA 3' (3 rows) and 2 more. " in message and "'HUMANA 2'" not in message


def test_the_closest_values_are_listed_when_none_contain_the_name():
    message = unknown_name_message("n1_pr_payer_name", "Aetan", PAYER_NAMES)
    assert "Closest stored values: 'AETNA' (900 rows). " in message and "HUMANA" not in message


def test_a_stored_name_passes():
    assert unknown_name_message("n1_pr_payer_name", "HUMANA INC", PAYER_NAMES) is None
    assert unknown_name_message("n1_pr_payer_name", "humana inc", PAYER_NAMES) is not None
