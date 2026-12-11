"""The parsers' error, and errors described for logs and edi.source_file without their messages, which may hold EDI
values."""
import re
import traceback
from pathlib import Path

# The shape each ParseError context value must have to be shown; anything else (a malformed envelope can hold any
# text) is replaced by "?". None of these identify a patient.
SAFE_CONTEXT_VALUE = {"st01": r"[0-9A-Z,]{1,20}", "st03": r"[0-9A-Z]{1,12}", "gs08": r"[0-9A-Z]{1,12}",
                      "segment": r"[A-Z][A-Z0-9]{1,2}", "elements": r"\d{1,3}", "error_type": r"\w{1,40}",
                      "first_bytes": r"[ -~]{0,4}"}
UNCLASSIFIED = "UNCLASSIFIED"                     # an error that is not a ParseError: only its location is known


class ParseError(ValueError):
    """A file the task cannot load. reason is a stable code and the message fixed text, both free of EDI values;
    context holds only envelope facts that identify no patient (ST01, ST03, GS08, a segment id or element count,
    the file's first characters). rejection_reason describes it for logs and edi.source_file."""

    def __init__(self, reason: str, message: str, **context):
        super().__init__(message)
        self.reason, self.context = reason, context


def error_location(error: BaseException) -> str:
    """Each chained error's type and innermost frame: no message, which may hold EDI values."""
    described, seen = [], set()
    while error is not None and id(error) not in seen:
        seen.add(id(error))
        frames = traceback.extract_tb(error.__traceback__)
        described.append(type(error).__name__ + (f" at {Path(frames[-1].filename).name}:{frames[-1].lineno}"
                                                 if frames else ""))
        error = error.__cause__ or error.__context__
    return " <- ".join(described)


def rejection_reason(error: BaseException) -> dict:
    """{reason, detail, context, location} of a rejected file. A ParseError's reason code and fixed message are free of
    EDI values, and so is its context once each value has its expected shape. Any other error gives only its type and
    location: its message may quote file contents."""
    if not isinstance(error, ParseError):
        return {"reason": UNCLASSIFIED, "detail": None, "context": {}, "location": error_location(error)}
    context = {key: str(value) if value is not None and re.fullmatch(SAFE_CONTEXT_VALUE[key], str(value)) else "?"
               for key, value in error.context.items()}
    return {"reason": error.reason, "detail": str(error), "context": context, "location": error_location(error)}


def rejection_message(stage: str, reason: dict) -> str:
    """The edi.source_file.parse_messages entry of a rejected file, e.g.
    "parse: UNSUPPORTED_TRANSACTION (st01=276, st03=005010X212, gs08=005010X212): task supports only ...
    [ParseError at parser.py:281]". Its text up to the second ": " groups rejections."""
    context = ", ".join(f"{key}={value}" for key, value in reason["context"].items())
    return (f"{stage}: {reason['reason']}" + (f" ({context})" if context else "")
            + (f": {reason['detail']}" if reason["detail"] else "") + f" [{reason['location']}]")
