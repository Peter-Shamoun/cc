"""HL7 parsing (accept_hl7): dispatch, losslessness, the typed tables, the batch checks, and the default (REJECTED)."""
from collections import Counter
from datetime import datetime

import pytest

from ingestion.task.ingestion_task import received_datetime
from ingestion.task.parser import ParseError, parse_file
from ingestion.task.schema import conform
from ingestion.task.synthetic_hl7 import batch_file, metadata

CREATED = datetime(2026, 1, 3, 22, 0)


def parse(body: bytes, **options) -> dict[str, list]:
    return parse_file(body, "f", "SONICCPL", metadata("f", body), "run", datetime(2026, 10, 1),
                      **({"accept_hl7": True} | options))


def lines_of(body: bytes) -> list[str]:
    return [line for line in body.decode("utf-8").replace("\n", "\r").split("\r") if line]


@pytest.mark.parametrize("cancel", [False, True])
def test_every_segment_is_kept_as_received_and_every_table_conforms(cancel):
    name, body = batch_file(seed=1, created=CREATED, visits=120, cancel=cancel)
    rows = parse(body)
    for table, table_rows in rows.items():
        conform(table, table_rows)                              # DDL types and NOT NULL
    lines = lines_of(body)
    assert len(rows["hl7.segment"]) == len(lines)
    for row, line in zip(rows["hl7.segment"], lines, strict=True):
        fields, header = row["fields"], row["segment_id"] in ("MSH", "FHS", "BHS")
        rebuilt = row["segment_id"] + (fields[0] + "|".join(fields[1:]) if header else "|" + "|".join(fields))
        assert rebuilt == line                                  # the text, field for field
        assert body[row["byte_offset"]:row["byte_offset"] + row["byte_length"]] == line.encode("utf-8")
    (source,) = rows["edi.source_file"]
    assert (source["file_kind"], source["parse_status"], source["parse_messages"]) == ("HL7", "PARSED", [])
    assert source["segment_count"] == len(lines) and source["character_encoding"] in ("ascii", "utf-8")
    (batch,) = rows["hl7.batch"]
    assert batch["line_terminator"] == ("\r\n\r\n\r\n" if cancel else "\r\n")
    assert batch["fhs_07_file_created_at"] == batch["bhs_07_batch_created_at"] == CREATED
    assert batch["count_check_ok"] and batch["message_count"] == len(rows["hl7.message"]) == source["transaction_count"]
    assert (batch["fhs_seg_ord"], batch["bhs_seg_ord"], batch["fts_seg_ord"]) == (0, 1, len(lines) - 1)
    assert not rows["edi.segment"] and not rows["edi.interchange"]


def test_typed_rows_are_one_per_segment_and_belong_to_their_message():
    _, body = batch_file(seed=2, created=CREATED, visits=150)
    rows = parse(body)
    segment_ids = Counter(row["segment_id"] for row in rows["hl7.segment"])
    for segment_id, table in {"PID": "hl7.patient", "PV1": "hl7.patient_visit", "DG1": "hl7.diagnosis", "FT1": "hl7.charge",
                              "IN1": "hl7.insurance", "GT1": "hl7.guarantor", "BLG": "hl7.billing"}.items():
        assert len(rows[table]) == segment_ids[segment_id] > 0
    messages = {row["message_uid"]: row for row in rows["hl7.message"]}
    assert [row["message_ord"] for row in rows["hl7.message"]] == list(range(1, len(messages) + 1))
    assert [row["msh_10_control_id"] for row in rows["hl7.message"]] == [str(n) for n in range(1, len(messages) + 1)]
    assert {row["msh_09_1_message_code"] + "^" + row["msh_09_2_trigger_event"] for row in messages.values()} == {
        "BAR^P01", "DFT^P03", "ORM^O01"}
    by_message = Counter(row["message_uid"] for row in rows["hl7.segment"] if row["message_uid"])
    for message in messages.values():
        assert message["segment_count"] == by_message[message["message_uid"]] == \
            message["seg_ord_end"] - message["seg_ord"] + 1
        assert message["msh_07_message_at"].date() == CREATED.date() and message["msh_12_version"] == "2.3"
    code_of = {uid: row["msh_09_1_message_code"] for uid, row in messages.items()}
    assert {code_of[row["message_uid"]] for row in rows["hl7.charge"]} == {"DFT"}
    assert {code_of[row["message_uid"]] for row in rows["hl7.diagnosis"]} == {"BAR"}
    assert {code_of[row["message_uid"]] for row in rows["hl7.billing"]} == {"ORM"}


