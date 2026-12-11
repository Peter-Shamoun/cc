"""HL7 v2 parser for the hl7.* tables (schema/03_hl7_schema.sql), used only where accept_hl7 is set.

A file is a batch: FHS, BHS, messages (each from its MSH to the next MSH or BTS), BTS, FTS; bare messages without
the batch segments are read too. Segments end in CR, LF or any run of them (the CANCEL files send CR LF three
times), and blank lines are not segments.

Lossless: every segment goes to hl7.segment with all its fields as received. PID, PV1, DG1, FT1, IN1, GT1 and BLG
also get a typed row; any other segment, and any message type, is kept in hl7.segment alone. Nothing is unescaped,
trimmed, normalized or dropped. A date-time or number that is not one is NULL in its typed column and still in
hl7.segment.fields.

REJECTED (ParseError): a line that is not a segment, a segment outside a message, a file without a message, and a
file whose FHS or BHS has no FTS or BTS (cut off). A BTS-1 that disagrees with the messages found is a parse message.
"""
from __future__ import annotations

import codecs
import re
from datetime import datetime
from decimal import Decimal, InvalidOperation
from functools import lru_cache

from .errors import ParseError

FILE_KIND = "HL7"
HEADER_SEGMENTS = ("FHS", "BHS", "MSH")          # field 1 is the field separator, field 2 the encoding characters
_BOM = b"\xef\xbb\xbf"
_SEGMENT_ID = re.compile(r"[A-Z][A-Z0-9]{2}")
_LINE = re.compile(rb"[^\r\n]+")
_PADDING = b" \t\x00\x1a"                        # a line of only these is transport padding, not a segment
_DATE_TIME_FORMATS = {8: "%Y%m%d", 12: "%Y%m%d%H%M", 14: "%Y%m%d%H%M%S"}
_FOUR_DECIMALS = Decimal("0.0001")
CHUNK_BYTES = 1 << 20


def _start(data) -> int:
    return len(_BOM) if bytes(data[:len(_BOM)]) == _BOM else 0


def looks_like_hl7(data) -> bool:
    """The object starts with an HL7 header segment (X12 starts with ISA)."""
    if isinstance(data, str):
        data = data[:16].encode("utf-8", "replace")
    start = _start(data)
    head = bytes(data[start:start + 4])
    return len(head) == 4 and head[:3] in (b"FHS", b"BHS", b"MSH") and not head[3:4].isalnum()


@lru_cache(maxsize=1 << 16)
def _date_time(value: str | None) -> datetime | None:
    """yyyymmdd, yyyymmddHHMM or yyyymmddHHMMSS; None for anything else."""
    if not value or len(value) not in _DATE_TIME_FORMATS or not (value.isascii() and value.isdigit()):
        return None
    try:
        return datetime.strptime(value, _DATE_TIME_FORMATS[len(value)])
    except ValueError:
        return None


def hl7_file_datetime(head: bytes) -> datetime | None:
    """The file's own date: field 7 of its first FHS, BHS or MSH that holds one (FHS-7 file creation, BHS-7 batch
    creation, MSH-7 message date-time). None: the file is dated by its S3 arrival."""
    start = _start(head)
    separator = head[start + 3:start + 4]
    for match in _LINE.finditer(head, start):
        line = match.group()
        if line[:3] not in (b"FHS", b"BHS", b"MSH"):
            continue
        pieces = line.split(separator)
        found = _date_time(pieces[6].decode("ascii", "replace")) if len(pieces) > 6 else None
        if found or line[:3] == b"MSH":
            return found
    return None


def _is_utf8(data) -> bool:
    decoder = codecs.getincrementaldecoder("utf-8")()
    try:
        for position in range(0, len(data), CHUNK_BYTES):
            decoder.decode(bytes(data[position:position + CHUNK_BYTES]))
        decoder.decode(b"", final=True)
    except UnicodeDecodeError:
        return False
    return True


def iter_line_chunks(data, start: int):
    """Per chunk of the file, the list of its lines as (byte offset, bytes), without their terminators."""
    size, position, carry = len(data), start, b""
    while position < size:
        chunk = bytes(data[position:position + CHUNK_BYTES])
        buffer, base = carry + chunk, position - len(carry)
        position += len(chunk)
        lines = [(base + match.start(), match.group()) for match in _LINE.finditer(buffer)]
        carry = b""
        if position < size and lines and buffer[-1:] not in (b"\r", b"\n"):
            carry = lines.pop()[1]                           # the chunk ends inside this line
        yield lines


