"""835/837P parser for the live LABCORP silver schema (schema/01_lossless_edi_schema.sql). With accept_277 it also
parses 277 X214 acknowledgments and X212 status responses into the a277.* tables (schema/02_a277_schema.sql). With
accept_hl7 a file that starts with an HL7 header segment goes to parser_hl7 (the hl7.* tables, schema/03_hl7_schema.sql).

Its rows fill only the tables of that schema. Segments without a dedicated table there (QTY, NTE, K3, the 2410
LIN/CTP drug loop, the 835 2000 LX/TS2/TS3 header) go to edi.misc_segment, as in the live silver;
r835.claim_payment.header_number_uid names the misc_uid of its LX. payment_uid is <txn_uid>/pay, as live."""
from __future__ import annotations

from decimal import Decimal, InvalidOperation
from datetime import datetime
from functools import lru_cache
from .errors import ParseError
from .parser_hl7 import looks_like_hl7, parse_hl7
from .schema import schemas

PARSER_VERSION = "labcorp-task-4"

TABLES = [t for t in schemas() if t not in ("edi.ingest_run", "edi.source_uri")]   # what parse_file writes
SEGMENT_FIELDS = tuple(schemas()["edi.segment"].names)
TEXT_CHUNK_CHARS = 1 << 20
LOOP_837_NM1 = {"41": "1000A", "40": "1000B", "85": "2010AA", "87": "2010AB", "PE": "2010AC",
                "IL": "2010BA", "PR": "2010BB", "QC": "2010CA", "DN": "2310A", "P3": "2310A",
                "82": "2310B", "77": "2310C", "DQ": "2310D", "PW": "2310E", "45": "2310F"}


TABLE_COLUMNS = {t: schemas()[t].names for t in TABLES}


def _row_adder(columns: list[str], rows: list):
    """add(**values) -> a new row dict holding every column in DDL order (None unless given), appended to rows.
    An unknown column is a TypeError."""
    source = (f"def add(*, {', '.join(c + '=None' for c in columns)}):\n"
              f"    r = {{{', '.join(f'{c!r}: {c}' for c in columns)}}}\n"
              f"    append(r)\n"
              f"    return r\n")
    namespace = {"append": rows.append}
    exec(source, namespace)                                   # noqa: S102 - code generated from DDL column names
    return namespace["add"]


class TableRows:
    """Where the parser puts rows: rows[table] is a list of row dicts (tuples for edi.segment) and add[table](...)
    makes one. after_chunk is called after each chunk of text; a streaming sink flushes there (see module doc)."""

    def __init__(self):
        self.rows = {t: [] for t in TABLES}
        self.add = {t: _row_adder(TABLE_COLUMNS[t], self.rows[t]) for t in TABLES if t != "edi.segment"}

    def after_chunk(self):
        pass


@lru_cache(maxsize=1 << 16)                                   # distinct dates in a batch: service dates, birth dates
def _d8(v):
    try:
        return datetime.strptime(v[:8], "%Y%m%d").date()
    except (ValueError, TypeError):
        return None


def _num(v):
    if v in (None, ""):
        return None
    try:
        result = Decimal(v)
        if not result.is_finite():
            raise ParseError("INVALID_DECIMAL", "non-finite decimal")
        return result
    except InvalidOperation as error:
        raise ParseError("INVALID_DECIMAL", "invalid decimal") from error


def _el(e: list, i: int):
    """Element i, None if absent or empty."""
    try:
        return e[i] or None
    except IndexError:
        return None


_BOM = b"\xef\xbb\xbf"
_LEADING_NOISE = " \t\r\n"           # before ISA (after a BOM)
_TRAILING_NOISE = " \t\r\n\x00"      # after IEA: space / NUL padding of fixed-block transfers


def _received_text(data: str | bytes):
    """Delivery noise that is not part of the interchange: a UTF-8 BOM or whitespace before ISA, 80-column line
    wrapping (CR/LF inside segments), and space / NUL padding after IEA.

    Returns (the first 106 or more characters with the noise removed, the offset of ISA in data, whether CR/LF
    inside segments are noise, an iterator over data from ISA up to the trailing padding in chunks of text).
    Bytes are read as Latin-1: one character per byte, so character positions are byte offsets. Some senders use a
    non-ASCII delimiter such as 0xBA as ISA16."""
    is_bytes = not isinstance(data, str)
    if is_bytes:
        start = len(_BOM) if data.startswith(_BOM) else 0
        leading, trailing = set(_LEADING_NOISE.encode()), set(_TRAILING_NOISE.encode())
    else:
        start, leading, trailing = 0, set("\ufeff" + _LEADING_NOISE), set(_TRAILING_NOISE)
    end = len(data)
    while start < end and data[start] in leading:
        start += 1
    while end > start and data[end - 1] in trailing:
        end -= 1

    def text(a, b):
        return data[a:b].decode("latin-1") if is_bytes else data[a:b]

    lstripped_head = text(start, start + 106)
    remove_newlines = "\n" in lstripped_head or "\r" in lstripped_head or (
        len(lstripped_head) >= 106 and lstripped_head[105] not in "\r\n")

    def normalized(a, b):
        t = text(a, b)
        return t.replace("\r", "").replace("\n", "") if remove_newlines else t

    head, width = normalized(start, min(start + 4096, end)), 8192
    while len(head) < 106 and start + width // 2 < end:       # only many CR/LF can leave the first 4 KB short
        head, width = normalized(start, min(start + width, end)), width * 2
    return head, start, remove_newlines, (text(a, min(a + TEXT_CHUNK_CHARS, end))
                                          for a in range(start, end, TEXT_CHUNK_CHARS))


def iter_segment_chunks(data: str | bytes):
    """Yields the delimiters (element, component, repetition, terminator) first, then, per chunk of text, the list
    of its segments as (byte_offset, byte_length, elements, text): where the segment is in data, and its text
    without delivery noise (CR/LF of line wrapping removed). The terminator is never CR/LF when CR/LF are noise."""
    head, start, remove_newlines, chunks = _received_text(data)
    if not head.startswith("ISA"):
        raise ParseError("NOT_X12", "not an X12 interchange (no ISA)", first_bytes=head[:4])
    if len(head) < 106:
        raise ParseError("ISA_TRUNCATED", "ISA segment shorter than 106 characters")
    el, rep, comp, term = head[3], head[82], head[104], head[105]
    if len({el, comp, term}) != 3:
        raise ParseError("ISA_DELIMITERS_NOT_DISTINCT", "ISA delimiters are not distinct")
    yield el, comp, rep, term
    # Spaces inside the final element are data, not transport padding.
    strip_chars = "\r\n\x00"
    pos, carry, last = start, "", False
    chunks = iter(chunks)
    while not last:
        chunk = next(chunks, None)
        last = chunk is None
        pieces = (carry + chunk if not last else carry).split(term)
        carry = "" if last else pieces.pop()
        out = []
        for piece in pieces:
            span = piece.strip(strip_chars)
            if span.strip():
                seg = span.replace("\r", "").replace("\n", "") if remove_newlines and (
                    "\n" in span or "\r" in span) else span
                lead = len(piece) - len(piece.lstrip(strip_chars)) if piece[0] in strip_chars else 0
                out.append((pos + lead, len(span), seg.split(el), seg))
            pos += len(piece) + 1
        yield out


