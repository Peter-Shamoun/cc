"""Build a deterministic synthetic ClaimClarity lake snapshot (the six 835/837 gold tables) with DuckDB SQL.

    .venv/bin/python make_lake.py [--output lake] [--base-claims 3700000]

Every value comes from hash(<row key>, <salt>, SEED): no Python row loops, no random module, so the same
arguments always give the same parquet content. Only the small dimension tables (payers, procedure codes,
reason codes) are built in Python. Layout: <output>/meta.json and <output>/data/gold/gold.<table>.parquet,
readable by claimclarity_lake.local_snapshot_lake.LocalSnapshotLake / analyzer.opener.SnapshotOpener.
"""
from __future__ import annotations

import argparse
import csv
import json
import shutil
import sys
import time
from pathlib import Path

import duckdb
import pyarrow as pa

from payer_catalog import (LONG_TAIL_ORGANIZATION_ID_START, long_tail_organizations, major_organizations,
                           spelling_weights, spellings_of)

PRODUCT_DIRECTORY = Path(__file__).resolve().parent.parent / "dna.app.claimclarity"
PROCEDURE_CODES_CSV = PRODUCT_DIRECTORY / "claimclarity_lake" / "data" / "procedure_codes.csv"
SEED = 835837
CUSTOMER = "mock"
GOLD_VERSION = "synthetic-2026-12-11"
TABLES = ("payment_835", "claim_835", "line_835", "adjustment_835", "claim_837", "line_837")
SORT_KEYS = {
    "payment_835": "trn02_check_eft_number, payment_uid",
    "claim_835": "clp01_patient_control_number, file_id, clp_ord_in_txn",
    "line_835": "clp01_patient_control_number, claim_payment_uid, svc_ord_in_claim",
    "adjustment_835": "clp01_patient_control_number, claim_payment_uid, service_payment_uid, cas_ordinal, triplet_index",
    "claim_837": "clm01_patient_control_number, claim_uid",
    "line_837": "clm01_patient_control_number, claim_uid, lx01_line_number",
}
FIRST_PAYMENT_DATE, LAST_DATA_DATE, FIRST_SUBMISSION_DATE = "2021-01-01", "2026-11-30", "2021-07-01"
LONG_TAIL_VOLUME_SHARE = 0.10
BUCKETS = 100000
VARIANT_BUCKETS = 1000

PRICE_RANGE_BY_CATEGORY = {"collection": (8, 15), "chemistry": (12, 70), "hematology": (10, 35),
                           "urinalysis": (5, 20), "microbiology": (15, 60), "drug": (60, 420), "sti": (40, 150),
                           "pcr": (80, 300), "respiratory": (100, 250), "molecular": (300, 3500),
                           "pathology": (70, 150)}
HIGH_COST_CATEGORIES = ("molecular", "pcr", "pathology")

# (profile, group, reason, weight). Profile 0: general payers; 1: lab benefit manager (Avalon), PI/OA heavy.
DENIAL_REASONS = [
    (0, "CO", "16", 18), (0, "CO", "97", 12), (0, "CO", "50", 14), (0, "CO", "96", 9), (0, "CO", "197", 8),
    (0, "CO", "29", 6), (0, "CO", "18", 8), (0, "CO", "22", 5), (0, "CO", "109", 6), (0, "CO", "204", 5),
    (0, "CO", "B7", 2), (0, "CO", "151", 2), (0, "PR", "204", 2), (0, "PR", "96", 2), (0, "OA", "18", 1),
    (1, "PI", "197", 35), (1, "PI", "50", 30), (1, "OA", "16", 15), (1, "PI", "96", 10), (1, "CO", "50", 10),
]
LINE_REMARK_CODES = ("N290", "M15", "N130", "MA130", "N56", "M80", "N479")
DIAGNOSIS_CODES = ("Z0000", "E119", "I10", "E785", "Z1331", "R7303", "N390", "Z113", "D649", "E039", "Z79899",
                   "R5383", "E559", "Z3400", "K219", "Z7251", "R739", "E1165", "F1120", "Z01419")
LAST_NAMES = ("SMITHFIELD", "JOHANSEN", "WILLOWBY", "BROOKMAN", "JONESTON", "GARVEY", "MILLBROOK", "DAVENPORT",
              "RODRIQUE", "MARTINO", "HERNDON", "LOPEZA", "GONZAGA", "WILSTEAD", "ANDERLY", "THOMASON", "TAYLORS",
              "MOORCROFT", "JACKMAN", "MARTELL", "LEEWARD", "PERRINE", "THOMPKIN", "WHITCOMB", "HARRELL", "SANCHEZ-RO",
              "CLARKSON", "RAMIREZA", "LEWISTON", "ROBBINET", "WALKERLY", "YOUNGER", "ALLENBY", "KINGSLEY", "WRIGHTON",
              "SCOTTSDALE", "TORRANCE", "NGUYENA", "HILLMAN", "FLORESTA")
FIRST_NAMES = ("AVERY", "JORDAN", "TAYLOR", "MORGAN", "CASEY", "RILEY", "QUINN", "PEYTON", "ROWAN", "SAGE",
               "EMERSON", "FINLEY", "HARPER", "KENDALL", "LOGAN", "MARLOWE", "NOEL", "PARKER", "REESE", "SKYLER")


def sql_string_list(values) -> str:
    return "[" + ", ".join("'" + value.replace("'", "''") + "'" for value in values) + "]"


