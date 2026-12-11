"""The ingestion task's rejection reasons (errors.rejection_reason, parser.ParseError codes): a stable code, fixed
detail and envelope context, never text from the file. Synthetic envelopes; no AWS clients."""
from datetime import datetime

import pytest

from ingestion.task.errors import rejection_message, rejection_reason
from ingestion.task.parser import ParseError, parse_file

ISA = b"ISA*00*          *00*          *ZZ*SENDER         *ZZ*RECEIVER       *260701*1200*^*00501*000000001*0*P*:~"


def rejection_of(body: bytes) -> dict:
    with pytest.raises(ParseError) as raised:
        parse_file(body, "file", "SYNTHETIC", {}, "run", datetime(2026, 7, 1))
    return rejection_reason(raised.value)


def test_a_claim_status_file_names_its_transaction_and_version():
    body = ISA + b"GS*HR*SENDER*RECEIVER*20260701*1200*1*X*005010X212~ST*276*0001*005010X212~"
    reason = rejection_of(body)
    assert reason["reason"] == "UNSUPPORTED_TRANSACTION"
    assert reason["context"] == {"st01": "276", "st03": "005010X212", "gs08": "005010X212"}
    message = rejection_message("parse", reason)
    assert message.startswith("parse: UNSUPPORTED_TRANSACTION (st01=276, st03=005010X212, gs08=005010X212): task ")
    assert message.endswith("]") and "ParseError at parser.py:" in message


def test_a_pipe_delimited_file_is_not_x12_and_shows_its_first_characters():
    reason = rejection_of(b"FHS|^~\\&|SYNTHETIC|SENDER\rPID|1||SYNTHETIC^PATIENT\r")
    assert (reason["reason"], reason["context"]) == ("NOT_X12", {"first_bytes": "FHS|"})


def test_free_text_and_odd_context_values_stay_out():
    unexpected = rejection_reason(ValueError("synthetic value SYNTHETIC^PATIENT"))
    assert (unexpected["reason"], unexpected["detail"], unexpected["context"]) == ("UNCLASSIFIED", None, {})
    assert "SYNTHETIC" not in rejection_message("stage", unexpected)
    odd = rejection_reason(ParseError("SEGMENT_OUTSIDE_TRANSACTION", "segment outside a transaction set",
                                      segment="SYNTHETIC NAME"))
    assert odd["context"] == {"segment": "?"}
