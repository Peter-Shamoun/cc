from api.mapping import chart_for, columns_for, humanize, lower_label


def test_humanize():
    assert humanize("carc_code") == "CARC code"
    assert humanize("payer_name") == "Payer name"
    assert humanize("bcbs_share") == "BCBS share"
    assert humanize("cpt") == "CPT"
    assert humanize("denial_rate") == "Denial rate"
    assert humanize("cardiology_visits") == "Cardiology visits"


def test_humanize_drops_edi_field_prefixes():
    assert humanize("n1_pr_payer_name") == "Payer name"
    assert humanize("nm1_pr_payer_name") == "Payer name"
    assert humanize("cas_reason_code") == "Reason code"
    assert humanize("svc01_2_procedure_code") == "Procedure code"
    assert humanize("clp02_claim_status") == "Claim status"
    assert humanize("dtp472_service_date") == "Service date"


def test_lower_label_keeps_acronyms():
    assert lower_label("CARC code") == "CARC code"
    assert lower_label("Service month") == "service month"


def test_chart_title_keeps_acronyms():
    rows = [["CO-97", 84], ["CO-45", 72], ["PR-1", 64]]
    cols = columns_for(["carc_code", "claims"], rows)
    assert [c["label"] for c in cols] == ["CARC code", "Claims"]
    chart = chart_for({"type": "bar", "x": "carc_code", "y": "claims"}, cols, rows)
    assert chart["title"] == "Claims by CARC code"
    assert chart["alt"].startswith("Bar chart of claims by CARC code")
    assert chart["spec"]["encoding"]["x"]["title"] == "CARC code"