def test_field_positions_components_and_repetitions():
    body = "\r\n".join([
        "FHS|^~\\&||||4|202601032202", "BHS|^~\\&|||||202601032202",
        "MSH|^~\\&|ATLAS|LABV342|FIN||202601032203||BAR^P01|1|P|2.3||",
        "PID|1|REDACTED|REDACTED|REDACTED~REDACTED|REDACTED^REDACTED^||REDACTED|F|||REDACTED^^REDACTED||REDACTED",
        "PV1|1|L|54321||||1234567890^SMITH^JANE|^DR.^JONES^" + "|" * 38,
        "DG1|1||E11.9^SAMPLE DIABETES^ICD-10|E11.9^SAMPLE DIABETES^ICD-10",
        "DG1|2|I10|I10|SAMPLE HYPERTENSION||W",
        "GT1|1||REDACTED^REDACTED||REDACTED|REDACTED||REDACTED|f|P/F|Self^Self",
        "IN1|1|I|1234|SAMPLE HEALTH PLAN|PO BOX 1^^SPRINGFIELD^XX^12345^USA||(800) 555-0100|GRP1|||||||Insurance|"
        "REDACTED^REDACTED|Self|REDACTED|REDACTED" + "|" * 17 + "REDACTED||||||DOE,JANE|REDACTED||||T",
        "IN1|2|C|",
        "MSH|^~\\&|ATLAS|LABV342|FIN||202601032203||DFT^P03|2|P|2.3||",
        "PID|1||REDACTED||REDACTED^REDACTED^||REDACTED|M||||||",
        "PV1|1|L|54321||||1234567890^SMITH^JANE|1234567890^SMITH^JANE" + "|" * 38,
        "FT1|1|||202601031043||D|173~2269|||1||||||MAIN~CPLOE|||~|",
        "FT1|2|||2026010310||U|450||SAMPLE STAIN|x||?.??||||DRL",
        "MSH|^~\\&|ATLAS|LABV342|FIN||202601032203||ORM^O01|3|P|2.3||",
        "PID|1||REDACTED||REDACTED^REDACTED^||REDACTED|M||||||", "BLG|T^202601021530|",
        "ZZ1|a^b|c",
        "BTS|3", "FTS|1", ""]).encode()
    rows = parse(body)
    (visit, _), (first, second) = rows["hl7.patient_visit"], rows["hl7.diagnosis"]
    assert (visit["pv1_02_patient_class"], visit["pv1_03_assigned_location"]) == ("L", "54321")
    assert (visit["pv1_07_1_attending_doctor_id"], visit["pv1_07_2_attending_doctor_last_name"],
            visit["pv1_07_3_attending_doctor_first_name"]) == ("1234567890", "SMITH", "JANE")
    assert (visit["pv1_08_referring_doctor"], visit["pv1_08_1_referring_doctor_id"],
            visit["pv1_08_2_referring_doctor_last_name"]) == ("^DR.^JONES^", None, "DR.")
    assert (first["dg1_02_coding_method"], first["dg1_03_1_code"], first["dg1_03_2_text"],
            first["dg1_03_3_coding_system"], first["dg1_04_description"]) == (
        None, "E11.9", "SAMPLE DIABETES", "ICD-10", "E11.9^SAMPLE DIABETES^ICD-10")
    assert (second["dg1_02_coding_method"], second["dg1_03_1_code"], second["dg1_03_2_text"],
            second["dg1_04_description"], second["dg1_06_diagnosis_type"]) == (
        "I10", "I10", None, "SAMPLE HYPERTENSION", "W")
    (guarantor,) = rows["hl7.guarantor"]
    assert (guarantor["gt1_09_sex"], guarantor["gt1_10_guarantor_type"], guarantor["gt1_11_relationship"]) == (
        "f", "P/F", "Self^Self")
    full, stub = rows["hl7.insurance"]
    assert (full["in1_02_plan_id"], full["in1_03_company_id"], full["in1_04_company_name"], full["in1_08_group_number"],
            full["in1_15_plan_type"], full["in1_17_insured_relationship"], full["in1_36_policy_number"],
            full["in1_42_insured_employment_status"], full["in1_43_insured_sex"], full["in1_47_coverage_type"]) == (
        "I", "1234", "SAMPLE HEALTH PLAN", "GRP1", "Insurance", "Self", "REDACTED", "DOE,JANE", "REDACTED", "T")
    assert (stub["in1_01_set_id"], stub["in1_02_plan_id"], stub["in1_04_company_name"]) == (2, "C", None)
    charge, odd = rows["hl7.charge"]
    assert (charge["ft1_04_transaction_at"], charge["ft1_06_transaction_type"], charge["ft1_07_transaction_codes"],
            str(charge["ft1_10_quantity"]), charge["ft1_16_assigned_locations"]) == (
        datetime(2026, 1, 3, 10, 43), "D", ["173", "2269"], "1", ["MAIN", "CPLOE"])
    # A date-time or a number that is not one: NULL in the typed column, the text still in hl7.segment
    assert (odd["ft1_04_transaction_at"], odd["ft1_10_quantity"], odd["ft1_12_amount_unit"],
            odd["ft1_07_transaction_codes"], odd["ft1_08_description"]) == (None, None, "?.??", ["450"], None)
    odd_segment = rows["hl7.segment"][odd["seg_ord"]]
    assert (odd_segment["fields"][3], odd_segment["fields"][9]) == ("2026010310", "x")
    (billing,) = rows["hl7.billing"]
    assert (billing["blg_01_1_when_to_charge"], billing["blg_01_2_charge_at"]) == ("T", datetime(2026, 1, 2, 15, 30))
    unknown = [row for row in rows["hl7.segment"] if row["segment_id"] == "ZZ1"]    # no typed table: kept all the same
    assert unknown[0]["fields"] == ["a^b", "c"] and unknown[0]["message_uid"] == rows["hl7.message"][2]["message_uid"]
    msh = rows["hl7.segment"][2]["fields"]
    assert (msh[0], msh[1], msh[2], msh[8]) == ("|", "^~\\&", "ATLAS", "BAR^P01")     # fields[n-1] is MSH-n


