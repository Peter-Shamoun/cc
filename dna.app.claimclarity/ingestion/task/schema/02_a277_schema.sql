-- =============================================================================
-- 277 claim acknowledgments (005010X214) and claim status responses (005010X212)
-- Loaded after 01_lossless_edi_schema.sql (schema.py reads schema/*.sql in name order). Only a deployment with
-- accept_277 (settings.py) writes these tables; a LABCORP lake has no parts for them.
-- Their REF / DTP / AMT / PER / NM1 rows are in the shared edi.* child tables, with owner_table naming one of these
-- tables; QTY and other segments without a typed table are in edi.misc_segment.
-- =============================================================================

CREATE SCHEMA IF NOT EXISTS a277;

-- 277: interpretation is in gold; raw elements preserve optional fields.
-- Keep unresolved HL02 parents as received, rather than inventing relationships.
CREATE TABLE a277.hl (
    hl_uid VARCHAR PRIMARY KEY, txn_uid VARCHAR NOT NULL,
    file_id VARCHAR NOT NULL, seg_ord INTEGER NOT NULL,
    implementation VARCHAR NOT NULL, loop_id VARCHAR NOT NULL,
    hl01_id VARCHAR NOT NULL, hl02_parent_id VARCHAR, hl03_level_code VARCHAR NOT NULL,
    hl04_child_code VARCHAR, parent_hl_uid VARCHAR,
    trn01_trace_type VARCHAR, trn02_reference_id VARCHAR,
    trn03_originator_id VARCHAR, trn04_supplemental_id VARCHAR
);
CREATE TABLE a277.claim_report (
    report_uid VARCHAR PRIMARY KEY, txn_uid VARCHAR NOT NULL,
    file_id VARCHAR NOT NULL, seg_ord INTEGER NOT NULL, seg_ord_end INTEGER NOT NULL,
    implementation VARCHAR NOT NULL, report_kind VARCHAR NOT NULL,
    hl_uid VARCHAR NOT NULL REFERENCES a277.hl(hl_uid),
    source_hl_uid VARCHAR, receiver_hl_uid VARCHAR, provider_hl_uid VARCHAR,
    loop_id VARCHAR NOT NULL,
    trn01_trace_type VARCHAR, trn02_reference_id VARCHAR,
    trn03_originator_id VARCHAR, trn04_supplemental_id VARCHAR,
    reported_charge DECIMAL(18,2), raw_reported_charge VARCHAR,
    elements VARCHAR[] NOT NULL
);
CREATE TABLE a277.service_line_report (
    line_report_uid VARCHAR PRIMARY KEY,
    report_uid VARCHAR NOT NULL REFERENCES a277.claim_report(report_uid),
    txn_uid VARCHAR NOT NULL, file_id VARCHAR NOT NULL,
    seg_ord INTEGER NOT NULL, seg_ord_end INTEGER NOT NULL,
    svc01_raw VARCHAR, procedure_qualifier VARCHAR, procedure_code VARCHAR,
    modifiers VARCHAR[], charge_amount DECIMAL(18,2),
    reported_paid_amount DECIMAL(18,2), revenue_code VARCHAR,
    reported_units DECIMAL(18,4), svc06_raw VARCHAR,
    original_units DECIMAL(18,4), elements VARCHAR[] NOT NULL
);
CREATE TABLE a277.status (
    status_uid VARCHAR PRIMARY KEY, txn_uid VARCHAR NOT NULL,
    file_id VARCHAR NOT NULL, seg_ord INTEGER NOT NULL,
    owner_uid VARCHAR NOT NULL, owner_table VARCHAR NOT NULL, status_level VARCHAR NOT NULL,
    report_uid VARCHAR REFERENCES a277.claim_report(report_uid),
    line_report_uid VARCHAR REFERENCES a277.service_line_report(line_report_uid),
    composite_position SMALLINT NOT NULL, raw_composite VARCHAR NOT NULL,
    category_code VARCHAR, status_code VARCHAR, entity_code VARCHAR,
    status_effective_date DATE, raw_status_effective_date VARCHAR, action_code VARCHAR,
    charge_amount DECIMAL(18,2), elements VARCHAR[] NOT NULL
);
