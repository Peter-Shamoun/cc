from claimclarity_lake.reference_codes import PROCEDURE_CODE_LIST, X12_CARC_LIST, X12_RARC_LIST
from claimclarity_lake.session import LakeViews, open_hardened_connection


def csv_row_count(code_list):
    with open(code_list, encoding="utf-8") as list_file:
        return sum(1 for line in list_file if not line.startswith("#")) - 1


def test_session_exposes_code_descriptions_as_gold_reference_tables(tmp_path):
    con = open_hardened_connection(LakeViews(version="t", view_sql_by_relation={}, allowed_prefixes=[str(tmp_path)],
                                             secret_sql=None, extensions_to_load=()), escalate=False)
    carc = {code: (description, is_denial, category) for code, description, is_denial, category
            in con.execute("SELECT * FROM gold.carc_code").fetchall()}
    assert carc["45"][0]
    assert carc["16"] == (carc["16"][0], True, "information") and carc["16"][0]
    assert len(carc) == csv_row_count(X12_CARC_LIST)
    assert con.execute("SELECT count(*) FROM gold.rarc_code").fetchone()[0] == csv_row_count(X12_RARC_LIST)
    assert con.execute("SELECT count(*) FROM gold.procedure_code").fetchone()[0] == csv_row_count(PROCEDURE_CODE_LIST)