def _proc(composite, comp) -> list:
    parts = (composite or "").split(comp) + [None] * 8
    return [p or None for p in parts[:8]]


_ENVELOPE_SEGMENTS = frozenset(("ISA", "IEA", "GS", "GE", "ST", "SE"))


class _State:
    def __init__(self):
        self.ic = self.gp = self.tx = self.kind = self.loop = None
        self.ic_row = self.gp_row = self.tx_row = None
        self.hl20 = self.hl22 = self.hl23 = self.hl = None
        self.claim = self.line = self.other_payer = self.svd = None
        self.pay = self.clp = self.svc = None
        self.ent = self.header = self.drug = None
        self.warnings = []
        self.n_claim = self.n_clp = self.n_svc = self.n_hi = self.code_seq = self.cas_n = self.n_op = 0
        self.st_ord = 0
        self.hl_uid_by_hl01 = {}       # latest HL with each HL01 in the file: the HL02 parent lookup
        self.n_interchanges = self.n_transactions = 0
        self.txn_kinds = set()
        self.a277_source = self.a277_receiver = self.a277_provider = None   # the HLs above the current 277 claim
        self.a277_report = self.a277_line = None
        self.a277_hierarchy = {}       # HL01 -> (hl_uid, the loop path down to it) in the current 277
        self.a277_path = []


def parse_file(data: str | bytes, file_id: str, tenant: str, s3: dict, ingest_run_id: str, ingested_at: datetime,
               sink: TableRows | None = None, accept_277: bool = False, accept_hl7: bool = False) -> dict[str, list]:
    """Parse one raw file (the bytes as received, or text) into sink (a fresh TableRows by default) and return
    sink.rows. Raises ParseError if the file must be quarantined; a 277 is, unless accept_277, and an HL7 file,
    unless accept_hl7."""
    sink = sink if sink is not None else TableRows()
    try:
        if accept_hl7 and looks_like_hl7(data):
            parse_hl7(data, file_id, tenant, s3, ingest_run_id, ingested_at, sink)
        else:
            _parse(data, file_id, tenant, s3, ingest_run_id, ingested_at, sink, accept_277)
    except (ParseError, UnicodeDecodeError):
        raise
    except (IndexError, KeyError, ValueError, TypeError, AttributeError) as e:
        raise ParseError("MALFORMED_SEGMENT", "malformed segment", error_type=type(e).__name__) from e
    return sink.rows


