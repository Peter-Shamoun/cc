"""Verify the synthetic lake's designed properties and write LAKE.md (query + result for each).

    .venv/bin/python verify_lake.py [--lake lake] [--markdown LAKE.md]
"""
from __future__ import annotations

import argparse
import json
import time
from pathlib import Path

import duckdb

HERE = Path(__file__).resolve().parent

PROPERTIES = [
    ("1. Payment months 2021-01..2026-11, every month present; submissions start 2021-07", [
        "SELECT min(bpr16_effective_date) AS first_payment, max(bpr16_effective_date) AS last_payment, "
        "count(DISTINCT date_trunc('month', bpr16_effective_date)) AS payment_months FROM gold.claim_835",
        "SELECT min(bht04_date) AS first_submission, max(bht04_date) AS last_submission, "
        "count(DISTINCT date_trunc('month', bht04_date)) AS submission_months FROM gold.claim_837",
        "SELECT count(*) AS claim_payments, count(*) FILTER (WHERE clp01_patient_control_number NOT IN "
        "(SELECT clm01_patient_control_number FROM gold.claim_837)) AS claim_payments_without_837 FROM gold.claim_835",
    ]),
    ("2. Payer identifiers are not normalized: a different distinct count per identifier", [
        "SELECT (SELECT count(DISTINCT n1_pr_payer_name) FROM gold.claim_835) AS names_835, "
        "(SELECT count(DISTINCT upper(trim(n1_pr_payer_name))) FROM gold.claim_835) AS upper_trim_names_835, "
        "(SELECT count(DISTINCT trn03_payer_id) FROM gold.claim_835) AS trn03_ids, "
        "(SELECT count(DISTINCT ref_2u_payer_id) FROM gold.claim_835) AS ref_2u_ids, "
        "(SELECT count(DISTINCT nm1_pr_payer_name) FROM gold.claim_837) AS names_837, "
        "(SELECT count(DISTINCT nm1_pr_payer_id) FROM gold.claim_837) AS payer_ids_837",
        "SELECT n1_pr_payer_name, count(*) AS claim_payments FROM gold.claim_835 WHERE n1_pr_payer_name IN "
        "('Aetna', 'Cigna', 'Humana', 'AETNA', 'CIGNA', 'HUMANA', 'UNITEDHEALTHCARE', 'United Healthcare', 'UHC') "
        "GROUP BY 1 ORDER BY 2 DESC",
        "SELECT count(*) FILTER (WHERE n1_pr_payer_name = 'Humana') AS exact_humana, "
        "count(*) FILTER (WHERE n1_pr_payer_name = 'Cigna') AS exact_cigna, "
        "count(*) FILTER (WHERE n1_pr_payer_name = 'Aetna') AS exact_aetna, "
        "count(*) FILTER (WHERE n1_pr_payer_name ILIKE '%humana%') AS ilike_humana, "
        "count(*) FILTER (WHERE n1_pr_payer_name ILIKE '%cigna%') AS ilike_cigna, "
        "count(*) FILTER (WHERE n1_pr_payer_name ILIKE '%aetna%') AS ilike_aetna FROM gold.claim_835",
        "SELECT n1_pr_payer_name, count(*) AS claim_payments FROM gold.claim_835 WHERE upper(n1_pr_payer_name) LIKE "
        "'%UNITED%' OR n1_pr_payer_name ILIKE 'uhc%' GROUP BY 1 ORDER BY 2 DESC",
    ]),
    ("3. Avalon: largest denied charge, not first by denied count or by adjustment group order", [
        "SELECT n1_pr_payer_name, count(*) AS denied_claim_payments, sum(clp03_total_charge) AS denied_charge "
        "FROM gold.claim_835 WHERE clp02_claim_status = '4' GROUP BY 1 ORDER BY denied_charge DESC LIMIT 5",
        "SELECT n1_pr_payer_name, count(*) AS denied_claim_payments, sum(clp03_total_charge) AS denied_charge "
        "FROM gold.claim_835 WHERE clp02_claim_status = '4' GROUP BY 1 ORDER BY denied_claim_payments DESC LIMIT 5",
        "SELECT n1_pr_payer_name, cas_group_code, count(*) AS adjustments, sum(cas_amount) AS adjusted "
        "FROM gold.adjustment_835 WHERE clp02_claim_status = '4' GROUP BY 1, 2 ORDER BY cas_group_code, adjusted DESC LIMIT 5",
        "SELECT n1_pr_payer_name, sum(clp03_total_charge) AS total_charge FROM gold.claim_835 "
        "WHERE n1_pr_payer_name IN (SELECT n1_pr_payer_name FROM gold.claim_835 WHERE clp02_claim_status = '4') "
        "GROUP BY 1 ORDER BY 2 DESC LIMIT 5",
    ]),
    ("4. Monthly paid below charge in every month except 2026-06", [
        "SELECT date_trunc('month', bpr16_effective_date)::DATE AS month, sum(clp03_total_charge) AS charge, "
        "sum(clp04_total_paid) AS paid FROM gold.claim_835 GROUP BY 1 HAVING sum(clp04_total_paid) >= "
        "sum(clp03_total_charge) ORDER BY 1",
        "SELECT count(*) AS months, count(*) FILTER (WHERE paid < charge) AS months_paid_below_charge FROM "
        "(SELECT date_trunc('month', bpr16_effective_date) AS month, sum(clp03_total_charge) AS charge, "
        "sum(clp04_total_paid) AS paid FROM gold.claim_835 GROUP BY 1)",
        "SELECT date_trunc('month', bpr16_effective_date)::DATE AS month, sum(clp03_total_charge) AS charge, "
        "sum(clp04_total_paid) AS paid, count(*) FILTER (WHERE clp02_claim_status = '22') AS reversals FROM gold.claim_835 "
        "WHERE bpr16_effective_date >= DATE '2026-04-01' GROUP BY 1 ORDER BY 1",
    ]),
    ("5. Reversal share (status 22 / all claim payments) by payer and half-year: UHC falls, others rise", [
        "SELECT CASE WHEN upper(n1_pr_payer_name) LIKE '%UNITED%' OR upper(n1_pr_payer_name) LIKE 'UHC%' THEN 'UHC spellings' "
        "ELSE n1_pr_payer_name END AS payer, "
        "round(avg((clp02_claim_status = '22')::INT) FILTER (WHERE bpr16_effective_date BETWEEN '2025-01-01' AND '2025-03-31'), 3) AS q1_2025, "
        "round(avg((clp02_claim_status = '22')::INT) FILTER (WHERE bpr16_effective_date BETWEEN '2025-07-01' AND '2025-09-30'), 3) AS q3_2025, "
        "round(avg((clp02_claim_status = '22')::INT) FILTER (WHERE bpr16_effective_date BETWEEN '2026-01-01' AND '2026-03-31'), 3) AS q1_2026, "
        "round(avg((clp02_claim_status = '22')::INT) FILTER (WHERE bpr16_effective_date BETWEEN '2026-09-01' AND '2026-11-30'), 3) AS sep_nov_2026 "
        "FROM gold.claim_835 WHERE bpr16_effective_date >= '2025-01-01' AND (upper(n1_pr_payer_name) LIKE '%UNITED%' OR "
        "upper(n1_pr_payer_name) LIKE 'UHC%' OR n1_pr_payer_name IN ('AETNA', 'CIGNA', 'HUMANA', 'ANTHEM BLUE CROSS', "
        "'INDEPENDENCE BLUE CROSS', 'NOVITAS SOLUTIONS', 'BLUE CROSS BLUE SHIELD OF TEXAS')) GROUP BY 1 ORDER BY 1",
    ]),
    ("6. Denials: about 12% of claim payments, about 93% of them paid $0", [
        "SELECT count(*) AS claim_payments, count(*) FILTER (WHERE clp02_claim_status = '4') AS denied, "
        "round(avg((clp02_claim_status = '4')::INT), 4) AS denied_share, "
        "count(*) FILTER (WHERE clp02_claim_status = '4' AND clp04_total_paid = 0) AS denied_paid_zero, "
        "round(count(*) FILTER (WHERE clp02_claim_status = '4' AND clp04_total_paid = 0) / "
        "count(*) FILTER (WHERE clp02_claim_status = '4'), 4) AS denied_paid_zero_share FROM gold.claim_835",
        "SELECT clp02_claim_status, count(*) AS claim_payments FROM gold.claim_835 GROUP BY 1 ORDER BY 2 DESC",
    ]),
    ("7. Adjustments, allowed amounts, short-pays, repeated patient control numbers", [
        "SELECT adj_level, cas_group_code, count(*) AS adjustments FROM gold.adjustment_835 GROUP BY 1, 2 ORDER BY 3 DESC",
        "SELECT cas_group_code, cas_reason_code, count(*) AS adjustments FROM gold.adjustment_835 GROUP BY 1, 2 "
        "ORDER BY 3 DESC LIMIT 15",
        "SELECT round(avg((amt_b6_allowed_amount IS NOT NULL)::INT), 4) AS lines_with_allowed FROM gold.line_835",
        "WITH claim_lines AS (SELECT claim_payment_uid, sum(amt_b6_allowed_amount) AS allowed, "
        "bool_and(amt_b6_allowed_amount IS NOT NULL) AS all_allowed FROM gold.line_835 WHERE clp02_claim_status = '1' "
        "GROUP BY 1) SELECT count(*) AS primary_paid_claims_with_allowed, count(*) FILTER (WHERE c.clp04_total_paid > 0 AND "
        "c.clp04_total_paid < l.allowed - coalesce(c.clp05_patient_responsibility, 0) - 0.01) AS short_paid, "
        "round(count(*) FILTER (WHERE c.clp04_total_paid > 0 AND c.clp04_total_paid < l.allowed - "
        "coalesce(c.clp05_patient_responsibility, 0) - 0.01) / count(*), 4) AS short_paid_share "
        "FROM gold.claim_835 c JOIN claim_lines l USING (claim_payment_uid) WHERE l.all_allowed",
        "SELECT count(*) AS patient_control_numbers, count(*) FILTER (WHERE claim_payments > 1) AS with_repeats, "
        "max(claim_payments) AS most_claim_payments FROM (SELECT clp01_patient_control_number, count(*) AS claim_payments "
        "FROM gold.claim_835 GROUP BY 1)",
        "WITH claims AS (SELECT claim_payment_uid, clp03_total_charge - clp04_total_paid AS gap FROM gold.claim_835), "
        "adjustments AS (SELECT claim_payment_uid, sum(cas_amount) AS adjusted FROM gold.adjustment_835 GROUP BY 1) "
        "SELECT count(*) AS claim_payments, count(*) FILTER (WHERE coalesce(adjusted, 0) <> gap) AS unexplained "
        "FROM claims LEFT JOIN adjustments USING (claim_payment_uid)",
    ]),
    ("8. Denial rate per procedure code depends on the denominator", [
        "WITH per_code AS (SELECT svc01_2_procedure_code AS code, count(*) AS lines, "
        "count(*) FILTER (WHERE clp02_claim_status = '4') AS denied_lines, "
        "count(*) FILTER (WHERE clp02_claim_status IN ('1', '2', '19')) AS lines_on_paid_remits, "
        "count(*) FILTER (WHERE clp02_claim_status IN ('1', '2', '19') AND svc03_paid = 0) AS zero_paid_on_paid_remits "
        "FROM gold.line_835 GROUP BY 1 HAVING count(*) >= 5000) "
        "SELECT code, lines, round(denied_lines / lines, 4) AS denied_share_of_all_lines, "
        "round(zero_paid_on_paid_remits / lines_on_paid_remits, 4) AS zero_paid_share_on_paid_remits, "
        "rank() OVER (ORDER BY denied_lines / lines DESC) AS rank_all_lines, "
        "rank() OVER (ORDER BY zero_paid_on_paid_remits / lines_on_paid_remits DESC) AS rank_paid_remits "
        "FROM per_code ORDER BY rank_all_lines LIMIT 10",
    ]),
]