def register_dimensions(connection: duckdb.DuckDBPyConnection) -> None:
    codes = [row for row in csv.DictReader(line for line in PROCEDURE_CODES_CSV.open() if not line.startswith("#"))]
    connection.register("code_rows", pa.table({
        "code_rank": list(range(len(codes))), "code": [row["code"] for row in codes],
        "category": [row["category"] for row in codes],
        "is_high_cost": [row["category"] in HIGH_COST_CATEGORIES for row in codes],
        "price_low": [float(PRICE_RANGE_BY_CATEGORY[row["category"]][0]) for row in codes],
        "price_high": [float(PRICE_RANGE_BY_CATEGORY[row["category"]][1]) for row in codes]}))
    majors = major_organizations()
    connection.register("major_rows", pa.table({
        "organization_id": [org.organization_id for org in majors], "payer_key": [org.key for org in majors],
        "volume_weight": [float(org.volume_weight) for org in majors],
        "denial_rate": [org.denial_rate for org in majors], "allowed_ratio": [org.allowed_ratio for org in majors],
        "filing_indicator": [org.filing_indicator for org in majors],
        "sends_allowed_amount": [org.sends_allowed_amount for org in majors],
        "denial_profile": [org.denial_profile for org in majors],
        "prefers_high_cost_codes": [org.prefers_high_cost_codes for org in majors],
        "is_unitedhealthcare": [org.is_unitedhealthcare for org in majors],
        "is_secondary_payer": [org.is_secondary_payer for org in majors],
        "payer_id_837": [org.payer_id_837 for org in majors]}))
    spelling_rows = {"organization_id": [], "variant_index": [], "variant_weight": [], "payer_name": [],
                     "trn03_payer_id": [], "ref_2u_payer_id": []}
    names_837 = {"organization_id": [], "name_index": [], "payer_name_837": []}

    def add_spellings(organization_id, spellings, weights, trn03_ids, ref_2u_ids):
        for index, (spelling, weight) in enumerate(zip(spellings, weights)):
            spelling_rows["organization_id"].append(organization_id)
            spelling_rows["variant_index"].append(index)
            spelling_rows["variant_weight"].append(weight)
            spelling_rows["payer_name"].append(spelling)
            spelling_rows["trn03_payer_id"].append(trn03_ids[index % len(trn03_ids)])
            spelling_rows["ref_2u_payer_id"].append(
                ref_2u_ids[index % len(ref_2u_ids)] if ref_2u_ids and index % 4 != 3 else None)

    for org in majors:
        spellings = spellings_of(org)
        add_spellings(org.organization_id, spellings, spelling_weights(org, len(spellings)),
                      org.trn03_payer_ids, org.ref_2u_payer_ids)
        for index, name in enumerate(org.spellings_837):
            names_837["organization_id"].append(org.organization_id)
            names_837["name_index"].append(index)
            names_837["payer_name_837"].append(name)
    tail = long_tail_organizations()
    for org in tail:
        weights = [0.8, 0.15, 0.05][:len(org["spellings"])]
        add_spellings(org["organization_id"], org["spellings"], [w / sum(weights) for w in weights], [org["trn03"]],
                      [org["ref_2u"]] if org["ref_2u"] else [])
        names_837["organization_id"].append(org["organization_id"])
        names_837["name_index"].append(0)
        names_837["payer_name_837"].append(org["canonical"])
    connection.register("spelling_rows", pa.table(spelling_rows))
    connection.register("name_837_rows", pa.table(names_837))
    connection.register("tail_rows", pa.table({
        "organization_id": [org["organization_id"] for org in tail],
        "payer_id_837": [org["payer_id_837"] for org in tail]}))
    connection.register("denial_reason_rows", pa.table({
        "denial_profile": [row[0] for row in DENIAL_REASONS], "group_code": [row[1] for row in DENIAL_REASONS],
        "reason_code": [row[2] for row in DENIAL_REASONS], "weight": [float(row[3]) for row in DENIAL_REASONS]}))
    connection.execute(f"SET VARIABLE long_tail_count = {len(tail)}")


DIMENSION_SQL = f"""
CREATE MACRO u(key, salt) AS (hash(key, salt, {SEED}) % 1000000007)::DOUBLE / 1000000007;
CREATE MACRO money(x) AS round(x, 2)::DECIMAL(18,2);

CREATE TABLE code_dim AS
SELECT code_rank, code, category, is_high_cost,
       money(price_low + (price_high - price_low) * u(code_rank, 1)) AS list_price,
       (0.5 + 1.5 * u(code_rank, 2)) * CASE WHEN is_high_cost THEN 1.6 ELSE 1 END AS denial_factor,
       1.0 / pow(code_rank + 3, 1.05) AS weight
FROM code_rows;

-- weighted pick tables: bucket b of BUCKETS maps to one row by cumulative weight
CREATE TABLE code_bucket AS
WITH cumulative AS (
  SELECT code_rank, coalesce(lag(running) OVER (ORDER BY code_rank), 0) AS low, running AS high,
         sum(weight) OVER () AS total
  FROM (SELECT *, sum(weight) OVER (ORDER BY code_rank) AS running FROM code_dim))
SELECT b.range AS bucket, c.code_rank FROM range({BUCKETS}) b JOIN cumulative c
  ON b.range::DOUBLE / {BUCKETS} >= c.low / c.total AND b.range::DOUBLE / {BUCKETS} < c.high / c.total;
CREATE TABLE high_code_bucket AS
WITH high AS (SELECT * FROM code_dim WHERE is_high_cost),
cumulative AS (
  SELECT code_rank, coalesce(lag(running) OVER (ORDER BY code_rank), 0) AS low, running AS high,
         sum(weight) OVER () AS total
  FROM (SELECT *, sum(weight) OVER (ORDER BY code_rank) AS running FROM high))
SELECT b.range AS bucket, c.code_rank FROM range({BUCKETS}) b JOIN cumulative c
  ON b.range::DOUBLE / {BUCKETS} >= c.low / c.total AND b.range::DOUBLE / {BUCKETS} < c.high / c.total;

CREATE TABLE organization_dim AS
SELECT organization_id, payer_key, denial_rate, allowed_ratio, filing_indicator, sends_allowed_amount, denial_profile,
       prefers_high_cost_codes, is_unitedhealthcare, is_secondary_payer, payer_id_837, payer_key = 'avalon' AS is_avalon
FROM major_rows
UNION ALL
SELECT organization_id, 'tail' AS payer_key, 0.15, 0.50, 'CI', (organization_id % 4 <> 0), 0, false, false,
       (organization_id % 25 = 0), payer_id_837, false
FROM tail_rows;
CREATE TABLE organization_bucket AS
WITH cumulative AS (
  SELECT organization_id, coalesce(lag(running) OVER (ORDER BY organization_id), 0) AS low, running AS high, sum(volume_weight) OVER () AS total
  FROM (SELECT *, sum(volume_weight) OVER (ORDER BY organization_id) AS running FROM major_rows))
SELECT b.range AS bucket, c.organization_id FROM range({BUCKETS}) b JOIN cumulative c
  ON b.range::DOUBLE / {BUCKETS} >= c.low / c.total AND b.range::DOUBLE / {BUCKETS} < c.high / c.total;
CREATE TABLE secondary_organizations AS
SELECT row_number() OVER (ORDER BY organization_id) - 1 AS secondary_index, organization_id
FROM organization_dim WHERE is_secondary_payer;

CREATE TABLE spelling_dim AS
SELECT organization_id, variant_index, payer_name, trn03_payer_id, ref_2u_payer_id,
       coalesce(lag(running) OVER (PARTITION BY organization_id ORDER BY variant_index), 0) AS low, running AS high,
       sum(variant_weight) OVER (PARTITION BY organization_id) AS total
FROM (SELECT *, sum(variant_weight) OVER (PARTITION BY organization_id ORDER BY variant_index) AS running
      FROM spelling_rows);
CREATE TABLE spelling_bucket AS
SELECT s.organization_id, b.range AS bucket, s.variant_index
FROM range({VARIANT_BUCKETS}) b JOIN spelling_dim s
  ON b.range::DOUBLE / {VARIANT_BUCKETS} >= s.low / s.total AND b.range::DOUBLE / {VARIANT_BUCKETS} < s.high / s.total;
CREATE TABLE name_837_count AS SELECT organization_id, count(*) AS name_count FROM name_837_rows GROUP BY 1;

CREATE TABLE denial_reason_bucket AS
WITH cumulative AS (
  SELECT denial_profile, group_code, reason_code,
         coalesce(lag(running) OVER (PARTITION BY denial_profile ORDER BY group_code, reason_code), 0) AS low, running AS high,
         sum(weight) OVER (PARTITION BY denial_profile) AS total
  FROM (SELECT *, sum(weight) OVER (PARTITION BY denial_profile ORDER BY group_code, reason_code) AS running
        FROM denial_reason_rows))
SELECT c.denial_profile, b.range AS bucket, c.group_code, c.reason_code FROM range(1000) b JOIN cumulative c
  ON b.range::DOUBLE / 1000 >= c.low / c.total AND b.range::DOUBLE / 1000 < c.high / c.total;
"""

