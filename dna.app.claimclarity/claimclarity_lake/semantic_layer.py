from __future__ import annotations

from pathlib import Path

SCHEMA_DIRECTORY = Path(__file__).resolve().parents[1] / "ingestion" / "task" / "schema"
PERSON_ENTITY_CODES = ("IL", "QC", "74", "QD")
NON_PHI_REFERENCE_QUALIFIERS = ("6R", "X4", "D9", "TJ", "EI", "2U", "F8", "G1", "0K", "9F", "9A", "9C", "EV", "LU",
                                "G2", "0B", "1G", "HPI", "CE", "BB", "IG", "F2", "LX", "APC", "NF", "PQ")

ESCALATION = {
    "a277.hl": "SELECT * FROM a277.hl",
    "a277.claim_report": "SELECT * EXCLUDE (elements) FROM a277.claim_report",
    "a277.service_line_report": "SELECT * EXCLUDE (elements) FROM a277.service_line_report",
    "a277.status": "SELECT * EXCLUDE (elements) FROM a277.status",
    "c837.claim": "SELECT * FROM c837.claim",
    "c837.service_line": "SELECT * FROM c837.service_line",
    "c837.claim_code": "SELECT * FROM c837.claim_code",
    "c837.hl": ("SELECT * EXCLUDE (pat05_date_format, pat06_death_date, pat07_weight_unit, pat08_weight, "
                "pat09_pregnancy, sbr03_group_number, sbr04_group_name) FROM c837.hl"),
    "r835.claim_payment": "SELECT * FROM r835.claim_payment",
    "r835.service_payment": "SELECT * FROM r835.service_payment",
    "r835.remark": "SELECT * FROM r835.remark",
    "r835.provider_adjustment": "SELECT * FROM r835.provider_adjustment",
    "edi.adjustment": "SELECT * FROM edi.adjustment",
    "edi.date_time": "SELECT * FROM edi.date_time",
    "edi.amount": "SELECT * FROM edi.amount",
    "edi.reference": ("SELECT r.* FROM edi.reference r LEFT JOIN edi.entity e ON e.entity_uid = r.owner_uid "
                      f"WHERE (e.entity_id_code IS NULL OR e.entity_id_code NOT IN {PERSON_ENTITY_CODES}) "
                      f"AND r.qualifier IN {NON_PHI_REFERENCE_QUALIFIERS}"),
    "edi.source_file": "SELECT * EXCLUDE (original_filename) FROM edi.source_file",
    "r835.payment": ("SELECT * EXCLUDE (bpr07_sender_dfi_id, bpr09_sender_account, bpr13_receiver_dfi_id, "
                     "bpr15_receiver_account) FROM r835.payment"),
    "edi.entity": ("SELECT * EXCLUDE (name_last_or_org, name_first, name_middle, name_prefix, name_suffix, id_value, "
                   "addr_line1, addr_line2, city, postal_code, dmg_birth_date, dmg_gender, "
                   "n2_additional_name, nm110, nm111, nm112, location_id), "
                   f"CASE WHEN entity_id_code IN {PERSON_ENTITY_CODES} THEN NULL ELSE name_last_or_org END AS org_name, "
                   f"CASE WHEN entity_id_code IN {PERSON_ENTITY_CODES} THEN NULL ELSE id_value END AS org_id "
                   "FROM edi.entity"),
}


APPEND_RELATIONS = {f"lossless.{t.replace('.', '_')}": sql for t, sql in ESCALATION.items()}


class EmptyDdlCatalog:

    def __init__(self):
        self._con = None

    def typed_empty_select(self, select_sql: str) -> str:
        import duckdb
        if self._con is None:
            self._con = duckdb.connect()
            for ddl in sorted(SCHEMA_DIRECTORY.glob("*.sql")):
                self._con.execute(ddl.read_text())
        columns = self._con.execute(f"DESCRIBE {select_sql}").fetchall()
        return "SELECT " + ", ".join(f'CAST(NULL AS {column_type}) AS "{name}"'
                                     for name, column_type, *_ in columns) + " WHERE false"