def _parse(data, file_id, tenant, s3, ingest_run_id, ingested_at, sink: TableRows, accept_277: bool):
    chunks = iter_segment_chunks(data)
    el_sep, comp, rep, term = next(chunks)
    add, add_segment = sink.add, sink.rows["edi.segment"].append
    st = _State()
    so = 0
    for segments in chunks:
        for offset, length, e, raw in segments:
            sid = e[0].strip()
            envelope_width = {"ISA": (17,), "GS": (9,), "ST": (3, 4), "SE": (3,), "GE": (3,), "IEA": (3,)}
            if sid in envelope_width and len(e) not in envelope_width[sid]:
                raise ParseError("ENVELOPE_ELEMENT_COUNT", "invalid envelope element count", segment=sid, elements=len(e) - 1)
            u = f"{file_id}:{so}"
            interchange_uid, group_uid, txn_uid = st.ic, st.gp, st.tx
            if txn_uid is not None and sid not in _ENVELOPE_SEGMENTS:     # the common case first
                if st.kind == "837":
                    _seg_837(st, add, e, sid, so, u, file_id, comp)
                elif st.kind == "835":
                    _seg_835(st, add, e, sid, so, u, file_id, comp)
                elif st.kind == "277":
                    _seg_277(st, add, e, sid, so, u, file_id, comp)
                else:
                    raise ParseError("UNSUPPORTED_TRANSACTION", "unsupported transaction set", st01=st.kind)
            elif sid == "ISA":
                if st.ic is not None:
                    raise ParseError("ENVELOPE_OUT_OF_ORDER", "nested ISA")
                if len(e) != 17:
                    raise ParseError("ENVELOPE_ELEMENT_COUNT", "invalid envelope element count", segment="ISA", elements=len(e) - 1)
                # Concatenated interchanges can use different component/repetition
                # separators even when the file's element/segment delimiters match.
                comp, rep = e[16], e[11]
                if len(comp) != 1 or len({el_sep, comp, term}) != 3:
                    raise ParseError("ISA_DELIMITERS_NOT_DISTINCT", "ISA delimiters are not distinct")
                st.ic = interchange_uid = u
                st.n_interchanges += 1
                st.ic_row = add["edi.interchange"](
                    interchange_uid=u, file_id=file_id, seg_ord=so, element_separator=el_sep, component_separator=comp,
                    repetition_separator=rep, segment_terminator=term, isa01_auth_qual=e[1], isa02_auth_info=e[2],
                    isa03_sec_qual=e[3], isa04_sec_info=e[4], isa05_sender_qual=e[5], isa06_sender_id=e[6],
                    isa07_receiver_qual=e[7], isa08_receiver_id=e[8], isa09_date=e[9], isa10_time=e[10],
                    isa12_version=e[12], isa13_control_number=e[13], isa14_ack_requested=e[14],
                    isa15_usage_indicator=e[15], interchange_datetime=datetime.strptime(e[9] + e[10], "%y%m%d%H%M"))
                suffix = data[offset + length + 1:offset + length + 3]
                if not isinstance(suffix, str):
                    suffix = suffix.decode("latin-1")
                st.ic_row["segment_terminator"] = term + (
                    "\r\n" if suffix.startswith("\r\n") else suffix[:1] if suffix[:1] in ("\r", "\n") else "")
            elif sid == "IEA":
                if st.ic is None or st.gp is not None:
                    raise ParseError("ENVELOPE_OUT_OF_ORDER", "IEA without ISA, or functional group not closed")
                if e[2] != st.ic_row["isa13_control_number"]:
                    raise ParseError("CONTROL_NUMBER_MISMATCH", "IEA02 does not match ISA13")
                st.ic_row.update(iea01_group_count=int(e[1]), iea02_control_number=e[2], iea_seg_ord=so)
                st.ic = None
            elif sid == "GS":
                if st.ic is None or st.gp is not None:
                    raise ParseError("ENVELOPE_OUT_OF_ORDER", "GS outside interchange or nested")
                st.gp = u
                st.gp_row = add["edi.functional_group"](
                    group_uid=u, interchange_uid=st.ic, file_id=file_id, seg_ord=so, gs01_functional_id=e[1],
                    gs02_sender_code=e[2], gs03_receiver_code=e[3], gs04_date=e[4], gs05_time=e[5],
                    gs06_control_number=e[6], gs07_agency=e[7], gs08_version=e[8])
            elif sid == "GE":
                if st.gp is None or st.tx is not None:
                    raise ParseError("ENVELOPE_OUT_OF_ORDER", "GE without GS, or transaction set not closed")
                if e[2] != st.gp_row["gs06_control_number"]:
                    raise ParseError("CONTROL_NUMBER_MISMATCH", "GE02 does not match GS06")
                st.gp_row.update(ge01_txn_count=int(e[1]), ge02_control_number=e[2], ge_seg_ord=so)
                st.gp = None
            elif sid == "ST":
                if st.gp is None or st.tx is not None:
                    raise ParseError("ENVELOPE_OUT_OF_ORDER", "ST outside group or nested")
                st.tx, st.kind, st.st_ord, st.loop = u, e[1], so, "HEADER"
                txn_uid = u
                st.tx_row = add["edi.transaction_set"](
                    txn_uid=u, group_uid=st.gp, file_id=file_id, seg_ord=so, seg_ord_end=so, txn_type=e[1], st01=e[1],
                    st02_control_number=e[2], st03_impl_convention=_el(e, 3))
                expected = {"835": {"005010X221A1", "005010X221"}, "837": {"005010X222A1"}}
                if accept_277:
                    expected["277"] = {"005010X212", "005010X214"}
                implementation = _el(e, 3) or st.gp_row["gs08_version"]
                if st.kind not in expected or implementation not in expected[st.kind]:
                    raise ParseError("UNSUPPORTED_TRANSACTION", "task supports only 835 X221A1/X221 and 837P X222A1"
                                     + (", and 277 X212/X214" if accept_277 else ""),
                                     st01=st.kind, st03=_el(e, 3), gs08=st.gp_row["gs08_version"])
                if st.gp_row["gs08_version"] != implementation:
                    raise ParseError("VERSION_MISMATCH", "ST03 and GS08 disagree", st03=implementation,
                                     gs08=st.gp_row["gs08_version"])
                if st.kind == "277":                          # the a277 rows carry it; ST03 may have been empty
                    st.tx_row["st03_impl_convention"] = implementation
                st.a277_source = st.a277_receiver = st.a277_provider = st.a277_report = st.a277_line = None
                st.a277_hierarchy, st.a277_path = {}, []
                st.hl_uid_by_hl01 = {}
                st.header = st.drug = None
                st.n_transactions += 1
                st.txn_kinds.add(e[1])
                st.hl20 = st.hl22 = st.hl23 = st.hl = st.claim = st.line = st.other_payer = st.svd = None
                st.clp = st.svc = st.ent = None
                st.n_claim = st.n_clp = 0
                st.pay = add["r835.payment"](payment_uid=u + "/pay", txn_uid=u, file_id=file_id, seg_ord=so) \
                    if e[1] == "835" else None
            elif sid == "SE":
                if st.tx is None:
                    raise ParseError("ENVELOPE_OUT_OF_ORDER", "SE without ST")
                if e[2] != st.tx_row["st02_control_number"]:
                    raise ParseError("CONTROL_NUMBER_MISMATCH", "SE02 does not match ST02")
                for obj in (st.line, st.claim, st.svc, st.clp, st.a277_line, st.a277_report):
                    if obj is not None:
                        obj["seg_ord_end"] = so - 1
                st.a277_report = st.a277_line = None
                st.tx_row.update(seg_ord_end=so, se01_segment_count=int(e[1]), se02_control_number=e[2],
                                 count_check_ok=int(e[1]) == so - st.st_ord + 1)
                if not st.tx_row["count_check_ok"]:
                    st.warnings.append(f"SE01 count mismatch at segment {so}")
                st.tx = st.kind = st.loop = None
            else:
                raise ParseError("SEGMENT_OUTSIDE_TRANSACTION", "segment outside a transaction set", segment=sid)
            if sid == "GS":
                group_uid = st.gp
            loop, instance, path = _segment_location(st, sid, txn_uid)
            add_segment((file_id, so, interchange_uid, group_uid, txn_uid,
                         so - st.st_ord + 1 if txn_uid else None, sid, loop, path, instance, offset, length))
            if txn_uid and sid not in ("ST", "SE"):
                _preserve_extensions(st, sink, e, sid, so, u, file_id)

            so += 1
        sink.after_chunk()
    if st.ic is not None or st.gp is not None or st.tx is not None:
        raise ParseError("ENVELOPE_NOT_CLOSED", "file ends inside an envelope (missing SE/GE/IEA)")
    if not st.n_transactions:
        raise ParseError("NO_TRANSACTION_SETS", "no transaction sets")
    kinds = st.txn_kinds
    if len(kinds) != 1:
        raise ParseError("MIXED_TRANSACTIONS", "mixed transaction families in one object", st01=",".join(sorted(kinds)))
    add["edi.source_file"](file_id=file_id, tenant_code=tenant,
                           file_kind="837P" if kinds == {"837"} else next(iter(kinds)),   # '835' | '277'
                           ingest_run_id=ingest_run_id, ingested_at=ingested_at, parse_status="PARSED",
                           parse_messages=st.warnings,
                           segment_count=so, interchange_count=st.n_interchanges,
                           transaction_count=st.n_transactions, **s3)


# --- shared children --------------------------------------------------------------------------------
def _entity(st, add, e, so, u, file_id, owner, owner_table, loop, sid):
    r = add["edi.entity"](entity_uid=u, txn_uid=st.tx, owner_uid=owner, owner_table=owner_table, file_id=file_id,
            seg_ord=so, loop_id=loop, segment_id=sid, entity_id_code=e[1])
    if sid == "NM1":
        r.update(entity_type=_el(e, 2), name_last_or_org=_el(e, 3), name_first=_el(e, 4), name_middle=_el(e, 5),
                 name_prefix=_el(e, 6), name_suffix=_el(e, 7), id_qualifier=_el(e, 8), id_value=_el(e, 9),
                 nm110=_el(e, 10), nm111=_el(e, 11), nm112=_el(e, 12))
    else:
        r.update(name_last_or_org=_el(e, 2), id_qualifier=_el(e, 3), id_value=_el(e, 4))
    r["segment_ords"] = [so]                                  # NM1/N1 plus the N3/N4/DMG/PRV folded into it
    st.ent = r
    return r