# One row per underlying claim (one patient control number).
BASE_SQL = f"""
CREATE TABLE base AS
WITH drawn AS (
  SELECT range AS base_id,
         u(range, 1) < {LONG_TAIL_VOLUME_SHARE} AS is_long_tail,
         {LONG_TAIL_ORGANIZATION_ID_START} + floor(getvariable('long_tail_count') * pow(u(range, 2), 2.2))::INT AS tail_org,
         floor(u(range, 3) * {BUCKETS})::INT AS org_bucket,
         DATE '2020-11-20' + floor(2197 * pow(u(range, 4), 0.85))::INT AS service_date,
         u(range, 5) AS line_draw, u(range, 6) AS lag_draw
  FROM range(getvariable('base_claims')))
SELECT d.base_id, CASE WHEN d.is_long_tail THEN d.tail_org ELSE ob.organization_id END AS organization_id,
       d.service_date, d.service_date + 1 + floor(u(d.base_id, 7) * 5)::INT AS submission_date,
       CASE WHEN d.line_draw < 0.30 THEN 1 WHEN d.line_draw < 0.55 THEN 2 WHEN d.line_draw < 0.75 THEN 3
            WHEN d.line_draw < 0.87 THEN 4 WHEN d.line_draw < 0.95 THEN 5 ELSE 6 END AS line_count,
       d.lag_draw
FROM drawn d JOIN organization_bucket ob ON ob.bucket = d.org_bucket;

-- line procedure codes and charges are fixed per (claim, line): every 835 / 837 event of the claim repeats them
CREATE TABLE base_line AS
WITH lines AS (
  SELECT base_id, organization_id, line_number, base_id * 8 + line_number AS line_key
  FROM (SELECT base_id, organization_id, unnest(range(1, line_count + 1)) AS line_number FROM base))
SELECT l.base_id, l.line_number, l.line_key, cd.code_rank, cd.code AS procedure_code, cd.is_high_cost,
       cd.denial_factor AS code_denial_factor,
       money(cd.list_price * (0.9 + 0.2 * u(l.line_key, 30))) AS charge
FROM lines l JOIN organization_dim o USING (organization_id)
JOIN code_bucket cb ON cb.bucket = floor(u(l.line_key, 31) * {BUCKETS})::INT
JOIN high_code_bucket hb ON hb.bucket = floor(u(l.line_key, 32) * {BUCKETS})::INT
JOIN code_dim cd ON cd.code_rank = CASE WHEN o.prefers_high_cost_codes AND u(l.line_key, 33) < 0.6
                                        THEN hb.code_rank ELSE cb.code_rank END;

CREATE TABLE claim_profile AS
SELECT b.*, o.payer_key, o.is_avalon, o.denial_rate, o.is_unitedhealthcare, o.denial_profile, o.allowed_ratio,
       o.filing_indicator, o.sends_allowed_amount,
       b.submission_date + CASE WHEN o.filing_indicator = 'MC' THEN 25 ELSE 10 END + floor(b.lag_draw * 30)::INT
         AS payment_date,
       first_line.code_denial_factor, first_line.is_high_cost AS first_line_high_cost,
       total.claim_charge
FROM base b JOIN organization_dim o USING (organization_id)
JOIN base_line first_line ON first_line.base_id = b.base_id AND first_line.line_number = 1
JOIN (SELECT base_id, sum(charge) AS claim_charge FROM base_line GROUP BY 1) total ON total.base_id = b.base_id;
"""

# One row per 835 claim payment event. kind: P first adjudication, R reversal, C correction, S secondary payer,
# A paid after appeal, M mass reversal (June 2026).
EVENT_SQL = f"""
CREATE TABLE first_adjudication AS
SELECT c.*,
       CASE WHEN u(c.base_id, 40) < least(0.95, 0.88 * c.code_denial_factor * c.denial_rate
                                              * (0.9 + 0.2 * (year(c.payment_date) - 2021) / 5.0)) THEN '4'
            WHEN u(c.base_id, 41) < 0.010 THEN '19'
            WHEN u(c.base_id, 41) < 0.015 THEN '23'
            ELSE '1' END AS status,
       u(c.base_id, 42) < 0.30 AS has_patient_responsibility,
       u(c.base_id, 43) < 0.03 AS is_short_paid,
       u(c.base_id, 44) < 0.07 AS denial_pays_first_line,
       u(c.base_id, 45) < 0.35 AS denial_at_claim_level,
       date_diff('month', DATE '2024-11-01', c.payment_date) AS months_since_2024_11
FROM claim_profile c
WHERE c.payment_date BETWEEN DATE '{FIRST_PAYMENT_DATE}' AND DATE '{LAST_DATA_DATE}';

CREATE TABLE reversal_plan AS
SELECT base_id,
       is_avalon AND status = '1' AND claim_charge >= 500
         AND payment_date BETWEEN DATE '2024-01-01' AND DATE '2026-05-15' AND u(base_id, 50) < 0.97 AS mass_reversed,
       status = '1' AND u(base_id, 51) < CASE
         WHEN is_unitedhealthcare AND months_since_2024_11 < 0 THEN 0.12
         WHEN is_unitedhealthcare THEN greatest(0.03, 0.40 - 0.37 * months_since_2024_11 / 22.0)
         WHEN months_since_2024_11 < 0 THEN 0.03
         ELSE 0.035 + 0.05 * months_since_2024_11 / 24.0 END AS reversed,
       payment_date + 25 + floor(u(base_id, 52) * 50)::INT AS reversal_date,
       DATE '2026-06-01' + floor(u(base_id, 53) * 29)::INT AS mass_reversal_date
FROM first_adjudication;

CREATE TABLE event AS
WITH events AS (
  SELECT base_id, 'P' AS kind, 0 AS kind_code, status, payment_date AS event_date, organization_id, 0 AS version, 1 AS sign
  FROM first_adjudication
  UNION ALL
  SELECT f.base_id, 'M', 5, '22', r.mass_reversal_date, f.organization_id, 0, -1
  FROM first_adjudication f JOIN reversal_plan r USING (base_id) WHERE r.mass_reversed
  UNION ALL
  SELECT f.base_id, 'R', 1, '22', r.reversal_date, f.organization_id, 0, -1
  FROM first_adjudication f JOIN reversal_plan r USING (base_id) WHERE r.reversed AND NOT r.mass_reversed
  UNION ALL
  SELECT f.base_id, 'C', 2, '1', r.reversal_date + floor(u(f.base_id, 54) * 6)::INT, f.organization_id, 1, 1
  FROM first_adjudication f JOIN reversal_plan r USING (base_id) WHERE r.reversed AND NOT r.mass_reversed
  UNION ALL
  SELECT f.base_id, 'S', 3, '2', f.payment_date + 10 + floor(u(f.base_id, 55) * 25)::INT, s.organization_id, 0, 1
  FROM first_adjudication f
  JOIN secondary_organizations s ON s.secondary_index = hash(f.base_id, 56) % (SELECT count(*) FROM secondary_organizations)
  WHERE f.status IN ('1', '19') AND f.has_patient_responsibility AND u(f.base_id, 57) < 0.25
  UNION ALL
  SELECT base_id, 'A', 4, '1', payment_date + 40 + floor(u(base_id, 58) * 80)::INT, organization_id, 1, 1
  FROM first_adjudication WHERE status = '4' AND u(base_id, 59) < 0.25)
SELECT e.*, e.base_id * 8 + e.kind_code AS event_id
FROM events e WHERE e.event_date <= DATE '{LAST_DATA_DATE}';
"""

