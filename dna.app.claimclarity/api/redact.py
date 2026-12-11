from __future__ import annotations

import logging
import re
import traceback

_RULES: list[tuple[re.Pattern[str], str]] = [
    (re.compile(r"\"[^\"]*\"|'[^']*'|\u2018[^\u2019]*\u2019|\u201c[^\u201d]*\u201d|`[^`]*`"), "[text]"),
    (re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+"), "[email]"),
    (re.compile(r"\b\d{3}-\d{2}-\d{4}\b"), "[ssn]"),
    (re.compile(r"(?:\+?1[ .-]?)?(?:\(\d{3}\)\s?|\b\d{3}[ .-])\d{3}[ .-]\d{4}\b"), "[phone]"),
    (re.compile(r"\b(?:\d{1,2}/\d{1,2}/\d{2,4}|(?:19|20)\d{2}-\d{2}-\d{2})\b"), "[date]"),
    (re.compile(r"\b(?=[A-Za-z0-9]*\d)(?=[A-Za-z0-9]*[A-Za-z])[A-Za-z0-9]{8,}\b"), "[id]"),
    (re.compile(r"\b\d{6,}\b"), "[number]"),
]
MAX_LEN = 300


def redact(text: object, max_len: int = MAX_LEN) -> str:
    s = str(text)
    for rx, repl in _RULES:
        s = rx.sub(repl, s)
    return s if len(s) <= max_len else s[:max_len] + "\u2026"


def safe_exc(exc: BaseException) -> str:
    tb = traceback.extract_tb(exc.__traceback__)[-1:]
    where = f" at {tb[0].filename.rsplit('/', 1)[-1]}:{tb[0].lineno}" if tb else ""
    return f"{type(exc).__name__}{where}"


class PhiLogFilter(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        if isinstance(record.args, tuple) and record.args:
            record.args = tuple(a if isinstance(a, (int, float)) else redact(a, 2000) for a in record.args)
        else:
            try:
                msg = record.getMessage()
            except Exception:
                msg = str(record.msg)
            record.msg, record.args = redact(msg, 2000), ()
        if record.exc_info and record.exc_info[0] is not None:
            etype, _exc, tb = record.exc_info
            frames = "\n".join(f"  {f.filename.rsplit('/', 1)[-1]}:{f.lineno} in {f.name}"
                               for f in traceback.extract_tb(tb)[-12:])
            record.exc_text = f"{etype.__name__} (message redacted)\n{frames}"
            record.exc_info = None
        if record.stack_info:
            record.stack_info = None
        return True


_LOGGERS = ("", "claimclarity.api", "uvicorn", "uvicorn.error", "uvicorn.access", "fastapi", "starlette")
_FILTER = PhiLogFilter()


def _attach(lg: logging.Logger, flt: logging.Filter) -> None:
    if flt not in lg.filters:
        lg.addFilter(flt)
    for h in lg.handlers:
        if flt not in h.filters:
            h.addFilter(flt)


def install_log_redaction() -> None:
    for name in _LOGGERS:
        _attach(logging.getLogger(name), _FILTER)


def path_shape(path: object, static: frozenset[str] | set[str]) -> str:
    p = str(path)
    p, _, q = p.partition("?")
    segs = [s if (s == "" or s in static) else ":id" for s in p.split("/")]
    out = "/".join(segs)[:200]
    return out + ("?\u2026" if q else "")


def mask_client(client: object) -> str:
    c = str(client)
    if c.count(":") == 1 and c.count(".") == 3:
        c = c.rsplit(":", 1)[0]
    if re.fullmatch(r"\d{1,3}(\.\d{1,3}){3}", c):
        return ".".join(c.split(".")[:3]) + ".0"
    m = re.fullmatch(r"\[?([0-9A-Fa-f:]+)\]?(?::\d+)?", c)
    if m and ":" in m.group(1):
        return ":".join(m.group(1).split(":")[:3]) + "::"
    return "-"


class AccessLogFilter(logging.Filter):
    def __init__(self) -> None:
        super().__init__()
        self.static: set[str] = {"api"}

    def filter(self, record: logging.LogRecord) -> bool:
        a = record.args
        if isinstance(a, tuple) and len(a) == 5:
            client, method, path, version, status = a
            method = method if str(method).isalpha() and len(str(method)) <= 10 else "-"
            record.args = (mask_client(client), method, path_shape(path, self.static), version, status)
        elif record.name == "uvicorn.access":
            record.msg, record.args = "access (unparsed record dropped)", ()
        return True


ACCESS_FILTER = AccessLogFilter()


def install_access_log_redaction(routes) -> None:
    for r in routes:
        for seg in str(getattr(r, "path", "")).split("/"):
            if seg and "{" not in seg:
                ACCESS_FILTER.static.add(seg)
    _attach(logging.getLogger("uvicorn.access"), ACCESS_FILTER)


class OutboundUrlFilter(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        a = record.args
        if isinstance(a, tuple) and len(a) >= 2 and isinstance(record.msg, str) and record.msg.startswith("HTTP Request"):
            record.args = (a[0], outbound_shape(a[1]), *a[2:])
        return True


def outbound_shape(url: object) -> str:
    m = re.match(r"^([a-zA-Z][a-zA-Z0-9+.-]*://[^/?#]*)([^?#]*)", str(url))
    if not m:
        return ":url"
    return m.group(1) + path_shape(m.group(2) or "/", ACCESS_FILTER.static).split("?", 1)[0]


OUTBOUND_FILTER = OutboundUrlFilter()
OUTBOUND_REQUEST_LOGGERS = ("httpx", "httpx2", "httpcore")


def install_outbound_url_redaction() -> None:
    for name in OUTBOUND_REQUEST_LOGGERS:
        lg = logging.getLogger(name)
        if OUTBOUND_FILTER not in lg.filters:
            lg.addFilter(OUTBOUND_FILTER)