def _child(st, add, e, sid, so, u, file_id, owner, owner_table) -> bool:
    """Segments that hang off the current entity or loop owner. Returns False if not handled."""
    ent, tx = st.ent, st.tx
    if sid in ("N2", "N3", "N4", "DMG", "PRV", "RDM") and ent:
        ent["segment_ords"].append(so)
    if sid == "N2" and ent:
        ent["n2_additional_name"] = _el(e, 1)
    elif sid == "RDM" and ent:
        ent["rdm_elements"] = e[1:]
    elif sid == "N3" and ent:
        ent.update(addr_line1=_el(e, 1), addr_line2=_el(e, 2))
    elif sid == "N4" and ent:
        ent.update(city=_el(e, 1), state=_el(e, 2), postal_code=_el(e, 3), country=_el(e, 4),
                   location_qualifier=_el(e, 5), location_id=_el(e, 6), country_subdivision=_el(e, 7))
    elif sid == "DMG" and ent:
        ent.update(dmg_format=_el(e, 1), dmg_birth_date=_d8(_el(e, 2)), dmg_gender=_el(e, 3))
    elif sid == "PRV" and ent:
        ent.update(prv_provider_code=_el(e, 1), prv_ref_qualifier=_el(e, 2), prv_taxonomy=_el(e, 3))
    elif sid == "REF":
        add["edi.reference"](ref_uid=u, txn_uid=tx, owner_uid=owner, owner_table=owner_table, file_id=file_id,
            seg_ord=so, loop_id=st.loop, qualifier=e[1], value=_el(e, 2), description=_el(e, 3), ref04_raw=_el(e, 4))
    elif sid in ("DTP", "DTM"):
        fmt, val = (e[2], e[3]) if sid == "DTP" else ("D8", e[2])
        start = _d8(val)
        end = _d8(val.split("-")[1]) if fmt == "RD8" and "-" in val else start
        add["edi.date_time"](dt_uid=u, txn_uid=tx, owner_uid=owner, owner_table=owner_table, file_id=file_id, seg_ord=so,
            loop_id=st.loop, segment_id=sid, qualifier=e[1], format_qualifier=fmt, raw_value=val, date_start=start,
            date_end=end, time_value=_el(e, 3) if sid == "DTM" else None)
    elif sid == "AMT":
        add["edi.amount"](amt_uid=u, txn_uid=tx, owner_uid=owner, owner_table=owner_table, file_id=file_id, seg_ord=so,
            loop_id=st.loop, qualifier=e[1], amount=_num(_el(e, 2)), raw_amount=_el(e, 2), credit_debit_flag=_el(e, 3))
    elif sid == "PER":
        add["edi.contact"](contact_uid=u, txn_uid=tx, owner_uid=owner, owner_table=owner_table, file_id=file_id,
            seg_ord=so, loop_id=st.loop, function_code=e[1], contact_name=_el(e, 2), comm1_qual=_el(e, 3),
            comm1_value=_el(e, 4), comm2_qual=_el(e, 5), comm2_value=_el(e, 6), comm3_qual=_el(e, 7),
            comm3_value=_el(e, 8))
    else:
        return False
    return True


def _cas(st, add, e, so, u, file_id, owner, owner_table, level):
    st.cas_n += 1
    for ti in range(6):
        reason = _el(e, 2 + ti * 3)
        if reason is None:
            continue
        amt, qty = _el(e, 3 + ti * 3), _el(e, 4 + ti * 3)
        add["edi.adjustment"](adj_uid=f"{u}:{ti + 1}", txn_uid=st.tx, txn_type=st.kind, owner_uid=owner,
            owner_table=owner_table, adj_level=level, file_id=file_id, seg_ord=so, loop_id=st.loop, cas_ordinal=st.cas_n,
            triplet_index=ti + 1, group_code=e[1], reason_code=reason, amount=_num(amt), quantity=_num(qty),
            raw_amount=amt, raw_quantity=qty)


def _misc(st, add, e, sid, so, u, file_id, owner, owner_table):
    return add["edi.misc_segment"](misc_uid=u, txn_uid=st.tx, owner_uid=owner, owner_table=owner_table, file_id=file_id,
        seg_ord=so, loop_id=st.loop, segment_id=sid, elements=e[1:])


def _close(obj, so):
    if obj is not None:
        obj["seg_ord_end"] = so - 1


def _segment_location(st, sid, txn_uid):
    """Identify the current loop instance without putting business keys in the spine."""
    if sid in ("ISA", "IEA"):
        return None, st.ic_row["interchange_uid"], None
    if sid in ("GS", "GE"):
        return None, st.gp_row["group_uid"], None
    if sid in ("ST", "SE"):
        return "HEADER", txn_uid, "HEADER"
    loop = st.loop or "HEADER"
    if st.ent and loop == st.ent["loop_id"]:
        instance = st.ent["entity_uid"]
    elif st.kind == "277":
        instance = st.a277_line or st.a277_report or st.hl
        instance = next(value for key, value in instance.items() if key.endswith("_uid")) if instance else txn_uid
    elif st.kind == "835":
        if loop == "SUMMARY":
            return loop, st.pay["payment_uid"], loop
        instance = (st.svc or st.clp or st.header or st.pay)
        instance = next(value for key, value in instance.items() if key.endswith("_uid"))
    else:
        instance = (st.drug if loop == "2410" else st.svd if loop == "2430" else
                    st.other_payer if loop.startswith(("2320", "2330")) else
                    st.line or st.claim or st.hl)
        instance = next((value for key, value in instance.items() if key.endswith("_uid")), txn_uid) \
            if instance else txn_uid
    ancestors = []
    if st.kind == "837":
        ancestors = [name for uid, name in ((st.hl20, "2000A"), (st.hl22, "2000B"), (st.hl23, "2000C"))
                     if uid]
        if st.claim:
            ancestors.append("2300")
        if st.line:
            ancestors.append("2400")
        elif st.other_payer:
            ancestors.append("2320")
    elif st.kind == "835":
        ancestors = (["2000"] if st.header else []) + (["2100"] if st.clp else []) + (["2110"] if st.svc else [])
    elif st.kind == "277" and st.hl:
        level = st.hl["loop_id"][-1]
        ancestors = (st.a277_path + (["2200" + level] if st.a277_report else [])
                     + (["2220" + level] if st.a277_line else []))
    if not ancestors or ancestors[-1] != loop:
        ancestors.append(loop)
    return loop, instance, "/".join(ancestors)


# A folded segment can recur and overwrite the same typed row. Keep its element
# list as well, so earlier occurrences remain recoverable by (file_id, seg_ord).
FOLDED_SEGMENTS = frozenset(("BHT", "SBR", "PAT", "SV1", "OI", "BPR", "TRN", "CUR", "PLB",
                             "N2", "N3", "N4", "DMG", "PRV", "RDM"))
TYPED_WIDTHS = {"NM1": 12, "N1": 4, "REF": 4, "DTP": 3, "DTM": 3, "AMT": 3,
                "PER": 8, "CAS": 19, "HL": 4,
                "CLM": 20, "HI": 12, "LX": 1, "LIN": 31, "SVD": 6, "CLP": 15,
                "MOA": 9, "MIA": 24, "SVC": 7, "LQ": 2, "PLB": 14}


