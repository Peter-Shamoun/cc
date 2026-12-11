"""Build the gold layer of a customer's lake from its silver layer, incrementally.

    python build_gold.py s3://bucket/claimclarity_duckdb/CUSTOMER/silver/ s3://bucket/claimclarity_duckdb/CUSTOMER/gold/

Both arguments are s3:// folder URIs (local directories work too, for tests). The S3 credentials are the
environment's (the AWS credential chain), for boto3 and for DuckDB's httpfs alike.

Gold is row-level tables, one per segment that carries measures. Every value is copied from silver; the child rows
of silver are folded onto the row that owns them, and each row also carries the identifying fields of its parents:

    835 / 837P (X12)
    payment_835      one row per 835 transaction   BPR / TRN  + payer N1*PR, payee N1*PE, DTM*405
    claim_835        one row per CLP               CLP        + patient / insured NM1, REF, DTM, AMT, MOA remark codes
    line_835         one row per SVC               SVC        + DTM*472, AMT*B6, REF, LQ remark codes
    adjustment_835   one row per CAS triplet       CAS        (claim level and line level)
    claim_837        one row per CLM               CLM        + SBR, payer / subscriber / patient / providers, REF, HI
    line_837         one row per SV1               SV1        + DTP*472, REF*6R
    277 (X12)
    status_277       one row per STC status        STC        + TRN, REF, DTP*472, SVC of a line status, payer /
                     (claim and line level)                     provider / patient NM1
    HL7 v2 (BAR / DFT / ORM)
    message_hl7      one row per message           MSH        + PID-8, PV1, first IN1, first GT1, BLG, DG1 codes
    charge_hl7       one row per FT1               FT1        + its DFT's MSH / PV1, the insurance and diagnoses of
                                                                the visit's BAR
    diagnosis_hl7    one row per DG1               DG1        + its BAR's MSH / PV1 / first IN1
    insurance_hl7    one row per IN1               IN1        + its BAR's MSH / PV1 / DG1 codes

Detection, not switches. The three groups are families: 835_837, 277 and hl7. A chunk whose silver has a family's
parts adds that family's rows; a lake that never received a 277 or an HL7 file has no parts, no manifest entry and
no view for those tables (LABCORP: the six 835 / 837 tables). create_gold_views makes views for the families the
manifest holds, all tables of a family (an empty view for a table without rows yet), and returns the families;
gold_context renders the query agent's prompt for exactly those. create_silver_views and silver_context are the
same for silver.

An HL7 visit. Nothing in an HL7 file names the visit its messages belong to: they follow each other (BAR, then
DFT, then ORM, each optional). visit_uid is that position made explicit, and nothing more: a DFT joins the BAR
immediately before it in the file when both carry the same PV1-3, an ORM joins the DFT immediately before it, and
every other message starts a visit of its own. Messages of one file are always in one chunk.

Not in gold: 277 statuses above the claim (batch totals), HL7 segments without measures of their own (the redacted
PID fields, GT1 beyond three codes, the raw segments), and everything the module's queries do not select. Those
stay in silver.

Which silver rows are in gold (FILE_ADMISSION_SQL): the rows of committed chunks, of files that PARSED, are not
flagged duplicate_of_file_id or superseded_by_file_id, and are the first load of their content. A file is
identified by the hash of its content (sha256): an S3 key is never overwritten with different bytes.

How the build stays independent of silver's size: silver grows by committed chunks, and a build reads only the
chunks its manifest does not list yet. Every join is inside one chunk (a row and its children are always loaded
together), so nothing already built is read again. Each chunk becomes one sorted Parquet part per table and
received_month; parts of one partition are merged when PARTS_PER_TIER of them have reached the same size tier, so
a row is rewritten O(log(partition rows)) times and a partition holds O(log) parts. The one thing read that grows
with the lake is the list of admitted files (file_id, sha256: about 100 bytes per raw file).

One build at a time. Each chunk is committed by one conditional put of <gold>/_manifest.json; a second build
running against the same gold loses that put and stops, and its parts, which no manifest lists, are never read.
Readers must take the part list from the manifest (create_gold_views does); a part not listed there is either not
committed yet or already merged away.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import tempfile
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from functools import lru_cache
from pathlib import Path
from urllib.parse import urlparse

import duckdb

DEFAULT_REGION = "us-west-2"
PARTS_PER_TIER = 4                      # merge when this many parts of a partition share a size tier
ROWS_IN_SMALLEST_TIER = 50_000          # tier = how many times PARTS_PER_TIER fits into rows / this
ROWS_PER_ROW_GROUP = 122_880
ADMITTED_FILE_TABLE = "_admitted_file"  # gold's own record of the files it holds; not a query table
MANIFEST = "_manifest.json"
SILVER_CHUNK_PART = re.compile(r"^part-(.+)-c(\d{4})(?:-\d+)?\.parquet$")
LIST_THREADS = 16
HERE = Path(__file__).resolve().parent


# ---------------------------------------------------------------------------------------------------------------------
# Where a lake layer is: an s3:// folder, or a local directory
# ---------------------------------------------------------------------------------------------------------------------
class ManifestChanged(RuntimeError):
    pass


class Folder:
    """A silver or gold folder. Paths are relative to it and use '/'. version (of read_json / write_json) is the
    object's ETag on S3: a write succeeds only if the object is still the one that was read."""

    def __init__(self, location: str | Path | "Folder"):
        text = str(location)
        self.is_s3 = text.startswith("s3://")
        if self.is_s3:
            import boto3                                        # only an s3:// folder needs it
            parsed = urlparse(text)
            self.bucket, self.prefix = parsed.netloc, parsed.path.strip("/") + "/"
            if not self.bucket or self.prefix == "/":
                raise ValueError(f"{text!r} must be s3://bucket/prefix/")
            self.root = f"s3://{self.bucket}/{self.prefix}"
            self.s3 = boto3.client("s3")
        else:
            self.directory = Path(text)
            self.root = f"{self.directory}/"

    def __str__(self) -> str:
        return self.root

    def uri(self, path: str) -> str:
        return self.root + path

    def read_json(self, path: str) -> tuple[dict | None, str | None]:
        """(content, version); (None, None) if there is no such object."""
        if not self.is_s3:
            file = self.directory / path
            return (json.loads(file.read_text()), None) if file.exists() else (None, None)
        try:
            response = self.s3.get_object(Bucket=self.bucket, Key=self.prefix + path)
        except self.s3.exceptions.NoSuchKey:
            return None, None
        with response["Body"] as body:
            return json.loads(body.read()), response["ETag"]

    def write_json(self, path: str, content: dict, version: str | None) -> str | None:
        """Atomic, and on S3 conditional on version (None: the object must not exist). Returns the new version."""
        body = json.dumps(content, indent=1).encode()
        if not self.is_s3:
            self.directory.mkdir(parents=True, exist_ok=True)
            temporary = self.directory / f"{path}.{uuid.uuid4().hex}.tmp"
            temporary.write_bytes(body)
            os.replace(temporary, self.directory / path)
            return None
        from botocore.exceptions import ClientError
        condition = {"IfMatch": version} if version else {"IfNoneMatch": "*"}
        try:
            return self.s3.put_object(Bucket=self.bucket, Key=self.prefix + path, Body=body,
                                      ContentType="application/json", **condition)["ETag"]
        except ClientError as error:
            if error.response["Error"]["Code"] in ("PreconditionFailed", "ConditionalRequestConflict", "412", "409"):
                raise ManifestChanged(f"{self.uri(path)} was changed by another writer") from error
            raise

    def files(self, path_prefix: str) -> list[str]:
        """Paths of the files whose path starts with path_prefix (S3 lists by prefix; a directory is searched
        the same way)."""
        if self.is_s3:
            pages = self.s3.get_paginator("list_objects_v2").paginate(Bucket=self.bucket, Prefix=self.prefix + path_prefix)
            return sorted(item["Key"].removeprefix(self.prefix) for page in pages for item in page.get("Contents", []))
        directory, _, name_prefix = path_prefix.rpartition("/")
        return sorted(file.relative_to(self.directory).as_posix()
                      for file in (self.directory / directory).glob(f"{glob_escape(name_prefix)}*")
                      for file in ([file] if file.is_file() else file.rglob("*")) if file.is_file())

    def subfolders(self, path: str) -> list[str]:
        """Names of the folders directly under path ('' for the folder itself)."""
        if self.is_s3:
            pages = self.s3.get_paginator("list_objects_v2").paginate(
                Bucket=self.bucket, Prefix=self.prefix + path, Delimiter="/")
            return sorted(item["Prefix"].removeprefix(self.prefix + path).rstrip("/")
                          for page in pages for item in page.get("CommonPrefixes", []))
        directory = self.directory / path
        return sorted(child.name for child in directory.iterdir() if child.is_dir()) if directory.is_dir() else []

    def prepare_for_write(self, path: str):
        if not self.is_s3:
            (self.directory / path).parent.mkdir(parents=True, exist_ok=True)

    def delete(self, paths: list[str]):
        if not self.is_s3:
            for path in paths:
                (self.directory / path).unlink()
            return
        for start in range(0, len(paths), 1000):
            self.s3.delete_objects(Bucket=self.bucket, Delete={
                "Objects": [{"Key": self.prefix + path} for path in paths[start:start + 1000]], "Quiet": True})