# Line economics per event. Amounts are positive here; sign flips reversals at the end.
LINE_SQL = """
CREATE TABLE line_economics AS
WITH joined AS (
  SELECT e.event_id, e.base_id, e.kind, e.status, e.event_date, e.version, e.sign, e.organization_id AS event_org,
         f.organization_id AS claim_org, f.allowed_ratio, f.sends_allowed_amount, f.denial_profile, f.is_unitedhealthcare,
         f.has_patient_responsibility, f.is_short_paid, f.denial_pays_first_line, f.denial_at_claim_level,
         f.payment_date AS first_payment_date,
         l.line_number, l.line_key, l.procedure_code, l.charge, l.code_denial_factor,
         l.line_key * 2 + e.version AS economics_key
  FROM event e JOIN first_adjudication f USING (base_id) JOIN base_line l USING (base_id)),
priced AS (
  SELECT j.*,
         money(j.charge * least(0.98, j.allowed_ratio * (0.8 + 0.4 * u(j.economics_key, 60)))) AS allowed_full,
         0.10 + 0.25 * u(j.base_id, 61) AS patient_share,
         CASE WHEN u(j.base_id, 62) < 0.40 THEN '1' WHEN u(j.base_id, 62) < 0.85 THEN '2' ELSE '3' END AS pr_reason,
         0.15 + 0.45 * u(j.base_id * 2 + j.version, 63) AS short_pay_fraction,
         CASE WHEN u(j.base_id, 64) < 0.35 THEN 'OA' WHEN u(j.base_id, 64) < 0.70 THEN 'CO' ELSE 'CO' END
           AS short_pay_group,
         CASE WHEN u(j.base_id, 64) < 0.35 THEN '23' WHEN u(j.base_id, 64) < 0.70 THEN '59' ELSE '253' END
           AS short_pay_reason,
         u(j.base_id, 65) < 0.5 AS short_pay_at_claim_level,
         -- denial: on a denied claim payment every line (except a paid first line), on paid claims a few lines
         CASE WHEN j.status IN ('4', '23') THEN NOT (j.status = '4' AND j.denial_pays_first_line AND j.line_number = 1)
              WHEN j.kind IN ('P', 'R', 'M', 'C', 'A') THEN u(j.economics_key, 66) < 0.035 * j.code_denial_factor
              ELSE false END AS line_denied,
         u(j.line_key, 67) < 0.20 AS second_denial_reason,
         CASE WHEN j.is_unitedhealthcare AND year(j.first_payment_date) = 2026 AND u(j.base_id, 68) < 0.30
              THEN 'forced_197' ELSE '' END AS denial_override
  FROM joined j),
reasons AS (
  SELECT p.*,
         CASE WHEN p.denial_override <> '' THEN 'CO' WHEN p.status = '23' THEN 'CO' ELSE d1.group_code END AS denial_group,
         CASE WHEN p.denial_override <> '' THEN '197' WHEN p.status = '23' THEN '109' ELSE d1.reason_code END AS denial_reason,
         d2.group_code AS second_denial_group, d2.reason_code AS second_denial_reason_code
  FROM priced p
  JOIN denial_reason_bucket d1 ON d1.denial_profile = p.denial_profile
       AND d1.bucket = floor(u(CASE WHEN p.status IN ('4', '23') THEN p.base_id ELSE p.economics_key END, 69) * 1000)::INT
  JOIN denial_reason_bucket d2 ON d2.denial_profile = p.denial_profile AND d2.bucket = floor(u(p.line_key, 70) * 1000)::INT)
SELECT r.*,
       -- primary economics (P / R / M / C / A)
       CASE WHEN r.line_denied THEN 0 ELSE r.allowed_full END AS allowed,
       CASE WHEN NOT r.line_denied AND r.has_patient_responsibility THEN money(r.allowed_full * r.patient_share)
            ELSE 0 END AS patient_responsibility,
       CASE WHEN NOT r.line_denied AND r.is_short_paid AND (r.status = '1' OR r.kind IN ('R', 'M'))
            THEN money((r.allowed_full - CASE WHEN r.has_patient_responsibility THEN money(r.allowed_full * r.patient_share)
                                              ELSE 0 END) * r.short_pay_fraction)
            ELSE 0 END AS short_pay
FROM reasons r;

CREATE TABLE line_amounts AS
SELECT e.*,
       CASE WHEN kind = 'S' THEN 0 WHEN line_denied THEN 0 ELSE charge - allowed END AS adj_contractual,
       CASE WHEN kind = 'S' THEN 0 ELSE patient_responsibility END AS adj_patient_responsibility,
       CASE WHEN kind = 'S' THEN 0 WHEN short_pay_at_claim_level THEN 0 ELSE short_pay END AS adj_short_pay_line,
       CASE WHEN kind = 'S' THEN 0 WHEN short_pay_at_claim_level THEN short_pay ELSE 0 END AS adj_short_pay_claim,
       CASE WHEN kind = 'S' OR NOT line_denied THEN 0
            WHEN status IN ('4', '23') AND denial_at_claim_level THEN 0
            WHEN second_denial_reason THEN money(charge * 0.7) ELSE charge END AS adj_denial_line,
       CASE WHEN kind = 'S' OR NOT line_denied OR (status IN ('4', '23') AND denial_at_claim_level) THEN 0
            WHEN second_denial_reason THEN charge - money(charge * 0.7) ELSE 0 END AS adj_second_denial_line,
       CASE WHEN kind <> 'S' AND line_denied AND status IN ('4', '23') AND denial_at_claim_level THEN charge ELSE 0 END
         AS adj_denial_claim,
       -- secondary payer: pays 80% of the primary's patient responsibility
       CASE WHEN kind = 'S' THEN charge - patient_responsibility ELSE 0 END AS adj_prior_payer,
       CASE WHEN kind = 'S' THEN patient_responsibility - money(patient_responsibility * 0.8) ELSE 0 END
         AS adj_secondary_patient_responsibility
FROM line_economics e;

CREATE TABLE line_final AS
SELECT a.*,
       a.charge - a.adj_contractual - a.adj_patient_responsibility - a.adj_short_pay_line - a.adj_short_pay_claim
         - a.adj_denial_line - a.adj_second_denial_line - a.adj_denial_claim - a.adj_prior_payer
         - a.adj_secondary_patient_responsibility AS paid,
       a.adj_patient_responsibility + a.adj_secondary_patient_responsibility
         + CASE WHEN a.denial_group = 'PR' THEN a.adj_denial_line + a.adj_denial_claim ELSE 0 END
         + CASE WHEN a.second_denial_group = 'PR' THEN a.adj_second_denial_line ELSE 0 END AS line_patient_responsibility,
       CASE WHEN a.line_denied AND a.kind <> 'S' THEN NULL
            WHEN a.kind = 'S' THEN a.patient_responsibility
            WHEN NOT a.sends_allowed_amount OR u(a.economics_key, 71) < 0.02 THEN NULL
            ELSE a.allowed END AS allowed_reported
FROM line_amounts a;
"""