def _preserve_extensions(st, sink, elements, sid, so, uid, file_id):
    misc = sink.rows["edi.misc_segment"]
    if misc and misc[-1]["seg_ord"] == so:
        return
    if st.kind == "277" and sid in ("TRN", "SVC", "STC"):     # their a277 rows keep every element (elements)
        return
    # CAS without a reason cannot produce a triplet; do not silently drop it.
    incomplete_cas = sid == "CAS" and (len(elements) < 4 or any(
        not _el(elements, position) and any(elements[position + 1:position + 3])
        for position in range(2, len(elements), 3)
    ))
    if sid in FOLDED_SEGMENTS or len(elements) - 1 > TYPED_WIDTHS.get(sid, 0) or incomplete_cas:
        # The transaction is a stable, typed fallback owner for overflow elements.
        _misc(st, sink.add, elements, sid, so, uid, file_id, st.tx, "edi.transaction_set")


# --- 277 (X214 claim acknowledgment, X212 claim status response) -------------------------------------
def _num_277(value):
    """A 277 amount or quantity; None if it is not a number (the row's elements keep the text as received)."""
    try:
        return _num(value)
    except ParseError:
        return None


def _seg_277(st, add, e, sid, so, u, file_id, comp):
    implementation = st.tx_row["st03_impl_convention"]
    is_ack = implementation == "005010X214"
    if sid == "BHT":
        if e[1] != ("0085" if is_ack else "0010"):
            raise ParseError("INVALID_HIERARCHY", "277 BHT structure does not match its implementation")
        st.tx_row.update(bht01_structure_code=e[1], bht02_purpose_code=e[2], bht03_reference_id=e[3],
                         bht04_date=_d8(e[4]), bht05_time=_el(e, 5), bht06_claim_or_encounter=_el(e, 6))
        return
    if sid == "HL":
        _close(st.a277_line, so)
        _close(st.a277_report, so)
        st.a277_line = st.a277_report = st.ent = None
        level = e[3]
        levels = {"20": "A", "21": "B", "19": "C", **({"PT": "D"} if is_ack else {"22": "D", "23": "E"})}
        if level not in levels or e[1] in st.a277_hierarchy:
            raise ParseError("INVALID_HIERARCHY", "invalid or repeated 277 hierarchy level")
        parent_uid, parent_path = st.a277_hierarchy.get(_el(e, 2), (None, []))   # an unresolved HL02 stays raw
        st.loop = "2000" + levels[level]
        st.hl = add["a277.hl"](hl_uid=u, txn_uid=st.tx, file_id=file_id, seg_ord=so,
            implementation=implementation, loop_id=st.loop, hl01_id=e[1], hl02_parent_id=_el(e, 2),
            hl03_level_code=level, hl04_child_code=_el(e, 4), parent_hl_uid=parent_uid)
        st.a277_path = parent_path + [st.loop]
        st.a277_hierarchy[e[1]] = (u, st.a277_path)
        if level == "20":
            st.a277_source, st.a277_receiver, st.a277_provider = u, None, None
        elif level == "21":
            st.a277_receiver, st.a277_provider = u, None
        elif level == "19":
            st.a277_provider = u
        return
    owner, owner_table = st.tx, "edi.transaction_set"
    if st.a277_line is not None:
        owner, owner_table = st.a277_line["line_report_uid"], "a277.service_line_report"
    elif st.a277_report is not None:
        owner, owner_table = st.a277_report["report_uid"], "a277.claim_report"
    elif st.hl is not None:
        owner, owner_table = st.hl["hl_uid"], "a277.hl"
    if sid == "NM1":
        if st.hl is None:
            raise ParseError("INVALID_HIERARCHY", "277 NM1 without HL")
        st.loop = "2100" + st.hl["loop_id"][-1]
        _entity(st, add, e, so, u, file_id, st.hl["hl_uid"], "a277.hl", st.loop, sid)
        return
    if sid == "TRN":
        if st.hl is None:
            raise ParseError("INVALID_HIERARCHY", "277 TRN without HL")
        fields = dict(trn01_trace_type=_el(e, 1), trn02_reference_id=_el(e, 2),
                      trn03_originator_id=_el(e, 3), trn04_supplemental_id=_el(e, 4))
        st.loop = "2200" + st.hl["loop_id"][-1]
        if st.hl["hl03_level_code"] in (("PT",) if is_ack else ("22", "23")):   # the claim levels
            _close(st.a277_line, so)
            _close(st.a277_report, so)
            st.a277_line = st.ent = None
            st.a277_report = add["a277.claim_report"](report_uid=u, txn_uid=st.tx, file_id=file_id,
                seg_ord=so, seg_ord_end=so, implementation=implementation,
                report_kind="acknowledgment" if is_ack else "status_response", hl_uid=st.hl["hl_uid"],
                source_hl_uid=st.a277_source, receiver_hl_uid=st.a277_receiver,
                provider_hl_uid=st.a277_provider, loop_id=st.loop, elements=e[1:], **fields)
        else:
            st.hl.update(fields)
            _misc(st, add, e, sid, so, u, file_id, st.hl["hl_uid"], "a277.hl")
        return
    if sid == "SVC":
        if st.a277_report is None:
            raise ParseError("INVALID_HIERARCHY", "277 SVC without claim report")
        _close(st.a277_line, so)
        st.loop = "2220" + st.hl["loop_id"][-1]
        st.ent = None
        p = _proc(_el(e, 1), comp)
        st.a277_line = add["a277.service_line_report"](line_report_uid=u,
            report_uid=st.a277_report["report_uid"], txn_uid=st.tx, file_id=file_id,
            seg_ord=so, seg_ord_end=so, svc01_raw=_el(e, 1), procedure_qualifier=p[0], procedure_code=p[1],
            modifiers=[v for v in p[2:6] if v], charge_amount=_num_277(_el(e, 2)),
            reported_paid_amount=_num_277(_el(e, 3)), revenue_code=_el(e, 4),
            reported_units=_num_277(_el(e, 5)), svc06_raw=_el(e, 6),
            original_units=_num_277(_el(e, 7)), elements=e[1:])
        return
    if sid == "STC":
        if st.hl is None:
            raise ParseError("INVALID_HIERARCHY", "277 STC without HL")
        st.loop = ("2220" if st.a277_line is not None else "2200") + st.hl["loop_id"][-1]
        if not _el(e, 1):
            raise ParseError("INVALID_HIERARCHY", "277 STC without status composite")
        report, line = st.a277_report, st.a277_line
        if report is not None and line is None and report["raw_reported_charge"] is None:
            report.update(reported_charge=_num_277(_el(e, 4)), raw_reported_charge=_el(e, 4))
        for position in (1, 10, 11):
            raw = _el(e, position)
            if raw is None:
                continue
            parts = raw.split(comp)
            if not 2 <= len(parts) <= 3:
                raise ParseError("INVALID_HIERARCHY", "277 STC composite needs category/status and optional entity")
            add["a277.status"](status_uid=f"{u}:{position}", txn_uid=st.tx, file_id=file_id, seg_ord=so,
                owner_uid=owner, owner_table=owner_table,
                status_level="line" if line else "claim" if report else "hierarchy",
                report_uid=report["report_uid"] if report else None,
                line_report_uid=line["line_report_uid"] if line else None,
                composite_position=position, raw_composite=raw, category_code=parts[0], status_code=parts[1],
                entity_code=parts[2] if len(parts) == 3 else None,
                status_effective_date=_d8(_el(e, 2)), raw_status_effective_date=_el(e, 2),
                action_code=_el(e, 3), charge_amount=_num_277(_el(e, 4)), elements=e[1:])
        return
    if not _child(st, add, e, sid, so, u, file_id, owner, owner_table):
        _misc(st, add, e, sid, so, u, file_id, owner, owner_table)