def glob_escape(text: str) -> str:
    return re.sub(r"([*?\[])", r"[\1]", text)


def enable_s3(connection, region: str = DEFAULT_REGION):
    """DuckDB reads and writes s3:// with the environment's AWS credentials (httpfs and aws extensions, as AgentFlow
    loads them). AWS_ENDPOINT_URL, which boto3 honors by itself, points both at an S3-compatible store instead."""
    connection.execute("INSTALL httpfs; LOAD httpfs; INSTALL aws; LOAD aws")
    endpoint = urlparse(os.environ.get("AWS_ENDPOINT_URL", ""))
    elsewhere = (f", ENDPOINT '{endpoint.netloc}', URL_STYLE 'path', USE_SSL {str(endpoint.scheme == 'https').lower()}"
                 if endpoint.netloc else "")
    connection.execute("CREATE OR REPLACE SECRET claimclarity_lake (TYPE s3, PROVIDER credential_chain, "
                       f"REGION '{region}'{elsewhere})")


def sql_list(values: list[str]) -> str:
    return "[" + ", ".join("'" + value.replace("'", "''") + "'" for value in values) + "]"


# The silver columns gold reads, per silver table. A chunk without parts for a table reads as an empty table.
SILVER_COLUMNS = {
    "edi.source_file": "file_id VARCHAR, sha256 VARCHAR, file_kind VARCHAR, original_filename VARCHAR, "
                       "parse_status VARCHAR, duplicate_of_file_id VARCHAR, superseded_by_file_id VARCHAR",
    "edi.transaction_set": "txn_uid VARCHAR, file_id VARCHAR, bht04_date DATE",
    "edi.entity": "entity_uid VARCHAR, owner_uid VARCHAR, owner_table VARCHAR, file_id VARCHAR, seg_ord INTEGER, "
                  "loop_id VARCHAR, entity_id_code VARCHAR, name_last_or_org VARCHAR, name_first VARCHAR, "
                  "id_qualifier VARCHAR, id_value VARCHAR, dmg_birth_date DATE, dmg_gender VARCHAR",
    "edi.reference": "owner_uid VARCHAR, owner_table VARCHAR, file_id VARCHAR, seg_ord INTEGER, qualifier VARCHAR, "
                     "value VARCHAR",
    "edi.date_time": "owner_uid VARCHAR, owner_table VARCHAR, file_id VARCHAR, seg_ord INTEGER, qualifier VARCHAR, "
                     "date_start DATE",
    "edi.amount": "owner_uid VARCHAR, owner_table VARCHAR, file_id VARCHAR, seg_ord INTEGER, qualifier VARCHAR, "
                  "amount DECIMAL(18,2)",
    "edi.adjustment": "adj_uid VARCHAR, owner_uid VARCHAR, owner_table VARCHAR, adj_level VARCHAR, file_id VARCHAR, "
                      "seg_ord INTEGER, cas_ordinal INTEGER, triplet_index SMALLINT, group_code VARCHAR, "
                      "reason_code VARCHAR, amount DECIMAL(18,2), quantity DECIMAL(18,4)",
    "r835.payment": "payment_uid VARCHAR, txn_uid VARCHAR, file_id VARCHAR, bpr01_transaction_handling VARCHAR, "
                    "bpr02_total_paid DECIMAL(18,2), bpr03_credit_debit VARCHAR, bpr04_payment_method VARCHAR, "
                    "bpr16_effective_date DATE, trn02_check_eft_number VARCHAR, trn03_payer_id VARCHAR",
    "r835.claim_payment": "claim_payment_uid VARCHAR, payment_uid VARCHAR, file_id VARCHAR, seg_ord INTEGER, "
                          "clp_ord_in_txn INTEGER, clp01_patient_control_number VARCHAR, clp02_claim_status VARCHAR, "
                          "clp03_total_charge DECIMAL(18,2), clp04_total_paid DECIMAL(18,2), "
                          "clp05_patient_responsibility DECIMAL(18,2), clp06_filing_indicator VARCHAR, "
                          "clp07_payer_claim_control_number VARCHAR, clp08_facility_type VARCHAR, "
                          "clp09_frequency_code VARCHAR",
    "r835.service_payment": "service_payment_uid VARCHAR, claim_payment_uid VARCHAR, file_id VARCHAR, seg_ord INTEGER, "
                            "svc_ord_in_claim INTEGER, svc01_1_qualifier VARCHAR, svc01_2_procedure_code VARCHAR, "
                            "svc01_3_mod1 VARCHAR, svc01_4_mod2 VARCHAR, svc01_5_mod3 VARCHAR, svc01_6_mod4 VARCHAR, "
                            "svc02_charge DECIMAL(18,2), svc03_paid DECIMAL(18,2), svc05_units_paid DECIMAL(18,4), "
                            "svc06_2_procedure_code VARCHAR, svc07_original_units DECIMAL(18,4), "
                            "line_item_control_number VARCHAR",
    "r835.remark": "owner_uid VARCHAR, owner_table VARCHAR, file_id VARCHAR, seg_ord INTEGER, source_element VARCHAR, "
                   "remark_code VARCHAR",
    "c837.hl": "hl_uid VARCHAR, file_id VARCHAR, sbr01_payer_resp_seq VARCHAR, sbr03_group_number VARCHAR, "
               "sbr09_filing_indicator VARCHAR",
    "c837.claim": "claim_uid VARCHAR, txn_uid VARCHAR, file_id VARCHAR, seg_ord INTEGER, billing_hl_uid VARCHAR, "
                  "subscriber_hl_uid VARCHAR, patient_hl_uid VARCHAR, clm01_patient_control_number VARCHAR, "
                  "clm02_total_charge DECIMAL(18,2), clm05_1_place_of_service VARCHAR, "
                  "clm05_3_frequency_code VARCHAR, line_count INTEGER",
    "c837.claim_code": "claim_uid VARCHAR, file_id VARCHAR, code_sequence SMALLINT, code_list_qualifier VARCHAR, "
                       "code VARCHAR",
    "c837.service_line": "line_uid VARCHAR, claim_uid VARCHAR, file_id VARCHAR, seg_ord INTEGER, "
                         "lx01_line_number INTEGER, sv101_1_qualifier VARCHAR, sv101_2_procedure_code VARCHAR, "
                         "sv101_3_mod1 VARCHAR, sv101_4_mod2 VARCHAR, sv101_5_mod3 VARCHAR, sv101_6_mod4 VARCHAR, "
                         "sv101_7_description VARCHAR, sv102_charge DECIMAL(18,2), sv103_unit_basis VARCHAR, "
                         "sv104_units DECIMAL(18,4), sv107_dx_pointers SMALLINT[], line_item_control_number VARCHAR",
    "a277.claim_report": "report_uid VARCHAR, txn_uid VARCHAR, file_id VARCHAR, implementation VARCHAR, "
                         "report_kind VARCHAR, hl_uid VARCHAR, source_hl_uid VARCHAR, provider_hl_uid VARCHAR, "
                         "trn02_reference_id VARCHAR",
    "a277.service_line_report": "line_report_uid VARCHAR, file_id VARCHAR, procedure_code VARCHAR, "
                                "modifiers VARCHAR[], charge_amount DECIMAL(18,2)",
    "a277.status": "status_uid VARCHAR, file_id VARCHAR, status_level VARCHAR, report_uid VARCHAR, "
                   "line_report_uid VARCHAR, composite_position SMALLINT, category_code VARCHAR, status_code VARCHAR, "
                   "entity_code VARCHAR, status_effective_date DATE, action_code VARCHAR, charge_amount DECIMAL(18,2)",
    "hl7.message": "message_uid VARCHAR, file_id VARCHAR, message_ord INTEGER, msh_03_sending_application VARCHAR, "
                   "msh_07_message_at TIMESTAMP, msh_09_1_message_code VARCHAR, msh_09_2_trigger_event VARCHAR, "
                   "msh_10_control_id VARCHAR",
    "hl7.patient": "message_uid VARCHAR, file_id VARCHAR, seg_ord INTEGER, pid_08_sex VARCHAR",
    "hl7.patient_visit": "message_uid VARCHAR, file_id VARCHAR, seg_ord INTEGER, pv1_02_patient_class VARCHAR, "
                 "pv1_03_assigned_location VARCHAR, pv1_07_1_attending_doctor_id VARCHAR, "
                 "pv1_07_2_attending_doctor_last_name VARCHAR, pv1_07_3_attending_doctor_first_name VARCHAR, "
                 "pv1_08_1_referring_doctor_id VARCHAR, pv1_08_2_referring_doctor_last_name VARCHAR, "
                 "pv1_08_3_referring_doctor_first_name VARCHAR",
    "hl7.diagnosis": "diagnosis_uid VARCHAR, message_uid VARCHAR, file_id VARCHAR, seg_ord INTEGER, "
                     "dg1_01_set_id INTEGER, dg1_02_coding_method VARCHAR, dg1_03_1_code VARCHAR, "
                     "dg1_03_2_text VARCHAR, dg1_03_3_coding_system VARCHAR, dg1_04_description VARCHAR, "
                     "dg1_06_diagnosis_type VARCHAR",
    "hl7.charge": "charge_uid VARCHAR, message_uid VARCHAR, file_id VARCHAR, seg_ord INTEGER, ft1_01_set_id INTEGER, "
                  "ft1_04_transaction_at TIMESTAMP, ft1_06_transaction_type VARCHAR, "
                  "ft1_07_transaction_codes VARCHAR[], ft1_08_description VARCHAR, ft1_10_quantity DECIMAL(18,4), "
                  "ft1_16_assigned_locations VARCHAR[]",
    "hl7.insurance": "insurance_uid VARCHAR, message_uid VARCHAR, file_id VARCHAR, seg_ord INTEGER, "
                     "in1_01_set_id INTEGER, in1_02_plan_id VARCHAR, in1_03_company_id VARCHAR, "
                     "in1_04_company_name VARCHAR, in1_08_group_number VARCHAR, in1_15_plan_type VARCHAR, "
                     "in1_17_insured_relationship VARCHAR, in1_22_cob_priority VARCHAR, in1_47_coverage_type VARCHAR",
    "hl7.guarantor": "message_uid VARCHAR, file_id VARCHAR, seg_ord INTEGER, gt1_09_sex VARCHAR, "
                     "gt1_10_guarantor_type VARCHAR, gt1_11_relationship VARCHAR",
    "hl7.billing": "message_uid VARCHAR, file_id VARCHAR, seg_ord INTEGER, blg_01_2_charge_at TIMESTAMP",
}