CLAIM_SQL = f"""
CREATE TABLE event_spelling AS
SELECT e.event_id, s.payer_name, s.trn03_payer_id, s.ref_2u_payer_id, s.organization_id, s.variant_index
FROM event e
JOIN spelling_bucket sb ON sb.organization_id = e.organization_id AND sb.bucket = floor(u(e.event_id, 80) * {VARIANT_BUCKETS})::INT
JOIN spelling_dim s ON s.organization_id = sb.organization_id AND s.variant_index = sb.variant_index;

CREATE TABLE claim_totals AS
SELECT event_id, sum(charge) AS charge, sum(paid) AS paid, sum(line_patient_responsibility) AS patient_responsibility,
       sum(adj_short_pay_claim) AS short_pay_claim, sum(adj_denial_claim) AS denial_claim,
       any_value(short_pay_group) AS short_pay_group, any_value(short_pay_reason) AS short_pay_reason,
       any_value(denial_group) FILTER (WHERE adj_denial_claim > 0) AS denial_group,
       any_value(denial_reason) FILTER (WHERE adj_denial_claim > 0) AS denial_reason
FROM line_final GROUP BY 1;

CREATE TABLE claim_staging AS
SELECT e.event_id, e.base_id, e.kind, e.status, e.event_date, e.sign, e.organization_id,
       es.payer_name, es.trn03_payer_id, es.ref_2u_payer_id,
       'PM' || lpad(es.organization_id::VARCHAR, 4, '0') || lpad(es.variant_index::VARCHAR, 3, '0') || '-'
         || strftime(e.event_date, '%Y%m%d') AS payment_uid,
       e.sign * t.charge AS clp03, e.sign * t.paid AS clp04, e.sign * t.patient_responsibility AS clp05,
       t.short_pay_claim, t.denial_claim, t.short_pay_group, t.short_pay_reason, t.denial_group, t.denial_reason,
       f.service_date, f.submission_date, o.filing_indicator
FROM event e JOIN event_spelling es USING (event_id) JOIN claim_totals t USING (event_id)
JOIN first_adjudication f USING (base_id) JOIN organization_dim o ON o.organization_id = e.organization_id;

CREATE TABLE payment_835 AS
SELECT payment_uid,
       'F835-' || substr(payment_uid, 3) AS file_id,
       CASE WHEN sum(clp04) > 0 THEN 'I' ELSE 'H' END AS bpr01_transaction_handling,
       sum(clp04)::DECIMAL(18,2) AS bpr02_total_paid,
       CASE WHEN sum(clp04) < 0 THEN 'D' ELSE 'C' END AS bpr03_credit_debit,
       CASE WHEN sum(clp04) = 0 THEN 'NON' WHEN u(hash(payment_uid), 90) < 0.12 THEN 'CHK' ELSE 'ACH' END
         AS bpr04_payment_method,
       any_value(event_date) AS bpr16_effective_date,
       lpad((hash(payment_uid, 91) % 10000000000)::VARCHAR, 10, '0') AS trn02_check_eft_number,
       any_value(trn03_payer_id) AS trn03_payer_id,
       any_value(event_date) - 2 AS dtm405_production_date,
       any_value(payer_name) AS n1_pr_payer_name,
       any_value(ref_2u_payer_id) AS ref_2u_payer_id,
       'MOCK CLINICAL LABORATORY' AS n1_pe_payee_name, '1234567893' AS n1_pe_payee_id,
       '941234567' AS ref_tj_payee_tax_id,
       strftime(any_value(event_date) + 3, '%Y-%m') AS received_month
FROM claim_staging GROUP BY payment_uid;

CREATE TABLE claim_835 AS
SELECT 'CP' || c.event_id AS claim_payment_uid, c.payment_uid, p.file_id,
       (row_number() OVER (PARTITION BY c.payment_uid ORDER BY c.event_id))::INTEGER AS clp_ord_in_txn,
       'L' || lpad(((c.base_id * 7919 + 104729) % 10000000000)::VARCHAR, 10, '0') AS clp01_patient_control_number,
       c.status AS clp02_claim_status, c.clp03::DECIMAL(18,2) AS clp03_total_charge,
       c.clp04::DECIMAL(18,2) AS clp04_total_paid,
       (CASE WHEN c.clp05 = 0 THEN NULL ELSE c.clp05 END)::DECIMAL(18,2) AS clp05_patient_responsibility,
       c.filing_indicator AS clp06_filing_indicator,
       '2' || lpad((hash(c.event_id, 92) % 10000000000000)::VARCHAR, 13, '0') AS clp07_payer_claim_control_number,
       '81' AS clp08_facility_type, CASE WHEN c.kind IN ('C', 'A') THEN '7' ELSE '1' END AS clp09_frequency_code,
       {sql_string_list(LAST_NAMES)}[(1 + hash(c.base_id, 93) % {len(LAST_NAMES)})::BIGINT] AS nm1_qc_patient_last_name,
       {sql_string_list(FIRST_NAMES)}[(1 + hash(c.base_id, 94) % {len(FIRST_NAMES)})::BIGINT] AS nm1_qc_patient_first_name,
       'MBR' || lpad((hash(c.base_id, 95) % 1000000000)::VARCHAR, 9, '0') AS nm1_qc_patient_id,
       CASE WHEN u(c.base_id, 96) < 0.1 THEN {sql_string_list(LAST_NAMES)}[(1 + hash(c.base_id, 97) % {len(LAST_NAMES)})::BIGINT] END
         AS nm1_il_insured_last_name,
       CASE WHEN u(c.base_id, 96) < 0.1 THEN {sql_string_list(FIRST_NAMES)}[(1 + hash(c.base_id, 98) % {len(FIRST_NAMES)})::BIGINT] END
         AS nm1_il_insured_first_name,
       CASE WHEN u(c.base_id, 96) < 0.1 THEN 'SUB' || lpad((hash(c.base_id, 99) % 1000000000)::VARCHAR, 9, '0') END
         AS nm1_il_insured_id,
       CASE WHEN u(c.event_id, 100) < 0.7 THEN '1234567893' END AS nm1_82_rendering_provider_id,
       CASE WHEN u(c.base_id, 101) < 0.3 THEN 'GRP' || (hash(c.base_id, 102) % 100000)::VARCHAR END AS ref_1l_group_number,
       CAST(NULL AS VARCHAR) AS ref_ce_class_of_contract, CAST(NULL AS VARCHAR) AS ref_ea_medical_record_number,
       c.service_date AS dtm232_statement_from_date, c.service_date AS dtm233_statement_to_date,
       c.submission_date + 2 AS dtm050_received_date,
       CAST(NULL AS DECIMAL(18,2)) AS amt_au_coverage_amount,
       CASE WHEN c.filing_indicator = 'MB' AND u(c.event_id, 103) < 0.15 THEN ['MA01']
            WHEN c.status = '4' AND u(c.event_id, 103) < 0.25 THEN ['MA130'] END::VARCHAR[] AS moa_remark_codes,
       c.payer_name AS n1_pr_payer_name, c.ref_2u_payer_id, c.trn03_payer_id,
       p.trn02_check_eft_number, p.bpr04_payment_method, p.bpr16_effective_date, p.dtm405_production_date,
       p.received_month,
       -- carried for the adjustment table, dropped on write
       c.event_id, c.sign, c.short_pay_claim, c.denial_claim, c.short_pay_group, c.short_pay_reason,
       c.denial_group, c.denial_reason
FROM claim_staging c JOIN payment_835 p USING (payment_uid);
"""