# --- 837P -----------------------------------------------------------------------------------------
def _seg_837(st, add, e, sid, so, u, file_id, comp):
    tx = st.tx
    if sid == "CUR" and st.hl is not None:
        st.hl.update(cur_entity_code=_el(e, 1), cur_currency=_el(e, 2))
        return
    if sid == "MOA" and st.other_payer is not None:
        st.other_payer["moa_elements"] = e[1:]
        return
    if sid == "LIN" and st.line is not None:                  # 2410 drug loop: LIN, CTP, REF*XZ owned by the line
        st.loop = "2410"
        st.drug = _misc(st, add, e, sid, so, u, file_id, st.line["line_uid"], "c837.service_line")
        return
    if sid == "BHT":
        st.tx_row.update(bht01_structure_code=e[1], bht02_purpose_code=e[2], bht03_reference_id=e[3],
                         bht04_date=_d8(e[4]), bht05_time=_el(e, 5), bht06_claim_or_encounter=_el(e, 6))
        return
    if sid == "HL":
        _close(st.line, so)
        _close(st.claim, so)
        st.line = st.claim = st.other_payer = st.svd = st.ent = st.drug = None
        level = e[3]
        if level not in ("20", "22", "23") or e[1] in st.hl_uid_by_hl01:
            raise ParseError("INVALID_HIERARCHY", "invalid or repeated 837 hierarchy")
        if _el(e, 2) and e[2] not in st.hl_uid_by_hl01:
            raise ParseError("INVALID_HIERARCHY", "HL parent does not exist")
        st.loop = {"20": "2000A", "22": "2000B", "23": "2000C"}.get(level, "2000")
        parent = st.hl_uid_by_hl01.get(_el(e, 2))
        st.hl_uid_by_hl01[e[1]] = u
        st.hl = add["c837.hl"](hl_uid=u, txn_uid=tx, file_id=file_id, seg_ord=so, loop_id=st.loop, hl01_id=e[1],
                    hl02_parent_id=_el(e, 2), hl03_level_code=level, hl04_child_code=_el(e, 4), parent_hl_uid=parent)
        if level == "20":
            st.hl20, st.hl22, st.hl23 = u, None, None
        elif level == "22":
            st.hl22, st.hl23 = u, None
        elif level == "23":
            st.hl23 = u
        return
    if sid == "SBR":
        st.drug = None
        f = dict(sbr01_payer_resp_seq=_el(e, 1), sbr02_relationship=_el(e, 2), sbr03_group_number=_el(e, 3),
                 sbr04_group_name=_el(e, 4), sbr05_insurance_type=_el(e, 5), sbr06=_el(e, 6), sbr07=_el(e, 7),
                 sbr08=_el(e, 8), sbr09_filing_indicator=_el(e, 9))
        if st.claim is None:
            st.hl.update(f)
        else:                                                     # 2320: other subscriber / other payer
            _close(st.line, so)
            st.line = st.svd = st.ent = None
            st.n_op += 1
            st.loop = "2320"
            st.cas_n = 0
            st.other_payer = add["c837.other_payer"](other_payer_uid=u, claim_uid=st.claim["claim_uid"], txn_uid=tx,
                                 file_id=file_id, seg_ord=so, ordinal=st.n_op, **f)
        return
    if sid == "PAT":
        st.hl.update(pat01_relationship=_el(e, 1), pat02=_el(e, 2), pat03=_el(e, 3), pat04=_el(e, 4),
                     pat05_date_format=_el(e, 5), pat06_death_date=_el(e, 6), pat07_weight_unit=_el(e, 7),
                     pat08_weight=_el(e, 8), pat09_pregnancy=_el(e, 9))
        return
    if sid == "NM1":
        code = e[1]
        if st.other_payer is not None and st.line is None:
            loop = {"IL": "2330A", "PR": "2330B", "DN": "2330C", "P3": "2330C",
                    "82": "2330D", "77": "2330E", "DQ": "2330F", "85": "2330G"}.get(code)
            owner, ot = st.other_payer["other_payer_uid"], "c837.other_payer"
        elif st.line is not None:
            loop = {"82": "2420A", "QB": "2420B", "77": "2420C", "DQ": "2420D",
                    "DK": "2420E", "DN": "2420F", "P3": "2420F", "PW": "2420G", "45": "2420H"}.get(code)
            owner, ot = st.line["line_uid"], "c837.service_line"
        elif st.claim is not None:
            loop, owner, ot = LOOP_837_NM1.get(code, "2310"), st.claim["claim_uid"], "c837.claim"
        elif st.hl is not None:
            loop, owner, ot = LOOP_837_NM1.get(code, st.loop), st.hl["hl_uid"], "c837.hl"
        else:
            loop, owner, ot = LOOP_837_NM1.get(code, "1000"), tx, "edi.transaction_set"
        if loop is None:
            raise ParseError("UNRECOGNIZED_LOOP", "unrecognized NM1 loop")
        st.loop = loop
        _entity(st, add, e, so, u, file_id, owner, ot, loop, sid)
        return
    if sid == "CLM":
        _close(st.line, so)
        _close(st.claim, so)
        st.drug = st.svd = None
        st.n_claim += 1
        st.n_hi = st.code_seq = st.n_op = st.cas_n = 0
        c05 = (e[5].split(comp) + [None, None, None])[:3]
        st.loop, st.ent, st.other_payer, st.line = "2300", None, None, None
        st.claim = add["c837.claim"](claim_uid=u, txn_uid=tx, file_id=file_id, seg_ord=so, seg_ord_end=so,
                       claim_ord_in_txn=st.n_claim, billing_hl_uid=st.hl20, subscriber_hl_uid=st.hl22,
                       patient_hl_uid=st.hl23, clm01_patient_control_number=e[1], clm02_total_charge=_num(e[2]),
                       clm02_raw=e[2], clm03=_el(e, 3), clm04=_el(e, 4), clm05_raw=e[5], clm05_1_place_of_service=c05[0],
                       clm05_2_facility_qualifier=c05[1], clm05_3_frequency_code=c05[2], clm06_provider_signature=_el(e, 6),
                       clm07_assignment_participation=_el(e, 7), clm08_benefits_assignment=_el(e, 8),
                       clm09_release_of_info=_el(e, 9), clm10_patient_signature_source=_el(e, 10),
                       clm11_raw=_el(e, 11), clm12_special_program=_el(e, 12), clm20_delay_reason=_el(e, 20), line_count=0)
        st.claim.update({f"clm{i}": _el(e, i) for i in range(13, 20)})
        for name, value in zip(("clm11_1_related_cause", "clm11_2_related_cause", "clm11_3_related_cause",
                              "clm11_4_auto_accident_state", "clm11_5_country"), _proc(_el(e, 11), comp)):
            st.claim[name] = value
        return
    if sid == "HI":
        st.n_hi += 1
        for pos, composite in enumerate(e[1:], 1):
            if not composite:
                continue
            q, _, code = composite.partition(comp)
            st.code_seq += 1
            row = add["c837.claim_code"](claim_code_uid=f"{u}:{pos}", claim_uid=st.claim["claim_uid"], txn_uid=tx,
                file_id=file_id, seg_ord=so, hi_segment_ordinal=st.n_hi, element_position=pos,
                code_sequence=st.code_seq, code_list_qualifier=q, code=code.split(comp)[0], raw_composite=composite)
            parts = composite.split(comp)
            row.update({f"hi_{i:02}": parts[i-1] if i <= len(parts) else None for i in range(3, 10)})
        return
    if sid == "OI" and st.other_payer is not None:
        st.other_payer.update(oi03_benefits_assignment=_el(e, 3), oi04_patient_signature=_el(e, 4),
                              oi06_release_of_info=_el(e, 6), oi_other_elements=e[1:])
        return
    if sid == "LX":
        st.drug = None
        _close(st.line, so)
        st.loop, st.ent, st.svd, st.other_payer = "2400", None, None, None
        st.line = add["c837.service_line"](line_uid=u, claim_uid=st.claim["claim_uid"], txn_uid=tx, file_id=file_id,
                      seg_ord=so, seg_ord_end=so, lx01_line_number=int(e[1]), sv101_raw="")
        st.claim["line_count"] += 1
        return
    if sid == "SV1":
        p = _proc(e[1], comp)
        st.line.update(sv101_raw=e[1], sv101_1_qualifier=p[0], sv101_2_procedure_code=p[1], sv101_3_mod1=p[2],
                       sv101_4_mod2=p[3], sv101_5_mod3=p[4], sv101_6_mod4=p[5], sv101_7_description=p[6], sv101_8=p[7],
                       sv102_charge=_num(_el(e, 2)), sv102_raw=_el(e, 2), sv103_unit_basis=_el(e, 3),
                       sv104_units=_num(_el(e, 4)), sv104_raw=_el(e, 4), sv105_place_of_service=_el(e, 5),
                       sv106=_el(e, 6), sv107_raw=_el(e, 7), sv109_emergency=_el(e, 9),
                       sv107_dx_pointers=[int(x) for x in _el(e, 7).split(comp) if x.isdigit()] if _el(e, 7) else None)
        st.line.update(sv108=_el(e, 8), sv110=_el(e, 10), sv111_epsdt=_el(e, 11),
            sv112_family_planning=_el(e, 12), sv113=_el(e, 13), sv114=_el(e, 14), sv115_copay_exempt=_el(e, 15))
        return
    if sid == "SVD":
        st.drug = None
        p = _proc(_el(e, 3), comp)
        st.loop, st.cas_n = "2430", 0
        st.svd = add["c837.line_adjudication"](line_adj_uid=u, line_uid=st.line["line_uid"], txn_uid=tx, file_id=file_id,
                     seg_ord=so, svd01_other_payer_id=_el(e, 1), svd02_paid=_num(_el(e, 2)), svd03_raw=_el(e, 3),
                     svd03_qualifier=p[0], svd03_procedure_code=p[1], svd03_mod1=p[2], svd03_mod2=p[3], svd03_mod3=p[4],
                     svd03_mod4=p[5], svd03_description=p[6], svd04=_el(e, 4), svd05_paid_units=_num(_el(e, 5)),
                     svd06_bundled_line_number=_el(e, 6))
        return
    if sid == "CAS":
        if st.svd is not None:
            _cas(st, add, e, so, u, file_id, st.svd["line_adj_uid"], "c837.line_adjudication", "LINE")
        elif st.other_payer is not None:
            _cas(st, add, e, so, u, file_id, st.other_payer["other_payer_uid"], "c837.other_payer", "CLAIM")
        else:
            _misc(st, add, e, sid, so, u, file_id, st.claim["claim_uid"], "c837.claim")
        return
    # owner for shared children
    if st.svd is not None:
        owner, ot = st.svd["line_adj_uid"], "c837.line_adjudication"
    elif st.line is not None:
        owner, ot = st.line["line_uid"], "c837.service_line"
    elif st.other_payer is not None:
        owner, ot = st.other_payer["other_payer_uid"], "c837.other_payer"
    elif st.claim is not None:
        owner, ot = st.claim["claim_uid"], "c837.claim"
    elif st.hl is not None:
        owner, ot = st.hl["hl_uid"], "c837.hl"
    else:
        owner, ot = tx, "edi.transaction_set"
    if sid in ("REF", "DTP", "PER") and st.ent is not None and st.loop.startswith(
        ("1000", "2010", "2310", "2330", "2420")
    ):
        owner, ot = st.ent["entity_uid"], "edi.entity"
    if not _child(st, add, e, sid, so, u, file_id, owner, ot):
        _misc(st, add, e, sid, so, u, file_id, owner, ot)
    if sid == "REF" and e[1] == "6R" and st.line is not None and st.svd is None:
        st.line["line_item_control_number"] = _el(e, 2)