def silver_view_name(silver_table: str) -> str:
    return "silver_" + silver_table.replace(".", "_")


# ---------------------------------------------------------------------------------------------------------------------
# The gold tables. Each query runs over the silver rows of ONE chunk (views silver_<schema>_<table>, already limited
# to admitted files). A qualifier that repeats under one owner contributes its first occurrence in segment order.
# ---------------------------------------------------------------------------------------------------------------------
def first_entity(owner_table: str, *entity_id_codes: str) -> str:
    """Per owner, the first NM1/N1 with this entity code (one of these codes), as a struct named entity."""
    codes = ", ".join(f"'{code}'" for code in entity_id_codes)
    return (f"(SELECT owner_uid, arg_min(e, seg_ord) AS entity FROM silver_edi_entity e "
            f"WHERE owner_table = '{owner_table}' AND entity_id_code IN ({codes}) GROUP BY owner_uid)")


def first_values(silver_table: str, owner_table: str, value_column: str, columns_by_qualifier: dict[str, str]) -> str:
    """Per owner, the first value of each listed qualifier, one column per qualifier."""
    picks = ", ".join(f"arg_min({value_column}, seg_ord) FILTER (WHERE qualifier = '{qualifier}') AS {column}"
                      for qualifier, column in columns_by_qualifier.items())
    qualifiers = ", ".join(f"'{qualifier}'" for qualifier in columns_by_qualifier)
    return (f"(SELECT owner_uid, {picks} FROM {silver_view_name(silver_table)} "
            f"WHERE owner_table = '{owner_table}' AND qualifier IN ({qualifiers}) GROUP BY owner_uid)")


def remark_codes(owner_table: str) -> str:
    return ("(SELECT owner_uid, list(remark_code ORDER BY seg_ord, source_element) AS remark_codes "
            f"FROM silver_r835_remark WHERE owner_table = '{owner_table}' GROUP BY owner_uid)")


def modifiers(prefix: str) -> str:
    return (f"list_filter([{prefix}_3_mod1, {prefix}_4_mod2, {prefix}_5_mod3, {prefix}_6_mod4], "
            "lambda modifier: modifier IS NOT NULL)")


PAYMENT_835 = f"""
SELECT p.payment_uid, p.file_id, f.received_month,
       p.bpr01_transaction_handling, p.bpr02_total_paid, p.bpr03_credit_debit, p.bpr04_payment_method,
       p.bpr16_effective_date, p.trn02_check_eft_number, p.trn03_payer_id,
       production.dtm405_production_date,
       payer.entity.name_last_or_org AS n1_pr_payer_name, payer_reference.ref_2u_payer_id,
       payee.entity.name_last_or_org AS n1_pe_payee_name, payee.entity.id_value AS n1_pe_payee_id,
       payee_reference.ref_tj_payee_tax_id
FROM silver_r835_payment p
JOIN admitted_file f USING (file_id)
LEFT JOIN {first_entity('r835.payment', 'PR')} payer ON payer.owner_uid = p.payment_uid
LEFT JOIN {first_entity('r835.payment', 'PE')} payee ON payee.owner_uid = p.payment_uid
LEFT JOIN {first_values('edi.reference', 'edi.entity', 'value', {'2U': 'ref_2u_payer_id'})} payer_reference
       ON payer_reference.owner_uid = payer.entity.entity_uid
LEFT JOIN {first_values('edi.reference', 'edi.entity', 'value', {'TJ': 'ref_tj_payee_tax_id'})} payee_reference
       ON payee_reference.owner_uid = payee.entity.entity_uid
LEFT JOIN {first_values('edi.date_time', 'r835.payment', 'date_start', {'405': 'dtm405_production_date'})} production
       ON production.owner_uid = p.payment_uid
"""

CLAIM_835 = f"""
SELECT c.claim_payment_uid, c.payment_uid, c.file_id, p.received_month, c.clp_ord_in_txn,
       c.clp01_patient_control_number, c.clp02_claim_status, c.clp03_total_charge, c.clp04_total_paid,
       c.clp05_patient_responsibility, c.clp06_filing_indicator, c.clp07_payer_claim_control_number,
       c.clp08_facility_type, c.clp09_frequency_code,
       patient.entity.name_last_or_org AS nm1_qc_patient_last_name, patient.entity.name_first AS nm1_qc_patient_first_name,
       patient.entity.id_value AS nm1_qc_patient_id,
       insured.entity.name_last_or_org AS nm1_il_insured_last_name, insured.entity.name_first AS nm1_il_insured_first_name,
       insured.entity.id_value AS nm1_il_insured_id,
       rendering.entity.id_value AS nm1_82_rendering_provider_id,
       reference.ref_1l_group_number, reference.ref_ce_class_of_contract, reference.ref_ea_medical_record_number,
       dates.dtm232_statement_from_date, dates.dtm233_statement_to_date, dates.dtm050_received_date,
       amounts.amt_au_coverage_amount,
       remarks.remark_codes AS moa_remark_codes,
       p.n1_pr_payer_name, p.ref_2u_payer_id, p.trn03_payer_id, p.trn02_check_eft_number, p.bpr04_payment_method,
       p.bpr16_effective_date, p.dtm405_production_date
FROM silver_r835_claim_payment c
JOIN payment_835 p USING (payment_uid)
LEFT JOIN {first_entity('r835.claim_payment', 'QC')} patient ON patient.owner_uid = c.claim_payment_uid
LEFT JOIN {first_entity('r835.claim_payment', 'IL')} insured ON insured.owner_uid = c.claim_payment_uid
LEFT JOIN {first_entity('r835.claim_payment', '82')} rendering ON rendering.owner_uid = c.claim_payment_uid
LEFT JOIN {first_values('edi.reference', 'r835.claim_payment', 'value',
                        {'1L': 'ref_1l_group_number', 'CE': 'ref_ce_class_of_contract',
                         'EA': 'ref_ea_medical_record_number'})} reference
       ON reference.owner_uid = c.claim_payment_uid
LEFT JOIN {first_values('edi.date_time', 'r835.claim_payment', 'date_start',
                        {'232': 'dtm232_statement_from_date', '233': 'dtm233_statement_to_date',
                         '050': 'dtm050_received_date'})} dates
       ON dates.owner_uid = c.claim_payment_uid
LEFT JOIN {first_values('edi.amount', 'r835.claim_payment', 'amount', {'AU': 'amt_au_coverage_amount'})} amounts
       ON amounts.owner_uid = c.claim_payment_uid
LEFT JOIN {remark_codes('r835.claim_payment')} remarks ON remarks.owner_uid = c.claim_payment_uid
"""