def test_replacement_characters_and_bytes_that_are_not_utf8():
    _, body = batch_file(seed=3, created=CREATED, visits=200)
    assert "�".encode() in body                            # as the feed has in PV1-7
    rows = parse(body)
    assert rows["edi.source_file"][0]["character_encoding"] == "utf-8"
    assert any("�" in (row["pv1_07_attending_doctor"] or "") for row in rows["hl7.patient_visit"])
    latin = body.replace("�".encode(), b"\xe9")            # one byte per character: offsets stay byte offsets
    rows = parse(latin)
    assert rows["edi.source_file"][0]["character_encoding"] == "latin-1"
    damaged = next(row for row in rows["hl7.patient_visit"] if "\xe9" in (row["pv1_07_attending_doctor"] or ""))
    segment = rows["hl7.segment"][damaged["seg_ord"]]
    assert latin[segment["byte_offset"]:segment["byte_offset"] + segment["byte_length"]].decode("latin-1") == \
        "PV1|" + "|".join(segment["fields"])


def test_bare_messages_and_segment_terminators():
    body = b"MSH|^~\\&|EPIC|LABV342|FIN||202602010800||ORM^O01|1|P|2.3\rPID|1||REDACTED\rBLG|T^202601311200|\r"
    rows = parse(body)
    (batch,) = rows["hl7.batch"]
    assert (batch["fhs_seg_ord"], batch["bts_01_message_count"], batch["count_check_ok"], batch["message_count"],
            batch["line_terminator"]) == (None, None, None, 1, "\r")
    assert rows["edi.source_file"][0]["interchange_count"] == 0
    assert len(parse(b"\xef\xbb\xbf" + body.replace(b"\r", b"\n"))["hl7.segment"]) == 3    # a BOM, LF terminators


def test_a_count_that_disagrees_is_a_parse_message_and_structural_damage_is_rejected():
    _, body = batch_file(seed=4, created=CREATED, visits=10)
    messages = body.count(b"MSH|")
    rows = parse(body.replace(b"BTS|%d" % messages, b"BTS|%d" % (messages + 1)))
    assert rows["hl7.batch"][0]["count_check_ok"] is False
    assert rows["edi.source_file"][0]["parse_messages"] == [f"BTS-1 is {messages + 1}, the file has {messages} messages"]
    with pytest.raises(ParseError, match="missing BTS/FTS"):
        parse(body[:body.index(b"BTS|")])                       # cut off
    with pytest.raises(ParseError, match="outside a message"):
        parse(body.replace(b"MSH|", b"PID|", 1))
    with pytest.raises(ParseError, match="not an HL7 segment"):
        parse(body.replace(b"\r\nPID|", b"\r\nthis is not a segment\r\nPID|", 1))
    with pytest.raises(ParseError, match="no messages"):
        parse(b"FHS|^~\\&||||4|202601032202\r\nBHS|^~\\&|||||202601032202\r\nBTS|0\r\nFTS|1\r\n")


def test_without_accept_hl7_an_hl7_file_is_rejected_as_before():
    _, body = batch_file(seed=5, created=CREATED, visits=3)
    with pytest.raises(ParseError, match="no ISA"):
        parse(body, accept_hl7=False)


def test_a_file_is_dated_by_its_own_header_only_where_hl7_is_accepted():
    _, body = batch_file(seed=6, created=CREATED, visits=3)
    assert received_datetime(body[:8192], accept_hl7=True) == CREATED
    assert received_datetime(body[:8192], accept_hl7=False) is None
    assert received_datetime(b"MSH|^~\\&|EPIC|LABV342|FIN||202602010800||ORM^O01|1|P|2.3\r", True) == datetime(2026, 2, 1, 8)
    assert received_datetime(b"FHS|^~\\&||||4|\r\nBHS|^~\\&|||||20260105\r\n", True) == datetime(2026, 1, 5)