LINE_835_SQL = f"""
CREATE TABLE line_835 AS
SELECT 'SP' || l.event_id || '-' || l.line_number AS service_payment_uid, c.claim_payment_uid, c.file_id,
       l.line_number::INTEGER AS svc_ord_in_claim, 'HC' AS svc01_1_qualifier, l.procedure_code AS svc01_2_procedure_code,
       CASE WHEN u(l.line_key, 110) < 0.08 THEN ['QW'] WHEN u(l.line_key, 110) < 0.10 THEN ['90'] END::VARCHAR[]
         AS svc01_modifiers,
       (c.sign * l.charge)::DECIMAL(18,2) AS svc02_charge, (c.sign * l.paid)::DECIMAL(18,2) AS svc03_paid,
       (c.sign * 1)::DECIMAL(18,4) AS svc05_units_paid,
       CAST(NULL AS VARCHAR) AS svc06_2_procedure_code, CAST(NULL AS DECIMAL(18,4)) AS svc07_original_units,
       'LI' || l.line_key AS ref_6r_line_item_control_number, CAST(NULL AS VARCHAR) AS ref_0k_policy_form_id,
       f.service_date AS dtm472_service_date,
       (c.sign * l.allowed_reported)::DECIMAL(18,2) AS amt_b6_allowed_amount,
       CASE WHEN l.line_denied AND l.kind <> 'S' THEN [{sql_string_list(LINE_REMARK_CODES)}[(1 + hash(l.line_key, 111) % {len(LINE_REMARK_CODES)})::BIGINT]] END::VARCHAR[]
         AS lq_remark_codes,
       c.clp01_patient_control_number, c.clp02_claim_status, c.clp07_payer_claim_control_number,
       c.n1_pr_payer_name, c.trn03_payer_id, c.bpr16_effective_date, c.received_month,
       l.event_id, l.line_number, l.line_denied, l.kind, l.status,
       l.adj_contractual, l.adj_patient_responsibility, l.pr_reason, l.adj_short_pay_line, l.short_pay_group,
       l.short_pay_reason, l.adj_denial_line, l.denial_group, l.denial_reason, l.adj_second_denial_line,
       l.second_denial_group, l.second_denial_reason_code, l.adj_prior_payer, l.adj_secondary_patient_responsibility
FROM line_final l JOIN claim_835 c USING (event_id) JOIN first_adjudication f USING (base_id);
"""

ADJUSTMENT_SQL = """
CREATE TABLE adjustment_staging AS
WITH unpivoted AS (
  SELECT l.*, unnest([
    {'adjustment_kind': 1, 'cas_group_code': 'CO', 'cas_reason_code': '45', 'amount': l.adj_contractual},
    {'adjustment_kind': 2, 'cas_group_code': 'PR', 'cas_reason_code': l.pr_reason, 'amount': l.adj_patient_responsibility},
    {'adjustment_kind': 3, 'cas_group_code': l.short_pay_group, 'cas_reason_code': l.short_pay_reason, 'amount': l.adj_short_pay_line},
    {'adjustment_kind': 4, 'cas_group_code': l.denial_group, 'cas_reason_code': l.denial_reason, 'amount': l.adj_denial_line},
    {'adjustment_kind': 5, 'cas_group_code': l.second_denial_group, 'cas_reason_code': l.second_denial_reason_code, 'amount': l.adj_second_denial_line},
    {'adjustment_kind': 6, 'cas_group_code': 'OA', 'cas_reason_code': '23', 'amount': l.adj_prior_payer},
    {'adjustment_kind': 7, 'cas_group_code': 'PR', 'cas_reason_code': '2', 'amount': l.adj_secondary_patient_responsibility}
  ]) AS adjustment
  FROM line_835 l),
line_level AS (
  SELECT *, adjustment.adjustment_kind AS adjustment_kind, adjustment.cas_group_code AS cas_group_code,
         adjustment.cas_reason_code AS cas_reason_code, adjustment.amount AS amount
  FROM unpivoted WHERE adjustment.amount <> 0)
SELECT 'LINE' AS adj_level, claim_payment_uid, service_payment_uid, file_id, adjustment_kind, cas_group_code,
       cas_reason_code, (CASE WHEN clp02_claim_status = '22' THEN -amount ELSE amount END)::DECIMAL(18,2) AS cas_amount,
       svc01_2_procedure_code, dtm472_service_date, lq_remark_codes, clp01_patient_control_number, clp02_claim_status,
       clp07_payer_claim_control_number, n1_pr_payer_name, trn03_payer_id, bpr16_effective_date, received_month
FROM line_level
UNION ALL
SELECT 'CLAIM', c.claim_payment_uid, NULL, c.file_id, c.k.adjustment_kind, c.k.cas_group_code, c.k.cas_reason_code,
       (c.sign * c.k.amount)::DECIMAL(18,2), NULL, NULL, NULL, c.clp01_patient_control_number, c.clp02_claim_status,
       c.clp07_payer_claim_control_number, c.n1_pr_payer_name, c.trn03_payer_id, c.bpr16_effective_date,
       c.received_month
FROM (SELECT *, unnest([
        {'adjustment_kind': 3, 'cas_group_code': short_pay_group, 'cas_reason_code': short_pay_reason, 'amount': short_pay_claim},
        {'adjustment_kind': 4, 'cas_group_code': denial_group, 'cas_reason_code': denial_reason, 'amount': denial_claim}
      ]) AS k FROM claim_835) c
WHERE c.k.amount <> 0;

CREATE TABLE adjustment_835 AS
SELECT 'AD' || substr(claim_payment_uid, 3) || '-' || coalesce(split_part(service_payment_uid, '-', 2), '0') || '-'
         || adjustment_kind AS adj_uid,
       adj_level, claim_payment_uid, service_payment_uid, file_id,
       (CASE cas_group_code WHEN 'CO' THEN 1 WHEN 'PR' THEN 2 WHEN 'OA' THEN 3 ELSE 4 END)::INTEGER AS cas_ordinal,
       (row_number() OVER (PARTITION BY claim_payment_uid, service_payment_uid, cas_group_code
                           ORDER BY adjustment_kind))::SMALLINT AS triplet_index,
       cas_group_code, cas_reason_code, cas_amount,
       CAST(NULL AS DECIMAL(18,4)) AS cas_quantity,
       svc01_2_procedure_code, dtm472_service_date, lq_remark_codes::VARCHAR[] AS lq_remark_codes,
       clp01_patient_control_number, clp02_claim_status, clp07_payer_claim_control_number, n1_pr_payer_name,
       trn03_payer_id, bpr16_effective_date, received_month
FROM adjustment_staging;
"""