LINE_835 = f"""
SELECT s.service_payment_uid, s.claim_payment_uid, s.file_id, c.received_month, s.svc_ord_in_claim,
       s.svc01_1_qualifier, s.svc01_2_procedure_code, {modifiers('s.svc01')} AS svc01_modifiers,
       s.svc02_charge, s.svc03_paid, s.svc05_units_paid, s.svc06_2_procedure_code, s.svc07_original_units,
       s.line_item_control_number AS ref_6r_line_item_control_number, reference.ref_0k_policy_form_id,
       dates.dtm472_service_date, amounts.amt_b6_allowed_amount,
       remarks.remark_codes AS lq_remark_codes,
       c.clp01_patient_control_number, c.clp02_claim_status, c.clp07_payer_claim_control_number,
       c.n1_pr_payer_name, c.trn03_payer_id, c.bpr16_effective_date
FROM silver_r835_service_payment s
JOIN claim_835 c USING (claim_payment_uid)
LEFT JOIN {first_values('edi.reference', 'r835.service_payment', 'value', {'0K': 'ref_0k_policy_form_id'})} reference
       ON reference.owner_uid = s.service_payment_uid
LEFT JOIN {first_values('edi.date_time', 'r835.service_payment', 'date_start', {'472': 'dtm472_service_date'})} dates
       ON dates.owner_uid = s.service_payment_uid
LEFT JOIN {first_values('edi.amount', 'r835.service_payment', 'amount', {'B6': 'amt_b6_allowed_amount'})} amounts
       ON amounts.owner_uid = s.service_payment_uid
LEFT JOIN {remark_codes('r835.service_payment')} remarks ON remarks.owner_uid = s.service_payment_uid
"""

ADJUSTMENT_835 = """
SELECT a.adj_uid, a.adj_level, c.claim_payment_uid, l.service_payment_uid, a.file_id, c.received_month,
       a.cas_ordinal, a.triplet_index, a.group_code AS cas_group_code, a.reason_code AS cas_reason_code,
       a.amount AS cas_amount, a.quantity AS cas_quantity,
       l.svc01_2_procedure_code, l.dtm472_service_date, l.lq_remark_codes,
       c.clp01_patient_control_number, c.clp02_claim_status, c.clp07_payer_claim_control_number,
       c.n1_pr_payer_name, c.trn03_payer_id, c.bpr16_effective_date
FROM silver_edi_adjustment a
LEFT JOIN line_835 l ON a.owner_table = 'r835.service_payment' AND l.service_payment_uid = a.owner_uid
JOIN claim_835 c ON c.claim_payment_uid = CASE a.owner_table WHEN 'r835.service_payment' THEN l.claim_payment_uid
                                                           WHEN 'r835.claim_payment' THEN a.owner_uid END
"""

DIAGNOSIS_QUALIFIERS = "('ABK', 'ABF')"   # ICD-10-CM principal and other diagnosis

CLAIM_837 = f"""
SELECT c.claim_uid, c.file_id, f.received_month, t.bht04_date,
       c.clm01_patient_control_number, c.clm02_total_charge, c.clm05_1_place_of_service, c.clm05_3_frequency_code,
       c.line_count,
       h.sbr01_payer_resp_seq, h.sbr03_group_number, h.sbr09_filing_indicator,
       payer.entity.name_last_or_org AS nm1_pr_payer_name, payer.entity.id_value AS nm1_pr_payer_id,
       subscriber.entity.name_last_or_org AS nm1_il_subscriber_last_name,
       subscriber.entity.name_first AS nm1_il_subscriber_first_name, subscriber.entity.id_value AS nm1_il_subscriber_id,
       subscriber.entity.dmg_birth_date AS dmg_il_subscriber_birth_date,
       subscriber.entity.dmg_gender AS dmg_il_subscriber_gender,
       patient.entity.name_last_or_org AS nm1_qc_patient_last_name, patient.entity.name_first AS nm1_qc_patient_first_name,
       patient.entity.dmg_birth_date AS dmg_qc_patient_birth_date, patient.entity.dmg_gender AS dmg_qc_patient_gender,
       billing.entity.name_last_or_org AS nm1_85_billing_provider_name, billing.entity.id_value AS nm1_85_billing_provider_npi,
       billing_reference.ref_ei_billing_provider_tax_id,
       referring.entity.name_last_or_org AS nm1_dn_referring_provider_last_name,
       referring.entity.name_first AS nm1_dn_referring_provider_first_name,
       referring.entity.id_value AS nm1_dn_referring_provider_npi,
       facility.entity.name_last_or_org AS nm1_77_service_facility_name, facility.entity.id_value AS nm1_77_service_facility_npi,
       reference.ref_x4_clia_number, reference.ref_f8_original_reference_number,
       reference.ref_g1_prior_authorization_number, reference.ref_d9_claim_identifier,
       diagnosis.hi_abk_principal_diagnosis_code, diagnosis.hi_diagnosis_codes
FROM silver_c837_claim c
JOIN admitted_file f USING (file_id)
LEFT JOIN silver_edi_transaction_set t USING (txn_uid)
LEFT JOIN silver_c837_hl h ON h.hl_uid = c.subscriber_hl_uid
LEFT JOIN {first_entity('c837.hl', 'PR')} payer ON payer.owner_uid = c.subscriber_hl_uid
LEFT JOIN {first_entity('c837.hl', 'IL')} subscriber ON subscriber.owner_uid = c.subscriber_hl_uid
LEFT JOIN {first_entity('c837.hl', 'QC')} patient ON patient.owner_uid = c.patient_hl_uid
LEFT JOIN {first_entity('c837.hl', '85')} billing ON billing.owner_uid = c.billing_hl_uid
LEFT JOIN {first_values('edi.reference', 'edi.entity', 'value', {'EI': 'ref_ei_billing_provider_tax_id'})} billing_reference
       ON billing_reference.owner_uid = billing.entity.entity_uid
LEFT JOIN {first_entity('c837.claim', 'DN')} referring ON referring.owner_uid = c.claim_uid
LEFT JOIN {first_entity('c837.claim', '77')} facility ON facility.owner_uid = c.claim_uid
LEFT JOIN {first_values('edi.reference', 'c837.claim', 'value',
                        {'X4': 'ref_x4_clia_number', 'F8': 'ref_f8_original_reference_number',
                         'G1': 'ref_g1_prior_authorization_number', 'D9': 'ref_d9_claim_identifier'})} reference
       ON reference.owner_uid = c.claim_uid
LEFT JOIN (SELECT claim_uid,
                  arg_min(code, code_sequence) FILTER (WHERE code_list_qualifier = 'ABK') AS hi_abk_principal_diagnosis_code,
                  list(code ORDER BY code_sequence) AS hi_diagnosis_codes
           FROM silver_c837_claim_code WHERE code_list_qualifier IN {DIAGNOSIS_QUALIFIERS} GROUP BY claim_uid) diagnosis
       ON diagnosis.claim_uid = c.claim_uid
"""

LINE_837 = f"""
SELECT l.line_uid, l.claim_uid, l.file_id, c.received_month, l.lx01_line_number,
       l.sv101_1_qualifier, l.sv101_2_procedure_code, {modifiers('l.sv101')} AS sv101_modifiers, l.sv101_7_description,
       l.sv102_charge, l.sv103_unit_basis, l.sv104_units, l.sv107_dx_pointers,
       dates.dtp472_service_date, l.line_item_control_number AS ref_6r_line_item_control_number,
       c.clm01_patient_control_number, c.clm05_1_place_of_service, c.clm05_3_frequency_code, c.bht04_date,
       c.nm1_pr_payer_name, c.nm1_pr_payer_id, c.hi_diagnosis_codes
FROM silver_c837_service_line l
JOIN claim_837 c USING (claim_uid)
LEFT JOIN {first_values('edi.date_time', 'c837.service_line', 'date_start', {'472': 'dtp472_service_date'})} dates
       ON dates.owner_uid = l.line_uid
"""