def _integer(value: str | None) -> int | None:
    return int(value) if value and len(value) <= 9 and value.isascii() and value.isdigit() else None


def _number(value: str | None) -> Decimal | None:
    """A DECIMAL(18,4) value; None if the text is not one."""
    if not value:
        return None
    try:
        number = Decimal(value)
        if not number.is_finite() or abs(number) >= 10**14 or number != number.quantize(_FOUR_DECIMALS):
            return None
    except InvalidOperation:
        return None
    return number


def _field(e: list, number: int):
    """Field number of the segment, None if absent or empty."""
    try:
        return e[number] or None
    except IndexError:
        return None


def parse_hl7(data, file_id: str, tenant: str, s3: dict, ingest_run_id: str, ingested_at: datetime, sink) -> None:
    """Parse one HL7 file (bytes as received, or text) into sink (a parser.TableRows)."""
    if isinstance(data, str):
        data = data.encode("utf-8")
    start = _start(data)
    encoding = "ascii" if s3.get("character_encoding") == "ascii" else "utf-8" if _is_utf8(data) else "latin-1"
    decode_as = "latin-1" if encoding == "latin-1" else "utf-8"
    add = sink.add
    add_segment = add["hl7.segment"]
    add_typed = {"PID": add["hl7.patient"], "PV1": add["hl7.patient_visit"], "DG1": add["hl7.diagnosis"],
                 "FT1": add["hl7.charge"], "IN1": add["hl7.insurance"], "GT1": add["hl7.guarantor"],
                 "BLG": add["hl7.billing"]}
    typed_uid = {"PID": "patient_uid", "PV1": "patient_visit_uid", "DG1": "diagnosis_uid", "FT1": "charge_uid",
                 "IN1": "insurance_uid", "GT1": "guarantor_uid", "BLG": "billing_uid"}
    batch = message = None
    separator = component = repetition = None
    first_segment_end = 0
    messages = batches = seg_ord = 0
    has_fhs = has_bhs = has_bts = has_fts = False
    warnings: list[str] = []

    for lines in iter_line_chunks(data, start):
        for offset, raw in lines:
            if not raw.strip(_PADDING):
                continue
            text = raw.decode(decode_as)
            segment_id = text[:3]
            if seg_ord == 0:
                if segment_id not in HEADER_SEGMENTS or len(text) < 5:
                    raise ParseError("NOT_HL7", "not an HL7 file (no FHS, BHS or MSH)")
                separator = text[3]
                encoding_characters = text[4:].split(separator, 1)[0]
                if separator.isalnum() or not encoding_characters or separator in encoding_characters:
                    raise ParseError("HL7_DELIMITERS", "HL7 delimiters are not usable")
                component = encoding_characters[0]
                repetition = encoding_characters[1] if len(encoding_characters) > 1 else "~"
                first_segment_end = offset + len(raw)
                batch = add["hl7.batch"](batch_uid=f"{file_id}:batch", file_id=file_id, field_separator=separator,
                                         encoding_characters=encoding_characters, line_terminator="",
                                         message_count=0)
            elif seg_ord == 1:
                batch["line_terminator"] = bytes(data[first_segment_end:offset]).decode("latin-1")
            if len(text) < 4 or text[3] != separator or not _SEGMENT_ID.fullmatch(segment_id):
                raise ParseError("MALFORMED_SEGMENT", "a line is not an HL7 segment")
            e = text.split(separator)                        # e[n] is field n ...
            if segment_id in HEADER_SEGMENTS:
                e.insert(1, separator)                       # ... in a header segment too: field 1 is the separator

            if segment_id == "MSH":
                if message is not None:
                    message["seg_ord_end"] = seg_ord - 1
                messages += 1
                message_type = (_field(e, 9) or "").split(component)
                message = add["hl7.message"](
                    message_uid=f"{file_id}:{seg_ord}", file_id=file_id, seg_ord=seg_ord, seg_ord_end=seg_ord,
                    message_ord=messages, msh_03_sending_application=_field(e, 3),
                    msh_04_sending_facility=_field(e, 4), msh_05_receiving_application=_field(e, 5),
                    msh_06_receiving_facility=_field(e, 6), msh_07_message_at=_date_time(_field(e, 7)),
                    msh_09_1_message_code=message_type[0] or None,
                    msh_09_2_trigger_event=(message_type[1] or None) if len(message_type) > 1 else None,
                    msh_10_control_id=_field(e, 10), msh_11_processing_id=_field(e, 11),
                    msh_12_version=_field(e, 12), segment_count=0)
            elif segment_id in ("FHS", "BHS", "BTS", "FTS"):
                if message is not None:
                    message["seg_ord_end"] = seg_ord - 1
                    message = None
                if segment_id == "FHS":
                    if has_fhs:
                        warnings.append(f"more than one FHS: segment {seg_ord}")
                    else:
                        batch.update(fhs_seg_ord=seg_ord, fhs_06_receiving_facility=_field(e, 6),
                                     fhs_07_file_created_at=_date_time(_field(e, 7)))
                    has_fhs, has_fts = True, False
                elif segment_id == "BHS":
                    batches += 1
                    if has_bhs:
                        warnings.append(f"more than one batch: BHS at segment {seg_ord}")
                    else:
                        batch.update(bhs_seg_ord=seg_ord, bhs_07_batch_created_at=_date_time(_field(e, 7)))
                    has_bhs, has_bts = True, False
                elif segment_id == "BTS":
                    batch.update(bts_seg_ord=seg_ord, bts_01_message_count=_integer(_field(e, 1)))
                    has_bts = True
                else:
                    batch.update(fts_seg_ord=seg_ord, fts_01_batch_count=_integer(_field(e, 1)))
                    has_fts = True
            elif message is None:
                raise ParseError("SEGMENT_OUTSIDE_TRANSACTION", "segment outside a message")
            else:
                uid, message_uid = f"{file_id}:{seg_ord}", message["message_uid"]
                if segment_id == "FT1":
                    codes, locations = _field(e, 7), _field(e, 16)
                    add_typed["FT1"](
                        charge_uid=uid, message_uid=message_uid, file_id=file_id, seg_ord=seg_ord,
                        ft1_01_set_id=_integer(_field(e, 1)), ft1_04_transaction_at=_date_time(_field(e, 4)),
                        ft1_06_transaction_type=_field(e, 6),
                        ft1_07_transaction_codes=codes.split(repetition) if codes else None,
                        ft1_08_description=_field(e, 8), ft1_10_quantity=_number(_field(e, 10)),
                        ft1_12_amount_unit=_field(e, 12),
                        ft1_16_assigned_locations=locations.split(repetition) if locations else None)
                elif segment_id == "DG1":
                    code = (_field(e, 3) or "").split(repetition)[0].split(component) + ["", ""]
                    add_typed["DG1"](
                        diagnosis_uid=uid, message_uid=message_uid, file_id=file_id, seg_ord=seg_ord,
                        dg1_01_set_id=_integer(_field(e, 1)), dg1_02_coding_method=_field(e, 2),
                        dg1_03_diagnosis=_field(e, 3), dg1_03_1_code=code[0] or None, dg1_03_2_text=code[1] or None,
                        dg1_03_3_coding_system=code[2] or None, dg1_04_description=_field(e, 4),
                        dg1_05_diagnosis_date_time=_field(e, 5), dg1_06_diagnosis_type=_field(e, 6),
                        dg1_15_priority=_field(e, 15), dg1_16_clinician=_field(e, 16))
                elif segment_id == "PID":
                    add_typed["PID"](
                        patient_uid=uid, message_uid=message_uid, file_id=file_id, seg_ord=seg_ord,
                        pid_01_set_id=_integer(_field(e, 1)), pid_02_patient_id_external=_field(e, 2),
                        pid_03_patient_id=_field(e, 3), pid_04_alternate_patient_id=_field(e, 4),
                        pid_05_patient_name=_field(e, 5), pid_07_birth_date=_field(e, 7), pid_08_sex=_field(e, 8),
                        pid_11_address=_field(e, 11), pid_13_phone=_field(e, 13))
                elif segment_id == "PV1":
                    attending = (_field(e, 7) or "").split(repetition)[0].split(component) + ["", ""]
                    referring = (_field(e, 8) or "").split(repetition)[0].split(component) + ["", ""]
                    add_typed["PV1"](
                        patient_visit_uid=uid, message_uid=message_uid, file_id=file_id, seg_ord=seg_ord,
                        pv1_01_set_id=_integer(_field(e, 1)), pv1_02_patient_class=_field(e, 2),
                        pv1_03_assigned_location=_field(e, 3), pv1_07_attending_doctor=_field(e, 7),
                        pv1_07_1_attending_doctor_id=attending[0] or None,
                        pv1_07_2_attending_doctor_last_name=attending[1] or None,
                        pv1_07_3_attending_doctor_first_name=attending[2] or None,
                        pv1_08_referring_doctor=_field(e, 8), pv1_08_1_referring_doctor_id=referring[0] or None,
                        pv1_08_2_referring_doctor_last_name=referring[1] or None,
                        pv1_08_3_referring_doctor_first_name=referring[2] or None)
                elif segment_id == "IN1":
                    add_typed["IN1"](
                        insurance_uid=uid, message_uid=message_uid, file_id=file_id, seg_ord=seg_ord,
                        in1_01_set_id=_integer(_field(e, 1)), in1_02_plan_id=_field(e, 2),
                        in1_03_company_id=_field(e, 3), in1_04_company_name=_field(e, 4),
                        in1_05_company_address=_field(e, 5), in1_07_company_phone=_field(e, 7),
                        in1_08_group_number=_field(e, 8), in1_12_plan_effective_date=_field(e, 12),
                        in1_15_plan_type=_field(e, 15), in1_16_insured_name=_field(e, 16),
                        in1_17_insured_relationship=_field(e, 17), in1_18_insured_birth_date=_field(e, 18),
                        in1_19_insured_address=_field(e, 19), in1_22_cob_priority=_field(e, 22),
                        in1_31_agreement_type=_field(e, 31), in1_32_billing_status=_field(e, 32),
                        in1_36_policy_number=_field(e, 36), in1_42_insured_employment_status=_field(e, 42),
                        in1_43_insured_sex=_field(e, 43), in1_44_insured_employer_address=_field(e, 44),
                        in1_47_coverage_type=_field(e, 47), in1_49_insured_id_number=_field(e, 49))
                elif segment_id == "GT1":
                    add_typed["GT1"](
                        guarantor_uid=uid, message_uid=message_uid, file_id=file_id, seg_ord=seg_ord,
                        gt1_01_set_id=_integer(_field(e, 1)), gt1_02_guarantor_number=_field(e, 2),
                        gt1_03_guarantor_name=_field(e, 3), gt1_05_address=_field(e, 5),
                        gt1_06_phone_home=_field(e, 6), gt1_07_phone_business=_field(e, 7),
                        gt1_08_birth_date=_field(e, 8), gt1_09_sex=_field(e, 9),
                        gt1_10_guarantor_type=_field(e, 10), gt1_11_relationship=_field(e, 11),
                        gt1_20_employment_status=_field(e, 20))
                elif segment_id == "BLG":
                    when = (_field(e, 1) or "").split(repetition)[0].split(component) + [""]
                    add_typed["BLG"](
                        billing_uid=uid, message_uid=message_uid, file_id=file_id, seg_ord=seg_ord,
                        blg_01_1_when_to_charge=when[0] or None, blg_01_2_charge_at=_date_time(when[1] or None),
                        blg_02_charge_type=_field(e, 2), blg_03_account_id=_field(e, 3))
            if message is not None:
                message["segment_count"] += 1
            add_segment(file_id=file_id, seg_ord=seg_ord, message_uid=message["message_uid"] if message else None,
                        seg_ord_in_message=message["segment_count"] if message else None, segment_id=segment_id,
                        fields=e[1:], byte_offset=offset, byte_length=len(raw))
            seg_ord += 1
        sink.after_chunk()

    if batch is None:
        raise ParseError("NOT_HL7", "not an HL7 file (no FHS, BHS or MSH)")
    if message is not None:
        message["seg_ord_end"] = seg_ord - 1
    if (has_fhs and not has_fts) or (has_bhs and not has_bts):
        raise ParseError("ENVELOPE_NOT_CLOSED", "file ends inside a batch (missing BTS/FTS)")
    if not messages:
        raise ParseError("NO_TRANSACTION_SETS", "no messages")
    if seg_ord == 1:                                         # one segment: whatever follows it is its terminator
        batch["line_terminator"] = bytes(data[first_segment_end:len(data)]).decode("latin-1")
    counted = batch["bts_01_message_count"]
    batch.update(message_count=messages, count_check_ok=None if counted is None else counted == messages)
    if counted is not None and counted != messages:
        warnings.append(f"BTS-1 is {counted}, the file has {messages} messages")
    add["edi.source_file"](file_id=file_id, tenant_code=tenant, file_kind=FILE_KIND, ingest_run_id=ingest_run_id,
                           ingested_at=ingested_at, parse_status="PARSED", parse_messages=warnings,
                           segment_count=seg_ord, interchange_count=batches, transaction_count=messages,
                           **{**s3, "character_encoding": encoding})