# 837 claims: original (submitted on/after the first delivered 837 file), replacement after a denial or at random,
# secondary-payer claim, void.
CLAIM_837_SQL = f"""
CREATE TABLE claim_837_staging AS
WITH claims AS (
  SELECT c.base_id, 0 AS kind_code, c.submission_date AS bht04, '1' AS frequency, 'P' AS sequence, c.organization_id
  FROM claim_profile c
  UNION ALL
  SELECT c.base_id, 1, c.submission_date + 10 + floor(u(c.base_id, 120) * 30)::INT, '7', 'P', c.organization_id
  FROM claim_profile c WHERE u(c.base_id, 121) < 0.04
  UNION ALL
  SELECT e.base_id, 2, f.payment_date + 5 + floor(u(e.base_id, 122) * 20)::INT, '7', 'P', f.organization_id
  FROM event e JOIN first_adjudication f USING (base_id) WHERE e.kind = 'A'
  UNION ALL
  SELECT e.base_id, 3, f.payment_date + 3 + floor(u(e.base_id, 123) * 5)::INT, '1', 'S', e.organization_id
  FROM event e JOIN first_adjudication f USING (base_id) WHERE e.kind = 'S'
  UNION ALL
  SELECT c.base_id, 4, c.submission_date + 5 + floor(u(c.base_id, 124) * 25)::INT, '8', 'P', c.organization_id
  FROM claim_profile c WHERE u(c.base_id, 125) < 0.008)
SELECT cl.*, cl.base_id * 8 + cl.kind_code AS claim_key, n.payer_name_837, o.payer_id_837, o.filing_indicator,
       p.service_date, p.line_count, p.claim_charge
FROM claims cl
JOIN claim_profile p USING (base_id)
JOIN organization_dim o ON o.organization_id = cl.organization_id
JOIN name_837_count nc ON nc.organization_id = cl.organization_id
JOIN name_837_rows n ON n.organization_id = cl.organization_id
     AND n.name_index = CASE WHEN u(cl.base_id, 126) < 0.7 THEN 0 ELSE hash(cl.base_id, 127) % nc.name_count END
WHERE cl.bht04 BETWEEN DATE '{FIRST_SUBMISSION_DATE}' AND DATE '{LAST_DATA_DATE}';

CREATE TABLE claim_837 AS
SELECT 'CL' || s.claim_key AS claim_uid,
       'F837-' || strftime(s.bht04, '%Y%m%d') || '-' || (s.claim_key % 4)::VARCHAR AS file_id,
       s.bht04 AS bht04_date,
       'L' || lpad(((s.base_id * 7919 + 104729) % 10000000000)::VARCHAR, 10, '0') AS clm01_patient_control_number,
       s.claim_charge::DECIMAL(18,2) AS clm02_total_charge, '81' AS clm05_1_place_of_service,
       s.frequency AS clm05_3_frequency_code, s.line_count::INTEGER AS line_count, s.sequence AS sbr01_payer_resp_seq,
       CASE WHEN u(s.base_id, 101) < 0.3 THEN 'GRP' || (hash(s.base_id, 102) % 100000)::VARCHAR END AS sbr03_group_number,
       s.filing_indicator AS sbr09_filing_indicator, s.payer_name_837 AS nm1_pr_payer_name,
       s.payer_id_837 AS nm1_pr_payer_id,
       {sql_string_list(LAST_NAMES)}[(1 + hash(s.base_id, 97) % {len(LAST_NAMES)})::BIGINT] AS nm1_il_subscriber_last_name,
       {sql_string_list(FIRST_NAMES)}[(1 + hash(s.base_id, 98) % {len(FIRST_NAMES)})::BIGINT] AS nm1_il_subscriber_first_name,
       'MBR' || lpad((hash(s.base_id, 95) % 1000000000)::VARCHAR, 9, '0') AS nm1_il_subscriber_id,
       DATE '1940-01-01' + (hash(s.base_id, 128) % 28000)::INT AS dmg_il_subscriber_birth_date,
       CASE WHEN hash(s.base_id, 129) % 2 = 0 THEN 'F' ELSE 'M' END AS dmg_il_subscriber_gender,
       CASE WHEN u(s.base_id, 130) < 0.2 THEN {sql_string_list(LAST_NAMES)}[(1 + hash(s.base_id, 93) % {len(LAST_NAMES)})::BIGINT] END
         AS nm1_qc_patient_last_name,
       CASE WHEN u(s.base_id, 130) < 0.2 THEN {sql_string_list(FIRST_NAMES)}[(1 + hash(s.base_id, 94) % {len(FIRST_NAMES)})::BIGINT] END
         AS nm1_qc_patient_first_name,
       CASE WHEN u(s.base_id, 130) < 0.2 THEN DATE '2005-01-01' + (hash(s.base_id, 131) % 6500)::INT END
         AS dmg_qc_patient_birth_date,
       CASE WHEN u(s.base_id, 130) < 0.2 THEN CASE WHEN hash(s.base_id, 132) % 2 = 0 THEN 'F' ELSE 'M' END END
         AS dmg_qc_patient_gender,
       'MOCK CLINICAL LABORATORY' AS nm1_85_billing_provider_name, '1234567893' AS nm1_85_billing_provider_npi,
       '941234567' AS ref_ei_billing_provider_tax_id,
       {sql_string_list(LAST_NAMES)}[(1 + hash(s.base_id, 133) % {len(LAST_NAMES)})::BIGINT] AS nm1_dn_referring_provider_last_name,
       {sql_string_list(FIRST_NAMES)}[(1 + hash(s.base_id, 134) % {len(FIRST_NAMES)})::BIGINT] AS nm1_dn_referring_provider_first_name,
       '1' || lpad((hash(s.base_id, 135) % 1000)::VARCHAR, 9, '0') AS nm1_dn_referring_provider_npi,
       CAST(NULL AS VARCHAR) AS nm1_77_service_facility_name, CAST(NULL AS VARCHAR) AS nm1_77_service_facility_npi,
       '05D1234567' AS ref_x4_clia_number,
       CASE WHEN s.frequency IN ('7', '8') THEN '2' || lpad((hash(s.base_id * 8, 92) % 10000000000000)::VARCHAR, 13, '0') END
         AS ref_f8_original_reference_number,
       CASE WHEN u(s.base_id, 136) < 0.05 THEN 'PA' || (hash(s.base_id, 137) % 1000000)::VARCHAR END
         AS ref_g1_prior_authorization_number,
       CAST(NULL AS VARCHAR) AS ref_d9_claim_identifier,
       {sql_string_list(DIAGNOSIS_CODES)}[(1 + hash(s.base_id, 138) % {len(DIAGNOSIS_CODES)})::BIGINT] AS hi_abk_principal_diagnosis_code,
       list_distinct([{sql_string_list(DIAGNOSIS_CODES)}[(1 + hash(s.base_id, 138) % {len(DIAGNOSIS_CODES)})::BIGINT],
                      {sql_string_list(DIAGNOSIS_CODES)}[(1 + hash(s.base_id, 139) % {len(DIAGNOSIS_CODES)})::BIGINT]])::VARCHAR[]
         AS hi_diagnosis_codes,
       strftime(s.bht04, '%Y-%m') AS received_month,
       s.claim_key, s.base_id, s.service_date
FROM claim_837_staging s;

CREATE TABLE line_837 AS
SELECT 'LN' || c.claim_key || '-' || l.line_number AS line_uid, c.claim_uid, c.file_id,
       l.line_number::INTEGER AS lx01_line_number, 'HC' AS sv101_1_qualifier, l.procedure_code AS sv101_2_procedure_code,
       CASE WHEN u(l.line_key, 110) < 0.08 THEN ['QW'] WHEN u(l.line_key, 110) < 0.10 THEN ['90'] END::VARCHAR[]
         AS sv101_modifiers,
       CAST(NULL AS VARCHAR) AS sv101_7_description, l.charge::DECIMAL(18,2) AS sv102_charge, 'UN' AS sv103_unit_basis,
       1::DECIMAL(18,4) AS sv104_units, [1]::SMALLINT[] AS sv107_dx_pointers, c.service_date AS dtp472_service_date,
       'LI' || l.line_key AS ref_6r_line_item_control_number, c.clm01_patient_control_number,
       c.clm05_1_place_of_service, c.clm05_3_frequency_code, c.bht04_date, c.nm1_pr_payer_name, c.nm1_pr_payer_id,
       c.hi_diagnosis_codes, c.received_month
FROM claim_837 c JOIN base_line l USING (base_id);
"""