# A 277 claim report names its claim by the patient control number: TRN02 of an X214 acknowledgment, REF*EJ of an
# X212 status response. The provider is NM1*85 (X214) or NM1*1P (X212); the patient is NM1*QC, or the subscriber
# NM1*IL when the X212 claim hangs off the subscriber level. A status above the claim has no report and is left out.
STATUS_277 = f"""
SELECT s.status_uid, s.report_uid, s.line_report_uid, s.file_id, f.received_month, s.status_level,
       r.report_kind, r.implementation, t.bht04_date, r.trn02_reference_id,
       CASE r.report_kind WHEN 'acknowledgment' THEN r.trn02_reference_id
                          ELSE reference.ref_ej_patient_account_number END AS patient_control_number,
       s.composite_position AS stc_composite_position, s.category_code AS stc_category_code,
       s.status_code AS stc_status_code, s.entity_code AS stc_entity_code,
       s.status_effective_date AS stc02_status_effective_date, s.action_code AS stc03_action_code,
       s.charge_amount AS stc04_charge_amount,
       reference.ref_1k_payer_claim_control_number, reference.ref_d9_claim_identifier,
       reference.ref_ej_patient_account_number, dates.dtp472_service_date,
       l.procedure_code AS svc01_2_procedure_code, l.modifiers AS svc01_modifiers, l.charge_amount AS svc02_charge,
       line_reference.ref_fj_line_item_control_number,
       payer.entity.name_last_or_org AS nm1_pr_payer_name, payer.entity.id_value AS nm1_pr_payer_id,
       provider.entity.id_value AS nm1_provider_npi,
       patient.entity.name_last_or_org AS nm1_patient_last_name, patient.entity.name_first AS nm1_patient_first_name,
       patient.entity.id_value AS nm1_patient_id
FROM silver_a277_status s
JOIN admitted_file f USING (file_id)
JOIN silver_a277_claim_report r USING (report_uid)
LEFT JOIN silver_a277_service_line_report l ON l.line_report_uid = s.line_report_uid
LEFT JOIN silver_edi_transaction_set t ON t.txn_uid = r.txn_uid
LEFT JOIN {first_entity('a277.hl', 'PR')} payer ON payer.owner_uid = r.source_hl_uid
LEFT JOIN {first_entity('a277.hl', '85', '1P')} provider ON provider.owner_uid = r.provider_hl_uid
LEFT JOIN {first_entity('a277.hl', 'QC', 'IL')} patient ON patient.owner_uid = r.hl_uid
LEFT JOIN {first_values('edi.reference', 'a277.claim_report', 'value',
                        {'1K': 'ref_1k_payer_claim_control_number', 'D9': 'ref_d9_claim_identifier',
                         'EJ': 'ref_ej_patient_account_number'})} reference
       ON reference.owner_uid = s.report_uid
LEFT JOIN {first_values('edi.date_time', 'a277.claim_report', 'date_start', {'472': 'dtp472_service_date'})} dates
       ON dates.owner_uid = s.report_uid
LEFT JOIN {first_values('edi.reference', 'a277.service_line_report', 'value',
                        {'FJ': 'ref_fj_line_item_control_number'})} line_reference
       ON line_reference.owner_uid = s.line_report_uid
"""

# ---------------------------------------------------------------------------------------------------------------------
# HL7. A segment that repeats in a message where one is expected (PID, PV1, GT1, BLG) contributes its first, and
# "first IN1" is the IN1 that comes first in the message.
# ---------------------------------------------------------------------------------------------------------------------
def first_segment(silver_table: str) -> str:
    """Per message, the first segment of this silver table, as a struct named segment."""
    return (f"(SELECT message_uid, arg_min(s, seg_ord) AS segment FROM {silver_view_name(silver_table)} s "
            "GROUP BY message_uid)")


# visit_uid (module docstring): the message that opens the visit. The window runs over the messages of one file in
# file order; a file's messages are always in one chunk.
MESSAGE_HL7 = f"""
WITH message AS (
    SELECT m.message_uid, m.file_id, f.received_month, f.original_filename, m.message_ord,
           m.msh_03_sending_application, m.msh_07_message_at, m.msh_09_1_message_code, m.msh_09_2_trigger_event,
           m.msh_10_control_id, visit.segment.pv1_03_assigned_location AS pv1_03_assigned_location,
           patient.segment AS patient, visit.segment AS visit,
           lag(m.message_uid) OVER file_order AS previous_message_uid,
           lag(m.msh_09_1_message_code) OVER file_order AS previous_message_code,
           lag(visit.segment.pv1_03_assigned_location) OVER file_order AS previous_assigned_location
    FROM silver_hl7_message m
    JOIN admitted_file f USING (file_id)
    LEFT JOIN {first_segment('hl7.patient')} patient USING (message_uid)
    LEFT JOIN {first_segment('hl7.patient_visit')} visit USING (message_uid)
    WINDOW file_order AS (PARTITION BY m.file_id ORDER BY m.message_ord)
), opened AS (
    SELECT *, CASE WHEN msh_09_1_message_code = 'DFT' AND previous_message_code = 'BAR'
                        AND pv1_03_assigned_location = previous_assigned_location
                   THEN previous_message_uid ELSE message_uid END AS opening_message_uid
    FROM message
), visited AS (
    SELECT *, CASE WHEN msh_09_1_message_code = 'ORM' AND previous_message_code = 'DFT'
                   THEN lag(opening_message_uid) OVER (PARTITION BY file_id ORDER BY message_ord)
                   ELSE opening_message_uid END AS visit_uid
    FROM opened
)
SELECT m.message_uid, m.visit_uid, m.file_id, m.received_month, m.original_filename, m.message_ord,
       m.msh_03_sending_application, m.msh_07_message_at, m.msh_09_1_message_code, m.msh_09_2_trigger_event,
       m.msh_10_control_id,
       m.patient.pid_08_sex AS pid_08_sex,
       m.visit.pv1_02_patient_class AS pv1_02_patient_class, m.pv1_03_assigned_location,
       m.visit.pv1_07_1_attending_doctor_id AS pv1_07_1_attending_doctor_id,
       m.visit.pv1_07_2_attending_doctor_last_name AS pv1_07_2_attending_doctor_last_name,
       m.visit.pv1_07_3_attending_doctor_first_name AS pv1_07_3_attending_doctor_first_name,
       m.visit.pv1_08_1_referring_doctor_id AS pv1_08_1_referring_doctor_id,
       m.visit.pv1_08_2_referring_doctor_last_name AS pv1_08_2_referring_doctor_last_name,
       m.visit.pv1_08_3_referring_doctor_first_name AS pv1_08_3_referring_doctor_first_name,
       coalesce(diagnoses.diagnosis_count, 0)::INTEGER AS diagnosis_count, diagnoses.dg1_03_1_codes,
       coalesce(insurances.insurance_count, 0)::INTEGER AS insurance_count,
       insurances.first_in1.in1_02_plan_id AS in1_02_plan_id, insurances.first_in1.in1_03_company_id AS in1_03_company_id,
       insurances.first_in1.in1_04_company_name AS in1_04_company_name,
       insurances.first_in1.in1_15_plan_type AS in1_15_plan_type,
       guarantor.segment.gt1_09_sex AS gt1_09_sex, guarantor.segment.gt1_10_guarantor_type AS gt1_10_guarantor_type,
       guarantor.segment.gt1_11_relationship AS gt1_11_relationship,
       coalesce(charges.charge_count, 0)::INTEGER AS charge_count,
       billing.segment.blg_01_2_charge_at AS blg_01_2_charge_at
FROM visited m
LEFT JOIN (SELECT message_uid, count(*) AS diagnosis_count,
                  list(dg1_03_1_code ORDER BY seg_ord) FILTER (WHERE dg1_03_1_code IS NOT NULL) AS dg1_03_1_codes
           FROM silver_hl7_diagnosis GROUP BY message_uid) diagnoses USING (message_uid)
LEFT JOIN (SELECT message_uid, count(*) AS insurance_count, arg_min(i, seg_ord) AS first_in1
           FROM silver_hl7_insurance i GROUP BY message_uid) insurances USING (message_uid)
LEFT JOIN (SELECT message_uid, count(*) AS charge_count FROM silver_hl7_charge GROUP BY message_uid) charges
       USING (message_uid)
LEFT JOIN {first_segment('hl7.guarantor')} guarantor USING (message_uid)
LEFT JOIN {first_segment('hl7.billing')} billing USING (message_uid)
"""