def markdown_table(columns, rows, limit=40) -> str:
    lines = ["| " + " | ".join(columns) + " |", "|" + "---|" * len(columns)]
    lines += ["| " + " | ".join("" if value is None else str(value) for value in row) + " |" for row in rows[:limit]]
    if len(rows) > limit:
        lines.append(f"| ... {len(rows) - limit} more rows |")
    return "\n".join(lines)


def main() -> None:
    arguments = argparse.ArgumentParser()
    arguments.add_argument("--lake", type=Path, default=HERE / "lake")
    arguments.add_argument("--markdown", type=Path, default=HERE / "LAKE.md")
    options = arguments.parse_args()
    connection = duckdb.connect()
    connection.execute("CREATE SCHEMA gold")
    meta = json.loads((options.lake / "meta.json").read_text())
    for relation in meta["relations"]:
        connection.execute(f"CREATE VIEW {relation} AS SELECT * FROM "
                           f"read_parquet('{options.lake / 'data' / 'gold' / (relation + '.parquet')}')")
    sizes = []
    for relation in meta["relations"]:
        path = options.lake / "data" / "gold" / f"{relation}.parquet"
        rows = connection.execute(f"SELECT count(*) FROM {relation}").fetchone()[0]
        sizes.append((relation, f"{rows:,}", f"{path.stat().st_size / 1e6:,.0f} MB"))
    out = [f"# Synthetic lake: {options.lake}", "",
           "Built by `make_lake.py` (deterministic: hash-based values from a fixed seed). "
           f"meta.json: `{json.dumps(meta)}`", "", "## Tables", "", markdown_table(("relation", "rows", "parquet"), sizes),
           "", "## Designed properties (each query run against the lake)", ""]
    for title, queries in PROPERTIES:
        out += [f"### {title}", ""]
        for sql in queries:
            started = time.perf_counter()
            cursor = connection.execute(sql)
            columns = [item[0] for item in cursor.description]
            rows = cursor.fetchall()
            out += ["```sql", sql, "```", f"({time.perf_counter() - started:.1f} s)", "",
                    markdown_table(columns, rows), ""]
            print(title, "|", markdown_table(columns, rows, limit=12), sep="\n", flush=True)
    options.markdown.write_text("\n".join(out) + "\n")


if __name__ == "__main__":
    main()