def gold_column_types() -> dict[str, list[tuple[str, str]]]:
    sys.path.insert(0, str(PRODUCT_DIRECTORY))
    from jobs.build_gold import gold_columns
    return gold_columns()


def write_tables(connection, output: Path) -> dict:
    expected = gold_column_types()
    gold_directory = output / "data" / "gold"
    gold_directory.mkdir(parents=True, exist_ok=True)
    report = {}
    for table in TABLES:
        projection = ", ".join(f'CAST("{name}" AS {column_type}) AS "{name}"' for name, column_type in expected[table])
        path = gold_directory / f"gold.{table}.parquet"
        started = time.perf_counter()
        connection.execute(f"COPY (SELECT {projection} FROM {table} ORDER BY {SORT_KEYS[table]}) TO '{path}' "
                           "(FORMAT parquet, COMPRESSION zstd, ROW_GROUP_SIZE 122880)")
        written = connection.execute(f"DESCRIBE SELECT * FROM read_parquet('{path}')").fetchall()
        actual = [(name, column_type) for name, column_type, *_ in written]
        if actual != expected[table]:
            raise SystemExit(f"{table}: written columns {actual} differ from gold_schema {expected[table]}")
        rows = connection.execute(f"SELECT count(*) FROM read_parquet('{path}')").fetchone()[0]
        report[table] = {"rows": rows, "bytes": path.stat().st_size, "seconds": round(time.perf_counter() - started, 1)}
        print(f"  wrote {table}: {rows:,} rows, {path.stat().st_size / 1e6:,.0f} MB", flush=True)
    return report


def main() -> None:
    arguments = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    arguments.add_argument("--output", type=Path, default=Path(__file__).resolve().parent / "lake")
    arguments.add_argument("--base-claims", type=int, default=3_500_000,
                           help="underlying claims (patient control numbers); about 1.15 claim_835 rows each")
    arguments.add_argument("--memory-limit", default="10GB")
    options = arguments.parse_args()
    output = options.output.resolve()
    build_directory = output.parent / (output.name + ".build")
    shutil.rmtree(build_directory, ignore_errors=True)
    build_directory.mkdir(parents=True)
    shutil.rmtree(output / "data", ignore_errors=True)
    started = time.perf_counter()
    connection = duckdb.connect(str(build_directory / "build.duckdb"))
    connection.execute(f"SET memory_limit = '{options.memory_limit}'")
    connection.execute(f"SET temp_directory = '{build_directory / 'spill'}'")
    connection.execute(f"SET VARIABLE base_claims = {options.base_claims}")
    register_dimensions(connection)
    for name, sql in (("dimensions", DIMENSION_SQL), ("base claims", BASE_SQL), ("835 events", EVENT_SQL),
                      ("line economics", LINE_SQL), ("claim payments", CLAIM_SQL), ("835 lines", LINE_835_SQL),
                      ("adjustments", ADJUSTMENT_SQL), ("837 claims and lines", CLAIM_837_SQL)):
        step_started = time.perf_counter()
        connection.execute(sql)
        print(f"{name}: {time.perf_counter() - step_started:.1f} s", flush=True)
    report = write_tables(connection, output)
    connection.close()
    (output / "meta.json").write_text(json.dumps({
        "customer": CUSTOMER, "gold_version": GOLD_VERSION, "relations": [f"gold.{table}" for table in TABLES],
        "generator": {"seed": SEED, "base_claims": options.base_claims}}, indent=2) + "\n")
    shutil.rmtree(build_directory)
    total_bytes = sum(entry["bytes"] for entry in report.values())
    print(f"done in {time.perf_counter() - started:.0f} s, {total_bytes / 1e9:.2f} GB in {output}")


if __name__ == "__main__":
    main()