# The bar_ columns come from the BAR that opens the charge's visit; NULL when the visit has none.
CHARGE_HL7 = """
SELECT c.charge_uid, c.message_uid, m.visit_uid, c.file_id, m.received_month, m.original_filename,
       c.ft1_01_set_id, c.ft1_04_transaction_at, c.ft1_06_transaction_type,
       c.ft1_07_transaction_codes[1] AS ft1_07_transaction_code_1,
       c.ft1_07_transaction_codes[2] AS ft1_07_transaction_code_2,
       c.ft1_08_description, c.ft1_10_quantity,
       c.ft1_16_assigned_locations[1] AS ft1_16_location_1, c.ft1_16_assigned_locations[2] AS ft1_16_location_2,
       m.msh_03_sending_application, m.msh_07_message_at, m.pid_08_sex, m.pv1_03_assigned_location,
       m.pv1_07_1_attending_doctor_id, m.pv1_07_2_attending_doctor_last_name, m.pv1_08_1_referring_doctor_id,
       bar.message_uid AS bar_message_uid, bar.in1_02_plan_id AS bar_in1_02_plan_id,
       bar.in1_03_company_id AS bar_in1_03_company_id, bar.in1_04_company_name AS bar_in1_04_company_name,
       bar.in1_15_plan_type AS bar_in1_15_plan_type, bar.dg1_03_1_codes AS bar_dg1_03_1_codes
FROM silver_hl7_charge c
JOIN message_hl7 m USING (message_uid)
LEFT JOIN message_hl7 bar ON bar.message_uid = m.visit_uid AND bar.msh_09_1_message_code = 'BAR'
"""

DIAGNOSIS_HL7 = """
SELECT d.diagnosis_uid, d.message_uid, m.visit_uid, d.file_id, m.received_month, m.original_filename,
       d.dg1_01_set_id, d.dg1_02_coding_method, d.dg1_03_1_code, d.dg1_03_2_text, d.dg1_03_3_coding_system,
       d.dg1_04_description, d.dg1_06_diagnosis_type,
       m.msh_03_sending_application, m.msh_07_message_at, m.pid_08_sex, m.pv1_03_assigned_location,
       m.pv1_07_1_attending_doctor_id, m.pv1_07_2_attending_doctor_last_name,
       m.in1_02_plan_id, m.in1_03_company_id, m.in1_04_company_name, m.in1_15_plan_type
FROM silver_hl7_diagnosis d
JOIN message_hl7 m USING (message_uid)
"""

INSURANCE_HL7 = """
SELECT i.insurance_uid, i.message_uid, m.visit_uid, i.file_id, m.received_month, m.original_filename,
       i.in1_01_set_id, i.in1_02_plan_id, i.in1_03_company_id, i.in1_04_company_name, i.in1_08_group_number,
       i.in1_15_plan_type, i.in1_17_insured_relationship, i.in1_22_cob_priority, i.in1_47_coverage_type,
       m.msh_03_sending_application, m.msh_07_message_at, m.pid_08_sex, m.pv1_03_assigned_location,
       m.pv1_07_1_attending_doctor_id, m.pv1_07_2_attending_doctor_last_name, m.dg1_03_1_codes
FROM silver_hl7_insurance i
JOIN message_hl7 m USING (message_uid)
"""

# name -> (query over one chunk, sort key of a part). Built in this order: later queries read earlier results.
GOLD_TABLES = {
    "payment_835": (PAYMENT_835, "trn02_check_eft_number, payment_uid"),
    "claim_835": (CLAIM_835, "clp01_patient_control_number, file_id, clp_ord_in_txn"),
    "line_835": (LINE_835, "clp01_patient_control_number, claim_payment_uid, svc_ord_in_claim"),
    "adjustment_835": (ADJUSTMENT_835, "clp01_patient_control_number, claim_payment_uid, service_payment_uid, "
                                       "cas_ordinal, triplet_index"),
    "claim_837": (CLAIM_837, "clm01_patient_control_number, claim_uid"),
    "line_837": (LINE_837, "clm01_patient_control_number, claim_uid, lx01_line_number"),
    "status_277": (STATUS_277, "patient_control_number, report_uid, status_uid"),
    "message_hl7": (MESSAGE_HL7, "file_id, message_ord"),
    "charge_hl7": (CHARGE_HL7, "file_id, message_uid, ft1_01_set_id, charge_uid"),
    "diagnosis_hl7": (DIAGNOSIS_HL7, "file_id, message_uid, dg1_01_set_id, diagnosis_uid"),
    "insurance_hl7": (INSURANCE_HL7, "file_id, message_uid, in1_01_set_id, insurance_uid"),
}
# A family is in a gold whose silver has its rows: its tables get parts, manifest entries and views only then.
GOLD_FAMILIES = {
    "835_837": ["payment_835", "claim_835", "line_835", "adjustment_835", "claim_837", "line_837"],
    "277": ["status_277"],
    "hl7": ["message_hl7", "charge_hl7", "diagnosis_hl7", "insurance_hl7"],
}
ADMITTED_FILE_SORT_KEY = "file_id"

# PARSED files of the chunk that are not flagged and whose content gold does not hold yet, one load per content.
FILE_ADMISSION_SQL = """
SELECT file_id, sha256, file_kind, original_filename, received_month FROM silver_chunk_source_file
WHERE parse_status = 'PARSED' AND duplicate_of_file_id IS NULL AND superseded_by_file_id IS NULL
  AND sha256 NOT IN (SELECT sha256 FROM admitted_before)
QUALIFY row_number() OVER (PARTITION BY sha256 ORDER BY file_id) = 1
"""


# ---------------------------------------------------------------------------------------------------------------------
# Silver: committed chunks and their parts
# ---------------------------------------------------------------------------------------------------------------------
def committed_silver_chunks(silver: Folder) -> list[str]:
    """Chunk ids in commit order."""
    manifest, _ = silver.read_json(MANIFEST)
    if manifest is None:
        raise FileNotFoundError(f"{silver.uri(MANIFEST)} does not exist: not a silver folder")
    return manifest["complete_chunks"]


def silver_parts_of_chunk(silver: Folder, chunk_id: str, silver_table: str, months: list[str]) -> list[str]:
    """URIs of the chunk's parts of one silver table in these received_months: one listing per month, by the part
    name's prefix, so what is listed does not grow with the lake."""
    tag, number = chunk_id.rsplit("_c", 1)
    return [silver.uri(path) for month in months
            for path in silver.files(f"{silver_table}/received_month={month}/part-{tag}-c{number}")
            if SILVER_CHUNK_PART.fullmatch(path.rsplit("/", 1)[-1])]


def create_silver_chunk_view(connection, view: str, columns: str, parts: list[str]):
    names = ", ".join(column.split()[0] for column in columns.split(", "))
    if parts:
        connection.execute(
            f"CREATE OR REPLACE TEMP VIEW {view} AS SELECT {names}, received_month FROM read_parquet({sql_list(parts)}, "
            "hive_partitioning = true, hive_types = {'received_month': VARCHAR}, union_by_name = true)")
    else:                                                   # a view as well: CREATE OR REPLACE cannot turn a view into
        connection.execute(f"CREATE OR REPLACE TEMP TABLE {view}_without_parts ({columns}, received_month VARCHAR)")
        connection.execute(f"CREATE OR REPLACE TEMP VIEW {view} AS SELECT * FROM {view}_without_parts")   # a table


def create_chunk_tables(connection, parts_of_table: dict[str, list[str]]) -> dict[str, tuple[str, str]]:
    """The chunk's admitted silver rows as temp tables silver_<schema>_<table>, then every gold table of the chunk
    as a temp table of its own name. Returns what to write: {gold table: (relation, sort key)}."""
    create_silver_chunk_view(connection, "silver_chunk_source_file", SILVER_COLUMNS["edi.source_file"],
                             parts_of_table.get("edi.source_file", []))
    connection.execute(f"CREATE OR REPLACE TEMP TABLE admitted_file AS {FILE_ADMISSION_SQL}")
    for silver_table, columns in SILVER_COLUMNS.items():
        if silver_table == "edi.source_file":
            continue
        create_silver_chunk_view(connection, "silver_chunk_rows", columns, parts_of_table.get(silver_table, []))
        connection.execute(f"CREATE OR REPLACE TEMP TABLE {silver_view_name(silver_table)} AS "
                           "SELECT * FROM silver_chunk_rows WHERE file_id IN (SELECT file_id FROM admitted_file)")
    written = {ADMITTED_FILE_TABLE: ("admitted_file", ADMITTED_FILE_SORT_KEY)}
    for table, (query, sort_key) in GOLD_TABLES.items():
        connection.execute(f"CREATE OR REPLACE TEMP TABLE {table} AS {query}")
        written[table] = (table, sort_key)
    return written


