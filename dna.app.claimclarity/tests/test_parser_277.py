"""277 X212/X214 parsing (accept_277): dispatch, status ownership, the segment spine, and LABCORP's default."""
from datetime import datetime

import pytest

from ingestion.task.parser import ParseError, parse_file
from ingestion.task.schema import conform
from ingestion.task.synthetic_277 import metadata, report_277


@pytest.mark.parametrize("implementation,component", [
    ("005010X214", ":"), ("005010X214", "<"), ("005010X212", ":"),
    ("005010X212", "^"), ("005010X214", "\xba"),
])
def test_customer_independent_dispatch_and_status_ownership(implementation, component):
    body = report_277(implementation=implementation, component=component, extra=True, line=True)
    rows = parse_file(body, "synthetic", "BRLI", metadata("synthetic", body), "run", datetime(2026, 10, 1), accept_277=True)
    assert len(rows["a277.claim_report"]) == 1
    assert rows["a277.claim_report"][0]["report_kind"] == (
        "acknowledgment" if implementation.endswith("214") else "status_response")
    assert len(rows["a277.service_line_report"]) == 1
    assert len(rows["a277.status"]) == 5
    assert [r["composite_position"] for r in rows["a277.status"]] == [1, 1, 10, 11, 1]
    assert rows["a277.status"][-1]["status_level"] == "line"
    assert len({r["status_uid"] for r in rows["a277.status"]}) == 5
    assert rows["edi.transaction_set"][0]["count_check_ok"]
    assert rows["edi.date_time"][0]["date_end"].isoformat() == "2026-09-02"


def test_multiple_transactions_interchanges_and_unresolved_parent_are_preserved():
    first = report_277(missing_parent=True)
    second = report_277(implementation="005010X212", component="<", category="P0")
    rows = parse_file(first + second, "synthetic", "SONICCPL", metadata("synthetic", first + second),
                      "run", datetime(2026, 10, 1), accept_277=True)
    assert len(rows["edi.interchange"]) == len(rows["a277.claim_report"]) == 2
    provider = rows["a277.hl"][2]
    assert provider["hl02_parent_id"] == "99" and provider["parent_hl_uid"] is None
    assert rows["a277.hl"][4]["parent_hl_uid"] is None
    assert {row["implementation"] for row in rows["a277.claim_report"]} == {"005010X212", "005010X214"}
    assert rows["a277.status"][-1]["category_code"] == "P0"


@pytest.mark.parametrize("change", ["unknown", "disagree", "broken_control"])
def test_unsupported_or_inconsistent_headers_fail_explicitly(change):
    body = report_277()
    if change == "unknown":
        body = body.replace(b"005010X214", b"005010X999")
    elif change == "disagree":
        body = body.replace(b"ST*277*0001*005010X214", b"ST*277*0001*005010X212")
    else:
        body = body.replace(b"IEA*1*000000001", b"IEA*1*000000002")
    with pytest.raises(ParseError):
        parse_file(body, "synthetic", "BRLI", metadata("synthetic", body), "run", datetime(2026, 10, 1), accept_277=True)


def test_a_277_is_rejected_unless_accepted():
    body = report_277()
    with pytest.raises(ParseError, match="supports only 835"):
        parse_file(body, "synthetic", "LABCORP", metadata("synthetic", body), "run", datetime(2026, 10, 1))


def test_rows_conform_to_the_schema_and_the_spine_locates_every_277_loop():
    body = report_277(implementation="005010X212", extra=True, line=True)
    rows = parse_file(body, "synthetic", "SONICCPL", metadata("synthetic", body), "run", datetime(2026, 10, 1),
                      accept_277=True)
    assert rows["edi.source_file"][0]["file_kind"] == "277"
    segment_fields = conform("edi.segment", []).schema.names
    segments = [dict(zip(segment_fields, row, strict=True)) for row in rows["edi.segment"]]
    for table, table_rows in rows.items():
        conform(table, segments if table == "edi.segment" else table_rows)   # types and NOT NULL
    report, line = rows["a277.claim_report"][0], rows["a277.service_line_report"][0]
    path_of = {segment["seg_ord"]: (segment["loop_path"], segment["loop_instance_uid"]) for segment in segments}
    assert path_of[report["seg_ord"]] == ("2000A/2000B/2000C/2000D/2200D", report["report_uid"])
    assert path_of[line["seg_ord"]] == ("2000A/2000B/2000C/2000D/2200D/2220D", line["line_report_uid"])
    assert path_of[line["seg_ord_end"]] == path_of[line["seg_ord"]]            # the line's REF*6R
    patient = next(entity for entity in rows["edi.entity"] if entity["entity_id_code"] == "IL")
    assert path_of[patient["seg_ord"]] == ("2000A/2000B/2000C/2000D/2100D", patient["entity_uid"])
    # TRN, SVC and STC keep their elements on their own rows, not in edi.misc_segment as well
    report_segments = {report["seg_ord"], line["seg_ord"]} | {status["seg_ord"] for status in rows["a277.status"]}
    assert not report_segments & {misc["seg_ord"] for misc in rows["edi.misc_segment"]}
    assert report["elements"] == ["2", "SYN-INQUIRY"] and str(report["reported_charge"]) == "100"