# --- 835 ------------------------------------------------------------------------------------------
_BPR = ["bpr01_transaction_handling", "bpr02_raw", "bpr03_credit_debit", "bpr04_payment_method", "bpr05_payment_format",
        "bpr06_sender_dfi_qual", "bpr07_sender_dfi_id", "bpr08_sender_acct_qual", "bpr09_sender_account",
        "bpr10_originating_company_id", "bpr11_originating_company_supplemental", "bpr12_receiver_dfi_qual",
        "bpr13_receiver_dfi_id", "bpr14_receiver_acct_qual", "bpr15_receiver_account"]


def _seg_835(st, add, e, sid, so, u, file_id, comp):
    tx, pay = st.tx, st.pay
    if sid == "BPR":
        pay.update({k: _el(e, i) for i, k in enumerate(_BPR, 1)}, seg_ord=so, bpr02_total_paid=_num(e[2]),
                   bpr16_effective_date=_d8(_el(e, 16)), bpr17_business_function=_el(e, 17))
        pay.update({f"bpr{i}": _el(e, i) for i in range(18, 22)})
        return
    if sid == "TRN":
        pay.update(trn01_trace_type=e[1], trn02_check_eft_number=e[2], trn03_payer_id=_el(e, 3),
                   trn04_originating_supplemental=_el(e, 4))
        return
    if sid == "CUR":
        pay["cur_elements"] = e[1:]
        return
    if sid == "N1":
        st.loop = {"PR": "1000A", "PE": "1000B"}.get(e[1], "1000")
        _entity(st, add, e, so, u, file_id, pay["payment_uid"], "r835.payment", st.loop, sid)
        return
    if sid == "LX":
        _close(st.svc, so)
        _close(st.clp, so)
        st.loop, st.ent, st.svc, st.clp = "2000", None, None, None
        st.header = _misc(st, add, e, sid, so, u, file_id, pay["payment_uid"], "r835.payment")
        return                                                # TS2/TS3 follow as misc rows owned by the payment
    if sid == "CLP":
        _close(st.svc, so)
        _close(st.clp, so)
        st.svc, st.ent = None, None
        st.n_clp += 1
        st.n_svc = st.cas_n = 0
        st.loop = "2100"
        st.clp = add["r835.claim_payment"](claim_payment_uid=u, payment_uid=pay["payment_uid"], txn_uid=tx,
                     file_id=file_id, seg_ord=so, seg_ord_end=so, clp_ord_in_txn=st.n_clp,
                     header_number_uid=st.header["misc_uid"] if st.header else None,
                     clp01_patient_control_number=e[1], clp02_claim_status=e[2], clp03_total_charge=_num(e[3]),
                     clp04_total_paid=_num(e[4]), clp05_patient_responsibility=_num(_el(e, 5)),
                     clp06_filing_indicator=_el(e, 6), clp07_payer_claim_control_number=_el(e, 7),
                     clp08_facility_type=_el(e, 8), clp09_frequency_code=_el(e, 9), clp10=_el(e, 10),
                     clp11_drg_code=_el(e, 11), clp12_drg_weight=_num(_el(e, 12)),
                     clp13_discharge_fraction=_num(_el(e, 13)), clp14=_el(e, 14), clp15=_el(e, 15),
                     raw_clp03=e[3], raw_clp04=e[4], raw_clp05=_el(e, 5))
        return
    if sid in ("MOA", "MIA") and st.clp is not None:
        add["r835.medicare_adjudication"](medicare_adj_uid=u, claim_payment_uid=st.clp["claim_payment_uid"], txn_uid=tx,
            file_id=file_id, seg_ord=so, segment_id=sid, elements=e[1:],
            reimbursement_rate=_num(_el(e, 1)) if sid == "MOA" else None,
            hcpcs_payable_amount=_num(_el(e, 2)) if sid == "MOA" else None,
            esrd_amount=_num(_el(e, 8)) if sid == "MOA" else None,
            noncovered_professional=_num(_el(e, 9)) if sid == "MOA" else None)
        for position in (range(3, 8) if sid == "MOA" else (5, 20, 21, 22, 23, 24)):
            if _el(e, position):
                add["r835.remark"](remark_uid=f"{u}:{position}", owner_uid=st.clp["claim_payment_uid"],
                    owner_table="r835.claim_payment", remark_level="CLAIM", txn_uid=tx, file_id=file_id,
                    seg_ord=so, source_segment=sid, source_element=f"{sid}{position:02}",
                    remark_code=e[position])
        return
    if sid == "NM1" and st.clp is not None:
        _entity(st, add, e, so, u, file_id, st.clp["claim_payment_uid"], "r835.claim_payment", "2100", sid)
        return
    if sid == "SVC":
        _close(st.svc, so)
        st.n_svc += 1
        st.cas_n = 0
        st.loop, st.ent = "2110", None
        p, p6 = _proc(e[1], comp), _proc(_el(e, 6), comp)
        st.svc = add["r835.service_payment"](service_payment_uid=u, claim_payment_uid=st.clp["claim_payment_uid"],
                     txn_uid=tx, file_id=file_id, seg_ord=so, seg_ord_end=so, svc_ord_in_claim=st.n_svc,
                     svc01_raw=e[1], svc01_1_qualifier=p[0], svc01_2_procedure_code=p[1], svc01_3_mod1=p[2],
                     svc01_4_mod2=p[3], svc01_5_mod3=p[4], svc01_6_mod4=p[5], svc01_7_description=p[6], svc01_8=p[7],
                     svc02_charge=_num(e[2]), svc03_paid=_num(_el(e, 3)), svc04_revenue_code=_el(e, 4),
                     svc05_units_paid=_num(_el(e, 5)), svc06_raw=_el(e, 6), svc06_1_qualifier=p6[0],
                     svc06_2_procedure_code=p6[1], svc06_3_mod1=p6[2], svc06_4_mod2=p6[3], svc06_5_mod3=p6[4],
                     svc06_6_mod4=p6[5], svc06_7_description=p6[6], svc07_original_units=_num(_el(e, 7)),
                     raw_svc02=e[2], raw_svc03=_el(e, 3))
        return
    if sid == "CAS":
        if st.svc is not None:
            _cas(st, add, e, so, u, file_id, st.svc["service_payment_uid"], "r835.service_payment", "LINE")
        else:
            _cas(st, add, e, so, u, file_id, st.clp["claim_payment_uid"], "r835.claim_payment", "CLAIM")
        return
    if sid == "LQ" and st.svc is not None:
        add["r835.remark"](remark_uid=u, owner_uid=st.svc["service_payment_uid"], owner_table="r835.service_payment",
            remark_level="LINE", txn_uid=tx, file_id=file_id, seg_ord=so, source_segment="LQ", source_element="LQ02",
            code_list_qualifier=e[1], remark_code=e[2])
        return
    if sid == "PLB":
        _close(st.svc, so)
        _close(st.clp, so)
        st.svc = st.clp = None
        st.loop = "SUMMARY"
        for pi in range(6):
            reason = _el(e, 3 + pi * 2)
            if reason is None:
                continue
            code, _, ref = reason.partition(comp)
            add["r835.provider_adjustment"](plb_uid=f"{u}:{pi + 1}", payment_uid=pay["payment_uid"], txn_uid=tx,
                file_id=file_id, seg_ord=so, plb01_provider_id=e[1], plb02_fiscal_period_date=_d8(e[2]),
                pair_index=pi + 1, reason_raw=reason, reason_code=code, reference_id=ref or None,
                amount=_num(_el(e, 4 + pi * 2)), raw_amount=_el(e, 4 + pi * 2))
        return
    if st.svc is not None:
        owner, ot = st.svc["service_payment_uid"], "r835.service_payment"
    elif st.clp is not None:
        owner, ot = st.clp["claim_payment_uid"], "r835.claim_payment"
    else:
        owner, ot = pay["payment_uid"], "r835.payment"
    if sid in ("REF", "PER") and st.ent is not None and st.loop in ("1000A", "1000B"):
        owner, ot = st.ent["entity_uid"], "edi.entity"
    if not _child(st, add, e, sid, so, u, file_id, owner, ot):
        _misc(st, add, e, sid, so, u, file_id, owner, ot)
    if sid == "REF" and e[1] == "6R" and st.svc is not None:
        st.svc["line_item_control_number"] = _el(e, 2)