@lru_cache(maxsize=1)
def gold_columns() -> dict[str, list[tuple[str, str]]]:
    """(name, type) of every gold table's columns as a view shows them (received_month last, from the partition
    directory), found by running the queries over a chunk without rows."""
    with duckdb.connect() as connection:
        connection.execute("CREATE TEMP TABLE admitted_before (file_id VARCHAR, sha256 VARCHAR)")
        create_chunk_tables(connection, {})
        return {table: [(name, column_type) for name, column_type, *_ in connection.execute(
                            f"DESCRIBE SELECT * EXCLUDE (received_month), received_month FROM {table}").fetchall()]
                for table in GOLD_TABLES}


# ---------------------------------------------------------------------------------------------------------------------
# Gold: manifest, parts, compaction
# ---------------------------------------------------------------------------------------------------------------------
def read_gold_manifest(gold: Folder | str | Path) -> dict:
    return read_gold_manifest_version(gold if isinstance(gold, Folder) else Folder(gold))[0]


def read_gold_manifest_version(gold: Folder) -> tuple[dict, str | None]:
    manifest, version = gold.read_json(MANIFEST)
    return manifest or {"silver_chunks_built": [], "next_part_number": 0, "tables": {}}, version


def write_part(connection, gold: Folder, manifest: dict, table: str, month: str, select_sql: str,
               sort_key: str) -> dict:
    """Write select_sql's rows (at least one) as one sorted part of table/month; the part's manifest entry. The
    random suffix keeps a second, losing build from ever overwriting a committed part."""
    path = f"{table}/received_month={month}/part-{manifest['next_part_number']:08d}-{uuid.uuid4().hex[:8]}.parquet"
    manifest["next_part_number"] += 1
    gold.prepare_for_write(path)
    rows = connection.execute(
        f"COPY (SELECT * EXCLUDE (received_month) FROM ({select_sql}) ORDER BY {sort_key}) TO '{gold.uri(path)}' "
        f"(FORMAT parquet, COMPRESSION zstd, ROW_GROUP_SIZE {ROWS_PER_ROW_GROUP})").fetchone()[0]
    return {"path": path, "rows": rows}


def size_tier(rows: int) -> int:
    tier = 0
    while rows >= ROWS_IN_SMALLEST_TIER * PARTS_PER_TIER ** (tier + 1):
        tier += 1
    return tier


def compact_partition(connection, gold: Folder, manifest: dict, table: str, month: str, sort_key: str) -> list[str]:
    """Merge parts of one partition while PARTS_PER_TIER of them share a size tier. Returns the replaced paths."""
    replaced = []
    while True:
        parts = manifest["tables"][table][month]
        by_tier: dict[int, list[dict]] = {}
        for part in parts:
            by_tier.setdefault(size_tier(part["rows"]), []).append(part)
        full_tier = next((tier_parts for tier_parts in by_tier.values() if len(tier_parts) >= PARTS_PER_TIER), None)
        if full_tier is None:
            return replaced
        merged = write_part(
            connection, gold, manifest, table, month,
            f"SELECT *, '{month}' AS received_month FROM read_parquet("
            f"{sql_list([gold.uri(part['path']) for part in full_tier])}, hive_partitioning = false, "
            "union_by_name = true)", sort_key)
        manifest["tables"][table][month] = [part for part in parts if part not in full_tier] + [merged]
        replaced += [part["path"] for part in full_tier]


def build_chunk(connection, silver: Folder, gold: Folder, manifest: dict, version: str | None, chunk_id: str,
                source_file_months: list[str]) -> tuple[dict, str | None]:
    """Add one committed silver chunk to gold and commit the gold manifest. Returns (rows added per table, the
    manifest's new version)."""
    parts_of_table = {"edi.source_file": silver_parts_of_chunk(silver, chunk_id, "edi.source_file", source_file_months)}
    create_silver_chunk_view(connection, "silver_chunk_source_file", SILVER_COLUMNS["edi.source_file"],
                             parts_of_table["edi.source_file"])
    months = [month for (month,) in connection.execute(
        f"SELECT DISTINCT received_month FROM ({FILE_ADMISSION_SQL}) ORDER BY 1").fetchall()]
    other_tables = [table for table in SILVER_COLUMNS if table != "edi.source_file"]
    with ThreadPoolExecutor(LIST_THREADS) as pool:           # only the months of the chunk's admitted files
        listed = pool.map(lambda table: silver_parts_of_chunk(silver, chunk_id, table, months), other_tables)
    parts_of_table |= dict(zip(other_tables, listed))
    written = create_chunk_tables(connection, parts_of_table)
    connection.execute("INSERT INTO admitted_before SELECT file_id, sha256 FROM admitted_file")

    rows_added, replaced = {}, []
    for table, (relation, sort_key) in written.items():
        for (month,) in connection.execute(f"SELECT DISTINCT received_month FROM {relation} ORDER BY 1").fetchall():
            part = write_part(connection, gold, manifest, table, month,
                              f"SELECT * FROM {relation} WHERE received_month = '{month}'", sort_key)
            manifest["tables"].setdefault(table, {}).setdefault(month, []).append(part)
            rows_added[table] = rows_added.get(table, 0) + part["rows"]
            replaced += compact_partition(connection, gold, manifest, table, month, sort_key)
    manifest["silver_chunks_built"].append(chunk_id)
    version = gold.write_json(MANIFEST, manifest, version)
    gold.delete(replaced)                                   # after the commit: no manifest names them any more
    return rows_added, version


def build_gold(silver: str | Path, gold: str | Path, maximum_chunks: int | None = None,
               duckdb_memory_limit: str | None = None, ephemeral_directory: str | Path | None = None,
               region: str = DEFAULT_REGION) -> list[dict]:
    """Add every committed silver chunk gold does not hold yet (at most maximum_chunks), in commit order.
    Returns one {chunk_id, seconds, rows_added} per chunk built."""
    silver, gold = Folder(silver), Folder(gold)
    manifest, version = read_gold_manifest_version(gold)
    built = set(manifest["silver_chunks_built"])
    new_chunks = [chunk for chunk in committed_silver_chunks(silver) if chunk not in built][:maximum_chunks]
    if not new_chunks:
        return []
    spill = Path(ephemeral_directory or Path(tempfile.gettempdir(), "claimclarity-build-gold")) / uuid.uuid4().hex
    spill.mkdir(parents=True)
    connection = duckdb.connect(config={"temp_directory": str(spill),
                                        **({"memory_limit": duckdb_memory_limit} if duckdb_memory_limit else {})})
    try:
        if silver.is_s3 or gold.is_s3:
            enable_s3(connection, region)
        admitted_parts = [gold.uri(part["path"])
                          for parts in manifest["tables"].get(ADMITTED_FILE_TABLE, {}).values() for part in parts]
        connection.execute("CREATE TEMP TABLE admitted_before AS SELECT file_id, sha256 FROM " + (
            f"read_parquet({sql_list(admitted_parts)}, union_by_name = true)" if admitted_parts
            else "(SELECT NULL::VARCHAR AS file_id, NULL::VARCHAR AS sha256) WHERE false"))
        source_file_months = [name.removeprefix("received_month=") for name in silver.subfolders("edi.source_file/")]
        report = []
        for chunk_id in new_chunks:
            started = time.monotonic()
            rows_added, version = build_chunk(connection, silver, gold, manifest, version, chunk_id, source_file_months)
            report.append({"chunk_id": chunk_id, "seconds": round(time.monotonic() - started, 3),
                           "rows_added": rows_added})
        return report
    finally:
        connection.close()
        for leftover in spill.glob("*"):
            leftover.unlink()
        spill.rmdir()


# ---------------------------------------------------------------------------------------------------------------------
# Readers: views over a layer, and the query agent's prompt for what the layer holds
# ---------------------------------------------------------------------------------------------------------------------
def gold_families(manifest_tables: dict) -> list[str]:
    """The families a gold manifest's tables hold rows of."""
    return [family for family, members in GOLD_FAMILIES.items() if any(manifest_tables.get(table) for table in members)]


def create_gold_views(connection, gold: str | Path, region: str = DEFAULT_REGION) -> list[str]:
    """One view per gold table over the parts the gold manifest lists (received_month comes from the directory),
    for every family the gold holds: a table of such a family without rows yet is an empty view, a family the lake
    never received has no views. Returns the families, for gold_context."""
    gold = Folder(gold)
    if gold.is_s3:
        enable_s3(connection, region)
    tables = read_gold_manifest(gold)["tables"]
    families = gold_families(tables)
    if not families:
        raise ValueError(f"{gold} has no tables; build it first")
    for table in (table for family in families for table in GOLD_FAMILIES[family]):
        parts = sorted(gold.uri(part["path"]) for month_parts in tables.get(table, {}).values() for part in month_parts)
        connection.execute(f"CREATE OR REPLACE VIEW {table} AS " + (
            f"SELECT * FROM read_parquet({sql_list(parts)}, hive_partitioning = true, "
            "hive_types = {'received_month': VARCHAR}, union_by_name = true)" if parts else
            "SELECT " + ", ".join(f"NULL::{column_type} AS {name}" for name, column_type in gold_columns()[table])
            + " WHERE false"))
    return families


SILVER_FAMILY_OF_SCHEMA = {"r835": "835_837", "c837": "835_837", "a277": "277", "hl7": "hl7"}   # edi.* is shared
SILVER_FILE_TABLES = ("edi.source_file", "edi.source_uri", "edi.ingest_run")    # about files and loads, not their rows
SILVER_UNPARTITIONED_TABLES = ("edi.source_uri", "edi.ingest_run")
CHUNK_OF_FILENAME = r"part-(.+)-c(\d{4})(?:-\d+)?\.parquet$"


def create_silver_views(connection, silver: str | Path, region: str = DEFAULT_REGION) -> list[str]:
    """One view per silver table, <schema>.<table> as in silver_schema.sql, over the parts of committed chunks.

    The views of rows (every table but edi.source_file, edi.source_uri and edi.ingest_run) hold only the rows gold
    is built from: of files that PARSED, are not flagged duplicate or superseded, and are the first load of their
    content. So a count over a silver view counts each delivered transaction once. The three file tables hold every
    committed row, rejected and duplicate files included. received_month, a directory in the lake, is a column.

    The edi.* tables always exist; the tables of the other schemas exist for every family the silver holds (an
    empty view where a table has no rows yet). Returns the families, for silver_context."""
    silver = Folder(silver)
    if silver.is_s3:
        enable_s3(connection, region)
    chunks = committed_silver_chunks(silver)
    parts: dict[str, list[str]] = {}
    for path in silver.files(""):
        match = SILVER_CHUNK_PART.fullmatch(path.rsplit("/", 1)[-1])
        if match and f"{match[1]}_c{match[2]}" in set(chunks) and "/" in path:
            parts.setdefault(path.split("/", 1)[0], []).append(silver.uri(path))
    if not parts.get("edi.source_file"):
        raise ValueError(f"{silver} has no committed files")
    chunk_of_filename = (f"regexp_extract(filename, '{CHUNK_OF_FILENAME}', 1) || '_c' || "
                         f"regexp_extract(filename, '{CHUNK_OF_FILENAME}', 2)")
    connection.execute(f"""
        CREATE OR REPLACE TABLE silver_admitted_file AS
        SELECT file_id, chunk_id FROM (
            SELECT file_id, sha256, {chunk_of_filename} AS chunk_id
            FROM read_parquet({sql_list(parts['edi.source_file'])}, union_by_name = true, filename = true)
            WHERE parse_status = 'PARSED' AND duplicate_of_file_id IS NULL AND superseded_by_file_id IS NULL)
        QUALIFY row_number() OVER (PARTITION BY sha256 ORDER BY list_position({sql_list(chunks)}, chunk_id), file_id) = 1""")

    families = sorted({SILVER_FAMILY_OF_SCHEMA[table.split(".")[0]] for table in parts
                       if table.split(".")[0] in SILVER_FAMILY_OF_SCHEMA}, key=list(GOLD_FAMILIES).index)
    main_catalog = connection.execute("SELECT current_database()").fetchone()[0]
    connection.execute("ATTACH IF NOT EXISTS ':memory:' AS silver_ddl")
    if not connection.execute("SELECT count(*) FROM duckdb_tables() WHERE database_name = 'silver_ddl'").fetchone()[0]:
        connection.execute(f"USE silver_ddl; {(HERE / 'silver_schema.sql').read_text()}; USE {main_catalog}")
    for schema, name in connection.execute(
            "SELECT schema_name, table_name FROM duckdb_tables() WHERE database_name = 'silver_ddl' "
            "ORDER BY schema_name, table_name").fetchall():
        table = f"{schema}.{name}"
        if schema != "edi" and SILVER_FAMILY_OF_SCHEMA[schema] not in families:
            continue
        partitioned = table not in SILVER_UNPARTITIONED_TABLES
        connection.execute(f"CREATE SCHEMA IF NOT EXISTS {schema}")
        if not parts.get(table):
            connection.execute(f"CREATE OR REPLACE VIEW {table} AS SELECT *"
                               + (", NULL::VARCHAR AS received_month" if partitioned else "")
                               + f" FROM silver_ddl.{table}")
            continue
        scan = (f"read_parquet({sql_list(sorted(parts[table]))}, union_by_name = true, filename = true, "
                + ("hive_partitioning = true, hive_types = {'received_month': VARCHAR})" if partitioned
                   else "hive_partitioning = false)"))
        connection.execute(
            f"CREATE OR REPLACE VIEW {table} AS SELECT * EXCLUDE (filename) FROM {scan}" + (
                "" if table in SILVER_FILE_TABLES else
                f" WHERE (file_id, {chunk_of_filename}) IN (SELECT (file_id, chunk_id) FROM {main_catalog}.main.silver_admitted_file)"))
    return families


CONTEXT_BLOCK = re.compile(r"<!-- (only|all|unless): ([a-z0-9_, ]+) -->\n?(.*?)<!-- end -->\n?", re.DOTALL)


def render_context(text: str, families: list[str]) -> str:
    """The prompt for a lake that holds these families. The context files mark what depends on a family:

        <!-- only: hl7, 277 --> kept if the lake holds at least one of them <!-- end -->
        <!-- all: hl7, 835_837 --> kept if it holds every one of them <!-- end -->
        <!-- unless: 277 --> kept if it holds none of them <!-- end -->

    Blocks do not nest."""
    unknown = set(families) - set(GOLD_FAMILIES)
    if unknown or not families:
        raise ValueError(f"families must be some of {list(GOLD_FAMILIES)}, not {sorted(unknown) or 'none'}")

    def block(match: re.Match) -> str:
        named = [family.strip() for family in match[2].split(",")]
        if set(named) - set(GOLD_FAMILIES):
            raise ValueError(f"a context block names an unknown family: {match[2]}")
        held = [family in families for family in named]
        keep = {"only": any(held), "all": all(held), "unless": not any(held)}[match[1]]
        return match[3] if keep else ""

    rendered, _ = CONTEXT_BLOCK.subn(block, text)
    if "<!--" in rendered:
        raise ValueError("a context block is not closed, is nested or is misspelled")
    return re.sub(r"\n{3,}", "\n\n", rendered).strip() + "\n"


def gold_context(families: list[str]) -> str:
    """The query agent's system prompt for a gold that holds these families (create_gold_views returns them)."""
    return render_context((HERE / "gold_context.md").read_text(), families)


def silver_context(families: list[str]) -> str:
    """The same for silver (create_silver_views returns the families)."""
    return render_context((HERE / "silver_context.md").read_text(), families)


def main():
    arguments = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    arguments.add_argument("silver", help="s3:// URI of the lake's silver/ folder")
    arguments.add_argument("gold", help="s3:// URI of the lake's gold/ folder")
    arguments.add_argument("--maximum-chunks", type=int, help="build at most this many new chunks, oldest first")
    arguments.add_argument("--duckdb-memory-limit", help="for example 8GB; DuckDB's default otherwise")
    arguments.add_argument("--ephemeral-directory", type=Path, help="local directory DuckDB spills to")
    arguments.add_argument("--region", default=DEFAULT_REGION)
    options = arguments.parse_args()
    report = build_gold(**vars(options))
    seconds = sum(entry["seconds"] for entry in report)
    print(f"built {len(report)} chunk(s) in {seconds:.1f} s")
    for entry in report:
        print(f"  {entry['chunk_id']}  {entry['seconds']:7.2f} s  {entry['rows_added']}")


if __name__ == "__main__":
    main()
