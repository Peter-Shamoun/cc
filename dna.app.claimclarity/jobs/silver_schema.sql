-- =============================================================================
-- Silver layer of a customer's lake: every table the loader (ingestion/task, jobs/load_silver.py) can write.
-- This file is ingestion/task/schema/*.sql in load order, unchanged (python harness/render_schema.py).
--
-- In S3:  <silver>/<schema>.<table>/received_month=YYYY-MM/part-<chunk tag>-c0000-0.parquet
--         <silver>/edi.ingest_run/ and <silver>/edi.source_uri/ are not partitioned
--         <silver>/_manifest.json lists the committed chunks (complete_chunks); other parts must not be read
-- A table has parts only where its files were loaded: no a277.* without 277s (the task's accept_277; always on in
-- jobs/load_silver.py), no hl7.* without HL7 files (accept_hl7; jobs/load_silver.py --accept-hl7).
--
-- To query it: build_gold.create_silver_views(connection, 's3://bucket/.../CUSTOMER/silver/') runs this DDL for
-- the column definitions and lays one view per table, under these names, over the committed parts. The views add
-- received_month as a column. silver_context.md is the query agent's guide to them.
-- =============================================================================

-- =============================================================================
-- LABCORP SILVER LAKE: DDL of the data as it exists in S3 (generated 2026-11-23)
--   s3://xifin-dl-curated-dev/next_best_action/claimclarity_duckdb/LABCORP/silver/
--   manifest: silver/_manifest.json (written_by claimclarity.jobs.edi_load,
--             parser_version claimclarity-edi-load-2)
--
-- Verified against the Parquet footers of every part file: the 25 tables that come
-- from claimclarity_lake/schema/01_lossless_edi_schema.sql have the column names, order
-- and DuckDB types of that DDL. The 26th table, edi.source_uri, is defined here.
-- The ingestion task writes exactly these tables (schema.py), in this order.
--
-- Parquet is not a database, so this DDL is descriptive:
--   * PRIMARY KEY / REFERENCES are NOT enforced in the files. NOT NULL is checked by the
--     task before it writes (schema.conform). Footers mark a column REQUIRED or OPTIONAL
--     per file, depending only on whether that part held nulls.
--   * Layout: <schema>.<table>/received_month=YYYY-MM/part-<chunk tag>-c0000-0.parquet
--     (month = ISA09/ISA10 interchange date of the source file, else its S3 arrival).
--     edi.ingest_run and edi.source_uri are unpartitioned: <table>/part-<tag>-c0000.parquet.
--     received_month exists ONLY as the directory (hive partition), not as a column.
--   * Read only parts whose chunk id (<tag>_c0000) is in _manifest.json complete_chunks.
--   * There is no a277.* or ref.* schema in this silver.
-- =============================================================================

CREATE SCHEMA IF NOT EXISTS edi;
CREATE SCHEMA IF NOT EXISTS c837;
CREATE SCHEMA IF NOT EXISTS r835;

-- edi.ingest_run: one row per chunk | partition: none
CREATE TABLE edi.ingest_run (
    ingest_run_id        VARCHAR PRIMARY KEY,      -- the chunk id <tag>_c0000 (e.g. adhoc_20261123T210616s00_c0000)
    started_at           TIMESTAMP NOT NULL,
    finished_at          TIMESTAMP,
    status               VARCHAR NOT NULL,         -- RUNNING | SUCCEEDED | FAILED | PARTIAL
    parser_name          VARCHAR NOT NULL,
    parser_version       VARCHAR NOT NULL,         -- git sha / semver of the parser
    schema_version       VARCHAR NOT NULL,         -- version of THIS ddl
    files_seen           INTEGER,
    files_loaded         INTEGER,
    files_rejected       INTEGER,
    triggered_by         VARCHAR,                  -- user / scheduler / lambda
    notes                VARCHAR
);

-- The S3 location table. One row per physical object version ingested.
-- edi.source_file | partition: received_month=YYYY-MM
CREATE TABLE edi.source_file (
    file_id              VARCHAR PRIMARY KEY,      -- sha1(s3_key || '#' || s3_version_id), first 16 hex chars
                                                   -- (the task uses the sha256 in place of a 'null' version);
                                                   -- content identity is sha256
    tenant_code          VARCHAR NOT NULL,         -- e.g. 'LABCORP' (redundant w/ bucket, useful in exports)
    file_kind            VARCHAR NOT NULL,         -- '835' | '837P' | '277' | 'HL7' | mixed | 'UNKNOWN'
    s3_uri               VARCHAR NOT NULL,         -- s3://bucket/key (canonical, for engineers)
    s3_bucket            VARCHAR NOT NULL,
    s3_key               VARCHAR NOT NULL,
    s3_version_id        VARCHAR,                  -- object version (bucket versioning on)
    s3_etag              VARCHAR,
    s3_last_modified     TIMESTAMP,
    s3_storage_class     VARCHAR,
    s3_region            VARCHAR,
    kms_key_arn          VARCHAR,                  -- SSE-KMS key used (PHI audit)
    original_filename    VARCHAR,                  -- name as delivered by SFTP / clearinghouse
    source_system        VARCHAR,                  -- e.g. 'SFTP', 'CLEARINGHOUSE_X', 'CONVERSION_DUMP'
    size_bytes           BIGINT NOT NULL,
    sha256               VARCHAR NOT NULL,         -- content identity
    compression          VARCHAR,                  -- none | gzip | zip (member name in original_filename)
    character_encoding   VARCHAR,                  -- detected (ASCII / UTF-8 / latin-1)
    received_at          TIMESTAMP,                -- ISA09/ISA10 interchange date-time (HL7: FHS-7), else S3 arrival
    ingest_run_id        VARCHAR NOT NULL REFERENCES edi.ingest_run(ingest_run_id),
    ingested_at          TIMESTAMP NOT NULL,
    parse_status         VARCHAR NOT NULL,         -- PARSED | PARSED_WITH_WARNINGS | REJECTED
    parse_messages       VARCHAR[],                -- validation warnings/errors
    segment_count        INTEGER,
    interchange_count    INTEGER,
    transaction_count    INTEGER,
    duplicate_of_file_id VARCHAR,                  -- same bytes seen earlier under another key
    superseded_by_file_id VARCHAR                  -- if a later delivery replaces this file
);

-- Where raw bytes were seen: one row per (s3_key, s3_version_id, s3_etag, marker_kind), append-only.
-- edi.source_uri | partition: none
CREATE TABLE edi.source_uri (
    s3_uri               VARCHAR,                  -- s3://bucket/key the bytes were seen at
    s3_bucket            VARCHAR,
    s3_key               VARCHAR,
    s3_version_id        VARCHAR,
    s3_etag              VARCHAR,                  -- quotes stripped; SSE-S3 ETag = MD5 of the bytes
    size_bytes           BIGINT,
    s3_last_modified     TIMESTAMP,
    is_latest            BOOLEAN,                  -- latest S3 version of the key when recorded; NULL if unknown
    sha256               VARCHAR,                  -- content identity: joins edi.source_file.sha256
    file_id              VARCHAR,                  -- edi.source_file.file_id the hash maps to (the PARSED original if any)
    marker_kind          VARCHAR,                  -- LOADED | KNOWN_HASH | ARCHIVE_COPY | ARCHIVED
    uri_overwritten      BOOLEAN,                  -- key seen with more than one sha256 (S3 overwrote it in place)
    other_sha256_at_uri  VARCHAR[],                -- the other hashes seen at this key
    recorded_at          TIMESTAMP,
    ingest_run_id        VARCHAR,                  -- the chunk's edi.ingest_run row
    moved_from_s3_uri    VARCHAR                   -- ARCHIVE_COPY / ARCHIVED: the input/ URI it was copied from
                                                   -- (absent from the first marker part; read with union_by_name)
);

-- edi.segment | partition: received_month=YYYY-MM
CREATE TABLE edi.segment (
    file_id              VARCHAR NOT NULL REFERENCES edi.source_file(file_id),
    seg_ord              INTEGER NOT NULL,         -- 0-based position in file
    interchange_uid      VARCHAR,
    group_uid            VARCHAR,
    txn_uid              VARCHAR,                  -- NULL for ISA/GS/GE/IEA
    seg_ord_in_txn       INTEGER,                  -- ST = 1 (matches SE01 counting)
    segment_id           VARCHAR NOT NULL,         -- 'CLP', 'SV1', ...
    loop_id              VARCHAR,                  -- '2100', '2400', '2010BB', ...
    loop_path            VARCHAR,                  -- e.g. '2000A/2000B/2300/2400' (TR3 path)
    loop_instance_uid    VARCHAR,                  -- uid of the loop instance this segment belongs to
    byte_offset          BIGINT,                   -- first byte of the segment in the bronze object
    byte_length          INTEGER,                  -- its length; excludes the terminator, includes line breaks
                                                   -- inside a wrapped segment
    PRIMARY KEY (file_id, seg_ord)
);

-- edi.interchange | partition: received_month=YYYY-MM
CREATE TABLE edi.interchange (                      -- ISA / IEA
    interchange_uid      VARCHAR PRIMARY KEY,
    file_id              VARCHAR NOT NULL REFERENCES edi.source_file(file_id),
    seg_ord              INTEGER NOT NULL,
    element_separator    VARCHAR NOT NULL,         -- ISA position 4
    component_separator  VARCHAR NOT NULL,         -- ISA16
    repetition_separator VARCHAR,                  -- ISA11 (5010)
    segment_terminator   VARCHAR NOT NULL,         -- incl. trailing CR/LF if present
    isa01_auth_qual VARCHAR, isa02_auth_info VARCHAR,
    isa03_sec_qual  VARCHAR, isa04_sec_info  VARCHAR,
    isa05_sender_qual VARCHAR, isa06_sender_id VARCHAR,
    isa07_receiver_qual VARCHAR, isa08_receiver_id VARCHAR,
    isa09_date VARCHAR, isa10_time VARCHAR,
    isa12_version VARCHAR, isa13_control_number VARCHAR,
    isa14_ack_requested VARCHAR, isa15_usage_indicator VARCHAR,   -- P / T
    interchange_datetime TIMESTAMP,                -- parsed ISA09+ISA10
    iea01_group_count INTEGER, iea02_control_number VARCHAR,
    iea_seg_ord INTEGER
);

-- edi.functional_group | partition: received_month=YYYY-MM
CREATE TABLE edi.functional_group (                 -- GS / GE
    group_uid            VARCHAR PRIMARY KEY,
    interchange_uid      VARCHAR NOT NULL REFERENCES edi.interchange(interchange_uid),
    file_id              VARCHAR NOT NULL,
    seg_ord              INTEGER NOT NULL,
    gs01_functional_id   VARCHAR,                  -- HP (835) / HC (837) / HN (277)
    gs02_sender_code VARCHAR, gs03_receiver_code VARCHAR,
    gs04_date VARCHAR, gs05_time VARCHAR,
    gs06_control_number VARCHAR, gs07_agency VARCHAR,
    gs08_version VARCHAR,                          -- 005010X221A1 / X222A1 / X212 / X214
    ge01_txn_count INTEGER, ge02_control_number VARCHAR,
    ge_seg_ord INTEGER
);

-- edi.transaction_set | partition: received_month=YYYY-MM
CREATE TABLE edi.transaction_set (                  -- ST / SE (+ BHT for 837 and 277)
    txn_uid              VARCHAR PRIMARY KEY,
    group_uid            VARCHAR NOT NULL REFERENCES edi.functional_group(group_uid),
    file_id              VARCHAR NOT NULL,
    seg_ord              INTEGER NOT NULL,
    seg_ord_end          INTEGER NOT NULL,         -- SE position
    txn_type             VARCHAR NOT NULL,         -- '835' | '837' | '277'; ST03 identifies X212/X214
    st01 VARCHAR, st02_control_number VARCHAR, st03_impl_convention VARCHAR,
    se01_segment_count INTEGER, se02_control_number VARCHAR,
    -- 837 and 277 (BHT), interpreted by implementation convention
    bht01_structure_code VARCHAR, bht02_purpose_code VARCHAR,       -- 00 original / 18 reissue
    bht03_reference_id VARCHAR, bht04_date DATE, bht05_time VARCHAR,
    bht06_claim_or_encounter VARCHAR,                                -- CH chargeable / RP reporting
    count_check_ok       BOOLEAN                   -- SE01 matches actual segment count
);

-- Every NM1/N1 "name loop" with its N2/N3/N4/PRV/DMG/RDM in one row.
-- 837: 1000A/B, 2010AA/AB/AC, 2010BA/BB, 2010CA, 2310A-F, 2330A-G, 2420A-H
-- 835: 1000A (payer), 1000B (payee), 2100 NM1 (QC/IL/74/82/TT/PR/GB)
-- edi.entity | partition: received_month=YYYY-MM
CREATE TABLE edi.entity (
    entity_uid           VARCHAR PRIMARY KEY,
    txn_uid              VARCHAR NOT NULL,
    owner_uid            VARCHAR NOT NULL,         -- txn / hl / claim / line / other-payer uid
    owner_table          VARCHAR NOT NULL,
    file_id              VARCHAR NOT NULL,
    seg_ord              INTEGER NOT NULL,
    loop_id              VARCHAR NOT NULL,
    segment_id           VARCHAR NOT NULL,         -- NM1 | N1
    entity_id_code       VARCHAR NOT NULL,         -- NM101/N101: 85 billing, 87 pay-to, IL, QC, PR, 82, DN, DK, DQ, 77, PE, ...
    entity_type          VARCHAR,                  -- NM102: 1 person / 2 non-person
    name_last_or_org     VARCHAR,                  -- NM103 / N102
    name_first           VARCHAR,                  -- NM104
    name_middle          VARCHAR,                  -- NM105
    name_prefix          VARCHAR,                  -- NM106
    name_suffix          VARCHAR,                  -- NM107
    id_qualifier         VARCHAR,                  -- NM108 / N103: XX NPI, PI payer id, MI member id, FI TIN, ...
    id_value             VARCHAR,                  -- NM109 / N104
    nm110 VARCHAR, nm111 VARCHAR, nm112 VARCHAR,   -- rarely used; kept
    n2_additional_name   VARCHAR,
    addr_line1           VARCHAR,                  -- N301
    addr_line2           VARCHAR,                  -- N302
    city                 VARCHAR,                  -- N401
    state                VARCHAR,                  -- N402
    postal_code          VARCHAR,                  -- N403
    country              VARCHAR,                  -- N404
    country_subdivision  VARCHAR,                  -- N407
    location_qualifier   VARCHAR, location_id VARCHAR,   -- N405/N406
    prv_provider_code    VARCHAR,                  -- PRV01 (BI billing, PE performing, ...)
    prv_ref_qualifier    VARCHAR,                  -- PRV02 (PXC)
    prv_taxonomy         VARCHAR,                  -- PRV03
    dmg_format VARCHAR, dmg_birth_date DATE, dmg_gender VARCHAR,     -- DMG01-03
    rdm_elements         VARCHAR[],                -- 835 1000B RDM (remittance delivery method)
    segment_ords         INTEGER[]                 -- all seg_ords that fed this row
);

-- edi.reference | partition: received_month=YYYY-MM
CREATE TABLE edi.reference (                        -- REF at any level
    ref_uid              VARCHAR PRIMARY KEY,      -- file_id:seg_ord
    txn_uid              VARCHAR NOT NULL,
    owner_uid            VARCHAR NOT NULL,
    owner_table          VARCHAR NOT NULL,
    file_id VARCHAR NOT NULL, seg_ord INTEGER NOT NULL,
    loop_id              VARCHAR,
    qualifier            VARCHAR NOT NULL,         -- REF01: 6R line ctl, F8 original ref, G1 prior auth, 1K payer claim #, EA medical record, 2U payer id, EV, TJ, ...
    value                VARCHAR,                  -- REF02
    description          VARCHAR,                  -- REF03
    ref04_raw            VARCHAR                   -- REF04 composite, raw
);

-- edi.date_time | partition: received_month=YYYY-MM
CREATE TABLE edi.date_time (                        -- DTP (837) and DTM (835)
    dt_uid               VARCHAR PRIMARY KEY,
    txn_uid              VARCHAR NOT NULL,
    owner_uid            VARCHAR NOT NULL,
    owner_table          VARCHAR NOT NULL,
    file_id VARCHAR NOT NULL, seg_ord INTEGER NOT NULL,
    loop_id              VARCHAR,
    segment_id           VARCHAR NOT NULL,         -- DTP | DTM
    qualifier            VARCHAR NOT NULL,         -- 472 service, 431 onset, 454 initial tx, 405 production, 232/233 claim period, 050 received, 036 expiration, 150/151 period
    format_qualifier     VARCHAR,                  -- D8 | RD8 | DT | TM ...
    raw_value            VARCHAR NOT NULL,
    date_start           DATE,                     -- parsed
    date_end             DATE,                     -- = date_start unless RD8
    time_value           VARCHAR                   -- DTM03 / DTM04 / DTM05 if present
);

-- edi.amount | partition: received_month=YYYY-MM
CREATE TABLE edi.amount (                           -- AMT
    amt_uid              VARCHAR PRIMARY KEY,
    txn_uid VARCHAR NOT NULL, owner_uid VARCHAR NOT NULL, owner_table VARCHAR NOT NULL,
    file_id VARCHAR NOT NULL, seg_ord INTEGER NOT NULL, loop_id VARCHAR,
    qualifier            VARCHAR NOT NULL,         -- 835: AU coverage, B6 allowed, KH late filing, T tax, T2, ZK.., I interest, D8 discount; 837: F5 patient paid, D, EAF, A8, ...
    amount               DECIMAL(18,2),
    raw_amount           VARCHAR,
    credit_debit_flag    VARCHAR                   -- AMT03
);

-- edi.contact | partition: received_month=YYYY-MM
CREATE TABLE edi.contact (                          -- PER
    contact_uid          VARCHAR PRIMARY KEY,
    txn_uid VARCHAR NOT NULL, owner_uid VARCHAR NOT NULL, owner_table VARCHAR NOT NULL,
    file_id VARCHAR NOT NULL, seg_ord INTEGER NOT NULL, loop_id VARCHAR,
    function_code        VARCHAR,                  -- PER01 IC / CX / BL
    contact_name         VARCHAR,
    comm1_qual VARCHAR, comm1_value VARCHAR,       -- TE / EM / FX / UR
    comm2_qual VARCHAR, comm2_value VARCHAR,
    comm3_qual VARCHAR, comm3_value VARCHAR
);

-- CAS exploded to ONE ROW PER (group, reason, amount, qty) TRIPLET.
-- 835: 2100 claim-level and 2110 line-level adjudication.
-- 837: 2320 (prior payer claim-level) and 2430 (prior payer line-level) COB.
-- edi.adjustment | partition: received_month=YYYY-MM
CREATE TABLE edi.adjustment (
    adj_uid              VARCHAR PRIMARY KEY,      -- file_id:seg_ord:triplet_index
    txn_uid              VARCHAR NOT NULL,
    txn_type             VARCHAR NOT NULL,         -- '835' | '837'
    owner_uid            VARCHAR NOT NULL,         -- claim_payment / service_payment / other_payer / line_adjudication uid
    owner_table          VARCHAR NOT NULL,
    adj_level            VARCHAR NOT NULL,         -- 'CLAIM' | 'LINE'
    file_id VARCHAR NOT NULL, seg_ord INTEGER NOT NULL, loop_id VARCHAR,
    cas_ordinal          INTEGER NOT NULL,         -- nth CAS under this owner
    triplet_index        SMALLINT NOT NULL,        -- 1..6 within the CAS
    group_code           VARCHAR NOT NULL,         -- CO | PR | OA | PI | CR
    reason_code          VARCHAR NOT NULL,         -- CARC
    amount               DECIMAL(18,2),            -- sign as sent (negative = money back to provider; reversals negate)
    quantity             DECIMAL(18,4),
    raw_amount           VARCHAR,
    raw_quantity         VARCHAR
);

-- Catch-all typed home for low-volume segments that have no dedicated table
-- (PWK, CR1-CR3, CRC, CN1, HCP, MEA, PS1, FRM, LQ-less K3, TS2, RDM, ...).
-- Element-level lossless; the agent never needs these directly.
-- edi.misc_segment | partition: received_month=YYYY-MM
CREATE TABLE edi.misc_segment (
    misc_uid             VARCHAR PRIMARY KEY,
    txn_uid VARCHAR NOT NULL, owner_uid VARCHAR NOT NULL, owner_table VARCHAR NOT NULL,
    file_id VARCHAR NOT NULL, seg_ord INTEGER NOT NULL, loop_id VARCHAR,
    segment_id           VARCHAR NOT NULL,
    elements             VARCHAR[] NOT NULL
);

-- 2000A / 2000B / 2000C hierarchical levels (HL + SBR / PAT + CUR)
-- c837.hl | partition: received_month=YYYY-MM
CREATE TABLE c837.hl (
    hl_uid               VARCHAR PRIMARY KEY,
    txn_uid              VARCHAR NOT NULL,
    file_id VARCHAR NOT NULL, seg_ord INTEGER NOT NULL,
    loop_id              VARCHAR NOT NULL,         -- 2000A | 2000B | 2000C
    hl01_id              VARCHAR NOT NULL,
    hl02_parent_id       VARCHAR,
    hl03_level_code      VARCHAR NOT NULL,         -- 20 billing / 22 subscriber / 23 patient
    hl04_child_code      VARCHAR,
    parent_hl_uid        VARCHAR,
    -- SBR (2000B)
    sbr01_payer_resp_seq VARCHAR,                  -- P / S / T / A..H / U
    sbr02_relationship   VARCHAR,                  -- 18 self
    sbr03_group_number   VARCHAR,
    sbr04_group_name     VARCHAR,
    sbr05_insurance_type VARCHAR,
    sbr09_filing_indicator VARCHAR,                -- MB, MC, CI, BL, HM, 16, ...
    sbr06 VARCHAR, sbr07 VARCHAR, sbr08 VARCHAR,
    -- PAT (2000B / 2000C)
    pat01_relationship   VARCHAR,
    pat05_date_format VARCHAR, pat06_death_date VARCHAR,
    pat07_weight_unit VARCHAR, pat08_weight VARCHAR, pat09_pregnancy VARCHAR,
    pat02 VARCHAR, pat03 VARCHAR, pat04 VARCHAR,
    -- CUR (2000A)
    cur_entity_code VARCHAR, cur_currency VARCHAR
);

-- 2300 claim (CLM + claim-level single-occurrence segments)
-- c837.claim | partition: received_month=YYYY-MM
CREATE TABLE c837.claim (
    claim_uid            VARCHAR PRIMARY KEY,
    txn_uid              VARCHAR NOT NULL,
    file_id VARCHAR NOT NULL, seg_ord INTEGER NOT NULL, seg_ord_end INTEGER NOT NULL,
    claim_ord_in_txn     INTEGER NOT NULL,
    billing_hl_uid       VARCHAR NOT NULL,         -- 2000A
    subscriber_hl_uid    VARCHAR NOT NULL,         -- 2000B
    patient_hl_uid       VARCHAR,                  -- 2000C (NULL when patient = subscriber)
    clm01_patient_control_number VARCHAR NOT NULL, -- PCN; matches 835 CLP01
    clm02_total_charge   DECIMAL(18,2),
    clm02_raw            VARCHAR,
    clm03 VARCHAR, clm04 VARCHAR,
    clm05_raw            VARCHAR,                  -- composite
    clm05_1_place_of_service VARCHAR,
    clm05_2_facility_qualifier VARCHAR,            -- B
    clm05_3_frequency_code VARCHAR,                -- 1 original / 7 replacement / 8 void
    clm06_provider_signature VARCHAR,
    clm07_assignment_participation VARCHAR,
    clm08_benefits_assignment VARCHAR,
    clm09_release_of_info VARCHAR,
    clm10_patient_signature_source VARCHAR,
    clm11_raw            VARCHAR,                  -- related causes composite
    clm11_1_related_cause VARCHAR, clm11_2_related_cause VARCHAR, clm11_3_related_cause VARCHAR,
    clm11_4_auto_accident_state VARCHAR, clm11_5_country VARCHAR,
    clm12_special_program VARCHAR,
    clm13 VARCHAR, clm14 VARCHAR, clm15 VARCHAR, clm16 VARCHAR, clm17 VARCHAR, clm18 VARCHAR,
    clm19 VARCHAR,
    clm20_delay_reason   VARCHAR,
    -- CR1/CR2/CRC/PWK/CN1/HCP and other low-volume segments -> edi.misc_segment
    -- REF/DTP/AMT -> shared children; NTE -> edi.misc_segment; NM1 loops 2310x -> edi.entity
    -- HI -> c837.claim_code; 2320 -> c837.other_payer
    line_count           INTEGER
);

-- HI segments exploded: one row per code (diagnoses, and any other HI qualifier)
-- c837.claim_code | partition: received_month=YYYY-MM
CREATE TABLE c837.claim_code (
    claim_code_uid       VARCHAR PRIMARY KEY,      -- file_id:seg_ord:element_position
    claim_uid            VARCHAR NOT NULL,
    txn_uid VARCHAR NOT NULL, file_id VARCHAR NOT NULL, seg_ord INTEGER NOT NULL,
    hi_segment_ordinal   INTEGER NOT NULL,         -- 1st, 2nd HI segment ...
    element_position     SMALLINT NOT NULL,        -- 1..12 within the HI
    code_sequence        SMALLINT NOT NULL,        -- overall 1..N (dx pointer target = 1..12)
    code_list_qualifier  VARCHAR NOT NULL,         -- ABK principal dx, ABF other dx, BP/BQ, ...
    code                 VARCHAR NOT NULL,         -- as sent, no decimal
    hi_03 VARCHAR, hi_04 VARCHAR, hi_05 VARCHAR, hi_06 VARCHAR,
    hi_07 VARCHAR, hi_08 VARCHAR, hi_09 VARCHAR,
    raw_composite        VARCHAR NOT NULL
);

-- 2320 other subscriber / prior payer info (+ 2330A-G names -> edi.entity)
-- c837.other_payer | partition: received_month=YYYY-MM
CREATE TABLE c837.other_payer (
    other_payer_uid      VARCHAR PRIMARY KEY,
    claim_uid            VARCHAR NOT NULL,
    txn_uid VARCHAR NOT NULL, file_id VARCHAR NOT NULL, seg_ord INTEGER NOT NULL,
    ordinal              SMALLINT NOT NULL,
    sbr01_payer_resp_seq VARCHAR, sbr02_relationship VARCHAR,
    sbr03_group_number VARCHAR, sbr04_group_name VARCHAR,
    sbr05_insurance_type VARCHAR, sbr09_filing_indicator VARCHAR,
    sbr06 VARCHAR, sbr07 VARCHAR, sbr08 VARCHAR,
    oi03_benefits_assignment VARCHAR, oi04_patient_signature VARCHAR,
    oi06_release_of_info VARCHAR, oi_other_elements VARCHAR[],
    moa_elements         VARCHAR[]                 -- 2320 MOA if present
    -- AMT (D payer paid, EAF remaining liability, A8 noncovered) -> edi.amount
    -- CAS -> edi.adjustment (txn_type='837', adj_level='CLAIM')
);

-- 2400 service line (LX + SV1 + line single-occurrence segments)
-- c837.service_line | partition: received_month=YYYY-MM
CREATE TABLE c837.service_line (
    line_uid             VARCHAR PRIMARY KEY,
    claim_uid            VARCHAR NOT NULL,
    txn_uid VARCHAR NOT NULL, file_id VARCHAR NOT NULL, seg_ord INTEGER NOT NULL, seg_ord_end INTEGER NOT NULL,
    lx01_line_number     INTEGER NOT NULL,
    sv101_raw            VARCHAR NOT NULL,
    sv101_1_qualifier    VARCHAR,                  -- HC (CPT/HCPCS), ER, IV, WK
    sv101_2_procedure_code VARCHAR,
    sv101_3_mod1 VARCHAR, sv101_4_mod2 VARCHAR, sv101_5_mod3 VARCHAR, sv101_6_mod4 VARCHAR,
    sv101_7_description  VARCHAR,
    sv101_8              VARCHAR,
    sv102_charge         DECIMAL(18,2),
    sv102_raw            VARCHAR,
    sv103_unit_basis     VARCHAR,                  -- UN / MJ
    sv104_units          DECIMAL(18,4),
    sv104_raw            VARCHAR,
    sv105_place_of_service VARCHAR,                -- overrides CLM05-1 when present
    sv106 VARCHAR,
    sv107_raw            VARCHAR,                  -- dx pointer composite
    sv107_dx_pointers    SMALLINT[],               -- e.g. [1,3]
    sv108 VARCHAR,
    sv109_emergency VARCHAR, sv110 VARCHAR, sv111_epsdt VARCHAR, sv112_family_planning VARCHAR,
    sv113 VARCHAR, sv114 VARCHAR,
    sv115_copay_exempt   VARCHAR,
    line_item_control_number VARCHAR               -- REF*6R copied here for joins (also in edi.reference)
    -- DTP*472 -> edi.date_time ; 2420x -> edi.entity
    -- PWK/CR*/CRC/MEA/CN1/HCP/PS1/FRM/NTE/LIN/CTP -> edi.misc_segment
);

-- 2430 line adjudication by a prior payer (SVD + DTP*573 + CAS -> edi.adjustment)
-- c837.line_adjudication | partition: received_month=YYYY-MM
CREATE TABLE c837.line_adjudication (
    line_adj_uid         VARCHAR PRIMARY KEY,
    line_uid             VARCHAR NOT NULL,
    txn_uid VARCHAR NOT NULL, file_id VARCHAR NOT NULL, seg_ord INTEGER NOT NULL,
    svd01_other_payer_id VARCHAR,
    svd02_paid           DECIMAL(18,2),
    svd03_raw            VARCHAR,
    svd03_qualifier VARCHAR, svd03_procedure_code VARCHAR,
    svd03_mod1 VARCHAR, svd03_mod2 VARCHAR, svd03_mod3 VARCHAR, svd03_mod4 VARCHAR,
    svd03_description VARCHAR,
    svd04 VARCHAR,
    svd05_paid_units     DECIMAL(18,4),
    svd06_bundled_line_number VARCHAR
);

-- Header: BPR + TRN + CUR (1:1 with an 835 transaction_set)
-- 1000A payer / 1000B payee -> edi.entity ; header REF/DTM*405 -> shared children
-- r835.payment | partition: received_month=YYYY-MM
CREATE TABLE r835.payment (
    payment_uid          VARCHAR PRIMARY KEY,      -- txn_uid of the 835 ST || '/pay'
    txn_uid              VARCHAR NOT NULL,
    file_id VARCHAR NOT NULL, seg_ord INTEGER NOT NULL,
    bpr01_transaction_handling VARCHAR,            -- C payment+advice, I advice only, H notification, D, P, U, X
    bpr02_total_paid     DECIMAL(18,2),
    bpr02_raw            VARCHAR,
    bpr03_credit_debit   VARCHAR,                  -- C / D
    bpr04_payment_method VARCHAR,                  -- ACH / CHK / BOP / FWT / NON
    bpr05_payment_format VARCHAR,                  -- CCP / CTX
    bpr06_sender_dfi_qual VARCHAR, bpr07_sender_dfi_id VARCHAR,
    bpr08_sender_acct_qual VARCHAR, bpr09_sender_account VARCHAR,   -- treat as sensitive
    bpr10_originating_company_id VARCHAR,
    bpr11_originating_company_supplemental VARCHAR,
    bpr12_receiver_dfi_qual VARCHAR, bpr13_receiver_dfi_id VARCHAR,
    bpr14_receiver_acct_qual VARCHAR, bpr15_receiver_account VARCHAR, -- treat as sensitive
    bpr16_effective_date DATE,                     -- check issue / EFT effective date
    bpr17_business_function VARCHAR,
    bpr18 VARCHAR, bpr19 VARCHAR, bpr20 VARCHAR, bpr21 VARCHAR,
    trn01_trace_type     VARCHAR,
    trn02_check_eft_number VARCHAR,                -- reassociation key with bank deposit
    trn03_payer_id       VARCHAR,                  -- 1 + payer TIN
    trn04_originating_supplemental VARCHAR,
    cur_elements         VARCHAR[]
);

-- 2100 claim payment (CLP). ONE ROW PER CLP — reversals, corrections and
-- secondary adjudications are separate rows with the same CLP01.
-- r835.claim_payment | partition: received_month=YYYY-MM
CREATE TABLE r835.claim_payment (
    claim_payment_uid    VARCHAR PRIMARY KEY,
    payment_uid          VARCHAR NOT NULL,
    header_number_uid    VARCHAR,                  -- the 2000 LX's edi.misc_segment misc_uid (task); NULL from edi_load
    txn_uid VARCHAR NOT NULL, file_id VARCHAR NOT NULL, seg_ord INTEGER NOT NULL, seg_ord_end INTEGER NOT NULL,
    clp_ord_in_txn       INTEGER NOT NULL,         -- order matters: reversal precedes its correction
    clp01_patient_control_number VARCHAR NOT NULL, -- matches 837 CLM01
    clp02_claim_status   VARCHAR NOT NULL,         -- 1,2,3 processed as P/S/T; 4 denied; 19,20,21 forwarded; 22 reversal; 23 not our claim; 25 predetermination
    clp03_total_charge   DECIMAL(18,2),
    clp04_total_paid     DECIMAL(18,2),
    clp05_patient_responsibility DECIMAL(18,2),
    clp06_filing_indicator VARCHAR,
    clp07_payer_claim_control_number VARCHAR,      -- ICN / DCN
    clp08_facility_type  VARCHAR,
    clp09_frequency_code VARCHAR,
    clp10 VARCHAR,
    clp11_drg_code VARCHAR, clp12_drg_weight DECIMAL(18,4), clp13_discharge_fraction DECIMAL(18,4),
    clp14 VARCHAR, clp15 VARCHAR,
    raw_clp03 VARCHAR, raw_clp04 VARCHAR, raw_clp05 VARCHAR
    -- CAS -> edi.adjustment ; NM1 QC/IL/74/82/TT/PR/GB -> edi.entity
    -- REF (F8 original ref, 1K, EA, ...) / DTM (232, 233, 036, 050) / PER / AMT -> shared children; QTY -> edi.misc_segment
    -- MIA / MOA -> r835.medicare_adjudication ; remark codes -> r835.remark
);

-- MIA (inpatient) / MOA (outpatient) Medicare adjudication segments
-- r835.medicare_adjudication | partition: received_month=YYYY-MM
CREATE TABLE r835.medicare_adjudication (
    medicare_adj_uid     VARCHAR PRIMARY KEY,
    claim_payment_uid    VARCHAR NOT NULL,
    txn_uid VARCHAR NOT NULL, file_id VARCHAR NOT NULL, seg_ord INTEGER NOT NULL,
    segment_id           VARCHAR NOT NULL,         -- MIA | MOA
    elements             VARCHAR[] NOT NULL,
    reimbursement_rate   DECIMAL(18,4),            -- MOA01
    hcpcs_payable_amount DECIMAL(18,2),            -- MOA02
    esrd_amount          DECIMAL(18,2),            -- MOA08
    noncovered_professional DECIMAL(18,2)          -- MOA09
);

-- 2110 service payment (SVC)
-- r835.service_payment | partition: received_month=YYYY-MM
CREATE TABLE r835.service_payment (
    service_payment_uid  VARCHAR PRIMARY KEY,
    claim_payment_uid    VARCHAR NOT NULL,
    txn_uid VARCHAR NOT NULL, file_id VARCHAR NOT NULL, seg_ord INTEGER NOT NULL, seg_ord_end INTEGER NOT NULL,
    svc_ord_in_claim     INTEGER NOT NULL,
    svc01_raw            VARCHAR NOT NULL,         -- ADJUDICATED procedure composite
    svc01_1_qualifier    VARCHAR,                  -- HC / AD / ER / IV / N4 / NU / WK
    svc01_2_procedure_code VARCHAR,
    svc01_3_mod1 VARCHAR, svc01_4_mod2 VARCHAR, svc01_5_mod3 VARCHAR, svc01_6_mod4 VARCHAR,
    svc01_7_description  VARCHAR,
    svc01_8              VARCHAR,
    svc02_charge         DECIMAL(18,2),
    svc03_paid           DECIMAL(18,2),
    svc04_revenue_code   VARCHAR,
    svc05_units_paid     DECIMAL(18,4),
    svc06_raw            VARCHAR,                  -- SUBMITTED procedure, only when it differs
    svc06_1_qualifier VARCHAR, svc06_2_procedure_code VARCHAR,
    svc06_3_mod1 VARCHAR, svc06_4_mod2 VARCHAR, svc06_5_mod3 VARCHAR, svc06_6_mod4 VARCHAR,
    svc06_7_description VARCHAR,
    svc07_original_units DECIMAL(18,4),
    raw_svc02 VARCHAR, raw_svc03 VARCHAR,
    line_item_control_number VARCHAR               -- REF*6R copied here for joins (also in edi.reference)
    -- DTM*472/150/151 -> edi.date_time ; CAS -> edi.adjustment ; AMT (B6 allowed, KH, T, ...) -> edi.amount
    -- LQ -> r835.remark ; REF -> edi.reference ; QTY -> edi.misc_segment
);

-- Remark codes from every place they can appear (MOA03-07, MIA05/20-24, LQ)
-- r835.remark | partition: received_month=YYYY-MM
CREATE TABLE r835.remark (
    remark_uid           VARCHAR PRIMARY KEY,
    owner_uid            VARCHAR NOT NULL,         -- claim_payment_uid or service_payment_uid
    owner_table          VARCHAR NOT NULL,
    remark_level         VARCHAR NOT NULL,         -- CLAIM | LINE
    txn_uid VARCHAR NOT NULL, file_id VARCHAR NOT NULL, seg_ord INTEGER NOT NULL,
    source_segment       VARCHAR NOT NULL,         -- LQ | MOA | MIA
    source_element       VARCHAR NOT NULL,         -- LQ02 | MOA03 ...
    code_list_qualifier  VARCHAR,                  -- LQ01: HE (RARC) / RX (NCPDP)
    remark_code          VARCHAR NOT NULL
);

-- PLB provider-level adjustments: ONE ROW PER (reason:ref, amount) pair
-- r835.provider_adjustment | partition: received_month=YYYY-MM
CREATE TABLE r835.provider_adjustment (
    plb_uid              VARCHAR PRIMARY KEY,      -- file_id:seg_ord:pair_index
    payment_uid          VARCHAR NOT NULL,
    txn_uid VARCHAR NOT NULL, file_id VARCHAR NOT NULL, seg_ord INTEGER NOT NULL,
    plb01_provider_id    VARCHAR,
    plb02_fiscal_period_date DATE,
    pair_index           SMALLINT NOT NULL,        -- 1..6
    reason_raw           VARCHAR NOT NULL,         -- composite e.g. 'WO:ICN12345'
    reason_code          VARCHAR NOT NULL,         -- WO, FB, L6, 72, CS, IR, J1, ...
    reference_id         VARCHAR,                  -- often the PCN / ICN being offset
    amount               DECIMAL(18,2),            -- positive reduces the payment
    raw_amount           VARCHAR
);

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

-- =============================================================================
-- HL7 v2 billing batches (BAR^P01, DFT^P03, ORM^O01 messages between FHS/BHS and BTS/FTS)
-- Loaded after 02_a277_schema.sql (schema.py reads schema/*.sql in name order). Only a deployment with accept_hl7
-- (settings.py) writes these tables; a lake that never received an HL7 file has no parts for them.
--
-- Lossless: hl7.segment holds EVERY segment of the file with all its fields exactly as received (redacted values,
-- empty fields, components, repetitions and escape sequences untouched), and where its bytes are in the raw
-- object. The other tables are typed views of the segments that carry business values: one row per segment, the
-- populated positions as columns. A value a typed table has no column for, a segment type without a typed table
-- and a message type other than BAR / DFT / ORM are still in hl7.segment.
--
-- Field numbers are HL7's: PID-8 is pid_08_*, and hl7.segment.fields[8] of that PID. In MSH, FHS and BHS the
-- field separator itself is field 1, so MSH-9 is fields[9]. <seg>_<nn>_<c>_ is component c of field nn.
-- A file's received_month is the month of FHS-7 (else BHS-7, else the first MSH-7, else its S3 arrival).
-- =============================================================================

CREATE SCHEMA IF NOT EXISTS hl7;

-- hl7.batch: one row per HL7 file | partition: received_month=YYYY-MM
-- A file with more than one batch (none seen) keeps its first BHS and last BTS here, with a parse message.
CREATE TABLE hl7.batch (
    batch_uid            VARCHAR PRIMARY KEY,      -- <file_id>:batch
    file_id              VARCHAR NOT NULL,
    field_separator      VARCHAR NOT NULL,         -- '|'
    encoding_characters  VARCHAR NOT NULL,         -- '^~\&': component, repetition, escape, subcomponent
    line_terminator      VARCHAR NOT NULL,         -- the bytes after the first segment: CR LF, or CR LF CR LF CR LF
                                                   -- in the CANCEL files; '' if the file is one line
    fhs_seg_ord          INTEGER,                  -- NULL: the file has no FHS (bare messages)
    bhs_seg_ord          INTEGER,
    bts_seg_ord          INTEGER,
    fts_seg_ord          INTEGER,
    fhs_06_receiving_facility VARCHAR,             -- '4'
    fhs_07_file_created_at TIMESTAMP,              -- FHS-7; NULL if it is not yyyymmdd[HHMM[SS]]
    bhs_07_batch_created_at TIMESTAMP,             -- BHS-7
    bts_01_message_count INTEGER,                  -- BTS-1
    fts_01_batch_count   INTEGER,                  -- FTS-1
    message_count        INTEGER NOT NULL,         -- MSH segments in the file
    count_check_ok       BOOLEAN                   -- BTS-1 = message_count; NULL without a BTS-1
);

-- hl7.message: one row per MSH | partition: received_month=YYYY-MM
CREATE TABLE hl7.message (
    message_uid          VARCHAR PRIMARY KEY,      -- <file_id>:<seg_ord of the MSH>
    file_id              VARCHAR NOT NULL,
    seg_ord              INTEGER NOT NULL,         -- of the MSH
    seg_ord_end          INTEGER NOT NULL,         -- of the message's last segment
    message_ord          INTEGER NOT NULL,         -- 1-based position of the message in the file. Messages of one
                                                   -- visit follow each other (BAR, then DFT, then ORM); nothing
                                                   -- else in the data links them
    msh_03_sending_application VARCHAR,            -- source system: 'ATLAS', 'MISYS COMLAB', 'EPIC', ...
    msh_04_sending_facility VARCHAR,
    msh_05_receiving_application VARCHAR,
    msh_06_receiving_facility VARCHAR,
    msh_07_message_at    TIMESTAMP,                -- MSH-7; NULL if it is not yyyymmdd[HHMM[SS]]
    msh_09_1_message_code VARCHAR,                 -- 'BAR' | 'DFT' | 'ORM'
    msh_09_2_trigger_event VARCHAR,                -- 'P01' | 'P03' | 'O01'
    msh_10_control_id    VARCHAR,                  -- counts up from 1 in each file: NOT unique across files
    msh_11_processing_id VARCHAR,                  -- 'P'
    msh_12_version       VARCHAR,                  -- '2.3'
    segment_count        INTEGER NOT NULL          -- segments of the message, MSH included
);

-- hl7.segment: every segment of the file, as received | partition: received_month=YYYY-MM
CREATE TABLE hl7.segment (
    file_id              VARCHAR NOT NULL,
    seg_ord              INTEGER NOT NULL,         -- 0-based position among the file's segments (blank lines skipped)
    message_uid          VARCHAR,                  -- NULL for FHS / BHS / BTS / FTS
    seg_ord_in_message   INTEGER,                  -- MSH = 1
    segment_id           VARCHAR NOT NULL,         -- 'MSH', 'PID', 'PV1', 'DG1', 'GT1', 'IN1', 'FT1', 'BLG', ...
    fields               VARCHAR[] NOT NULL,       -- fields[n] = field n, '' when empty; trailing empty fields are
                                                   -- kept, so len(fields) is the segment's length as sent. The
                                                   -- segment's text is segment_id || '|' || array_to_string(fields,
                                                   -- '|'); for MSH / FHS / BHS, whose fields[1] is the separator
                                                   -- itself, segment_id || fields[1] || array_to_string(fields[2:], '|')
    byte_offset          BIGINT NOT NULL,          -- first byte of the segment in the raw object
    byte_length          INTEGER NOT NULL,         -- its length in bytes, without the line terminator
    PRIMARY KEY (file_id, seg_ord)
);

-- hl7.patient: one row per PID | partition: received_month=YYYY-MM
-- Whole fields as received. In the SONICCPL files every identifying field is the literal 'REDACTED'.
CREATE TABLE hl7.patient (
    patient_uid          VARCHAR PRIMARY KEY,      -- <file_id>:<seg_ord>
    message_uid          VARCHAR NOT NULL REFERENCES hl7.message(message_uid),
    file_id              VARCHAR NOT NULL, seg_ord INTEGER NOT NULL,
    pid_01_set_id        INTEGER,
    pid_02_patient_id_external VARCHAR,
    pid_03_patient_id    VARCHAR,
    pid_04_alternate_patient_id VARCHAR,
    pid_05_patient_name  VARCHAR,                  -- last^first^middle
    pid_07_birth_date    VARCHAR,
    pid_08_sex           VARCHAR,                  -- 'F' | 'M' | 'U' | 'O'
    pid_11_address       VARCHAR,
    pid_13_phone         VARCHAR
);

-- hl7.patient_visit: one row per PV1 (BAR and DFT messages) | partition: received_month=YYYY-MM
CREATE TABLE hl7.patient_visit (
    patient_visit_uid    VARCHAR PRIMARY KEY,      -- <file_id>:<seg_ord> of the PV1. A visit is not a row here:
                                                   -- its BAR and its DFT each carry their own PV1
    message_uid          VARCHAR NOT NULL REFERENCES hl7.message(message_uid),
    file_id              VARCHAR NOT NULL, seg_ord INTEGER NOT NULL,
    pv1_01_set_id        INTEGER,
    pv1_02_patient_class VARCHAR,                  -- 'L' | 'O'
    pv1_03_assigned_location VARCHAR,              -- 2 to 7 digits; the BAR and the DFT of one visit carry the same
                                                   -- value. Not unique per patient
    pv1_07_attending_doctor VARCHAR,               -- the whole field: <id>^<last>^<first> and other forms
    pv1_07_1_attending_doctor_id VARCHAR,          -- usually a 10-digit NPI
    pv1_07_2_attending_doctor_last_name VARCHAR,
    pv1_07_3_attending_doctor_first_name VARCHAR,
    pv1_08_referring_doctor VARCHAR,
    pv1_08_1_referring_doctor_id VARCHAR,
    pv1_08_2_referring_doctor_last_name VARCHAR,
    pv1_08_3_referring_doctor_first_name VARCHAR
);

-- hl7.diagnosis: one row per DG1 (BAR messages) | partition: received_month=YYYY-MM
-- Two layouts by sending system. A: DG1-3 = <code>^<description>^<coding system>, repeated in DG1-4.
-- B: DG1-2 = coding method, DG1-3 = <code>, DG1-4 = description. dg1_03_1_code is the code in both.
CREATE TABLE hl7.diagnosis (
    diagnosis_uid        VARCHAR PRIMARY KEY,
    message_uid          VARCHAR NOT NULL REFERENCES hl7.message(message_uid),
    file_id              VARCHAR NOT NULL, seg_ord INTEGER NOT NULL,
    dg1_01_set_id        INTEGER,                  -- 1, 2, 3, ... within the message
    dg1_02_coding_method VARCHAR,                  -- 'I10', 'I1', 'ICD-10-CM', 'I9', ...: inconsistent, mostly empty
    dg1_03_diagnosis     VARCHAR,                  -- the whole field
    dg1_03_1_code        VARCHAR,                  -- ICD-10 with its dot: 'E11.9'
    dg1_03_2_text        VARCHAR,
    dg1_03_3_coding_system VARCHAR,                -- 'ICD-10'
    dg1_04_description   VARCHAR,                  -- the whole field (layout A repeats DG1-3 here)
    dg1_05_diagnosis_date_time VARCHAR,
    dg1_06_diagnosis_type VARCHAR,                 -- 'F', 'W', and free text
    dg1_15_priority      VARCHAR,
    dg1_16_clinician     VARCHAR
);

-- hl7.charge: one row per FT1 (DFT messages) | partition: received_month=YYYY-MM
-- FT1 carries internal test codes: no CPT / HCPCS, no amount, no accession or claim number.
CREATE TABLE hl7.charge (
    charge_uid           VARCHAR PRIMARY KEY,
    message_uid          VARCHAR NOT NULL REFERENCES hl7.message(message_uid),
    file_id              VARCHAR NOT NULL, seg_ord INTEGER NOT NULL,
    ft1_01_set_id        INTEGER,                  -- 1..n within the message
    ft1_04_transaction_at TIMESTAMP,               -- FT1-4; NULL if it is not yyyymmdd[HHMM[SS]]
    ft1_06_transaction_type VARCHAR,               -- 'D' | 'U' | 'T'; 'C' in the CANCEL files
    ft1_07_transaction_codes VARCHAR[],            -- FT1-7's repetitions: [<3-5 digit code>, <4-6 digit code>] or one
    ft1_08_description   VARCHAR,
    ft1_10_quantity      DECIMAL(18,4),            -- NULL if it is not a number
    ft1_12_amount_unit   VARCHAR,
    ft1_16_assigned_locations VARCHAR[]            -- FT1-16's repetitions: [<site>, <order or client mnemonic>]
);

-- hl7.insurance: one row per IN1 (BAR messages) | partition: received_month=YYYY-MM
-- Stub IN1s (non-insurance: IN1-2 'C', 'P' or 'NS') have nothing past in1_02. Whole fields as received.
-- in1_42 holds unredacted person names in the SONICCPL files.
CREATE TABLE hl7.insurance (
    insurance_uid        VARCHAR PRIMARY KEY,
    message_uid          VARCHAR NOT NULL REFERENCES hl7.message(message_uid),
    file_id              VARCHAR NOT NULL, seg_ord INTEGER NOT NULL,
    in1_01_set_id        INTEGER,                  -- 1, or 2 for a second insurance
    in1_02_plan_id       VARCHAR,                  -- 'I' insurance | 'C' | 'P' | 'NS'
    in1_03_company_id    VARCHAR,
    in1_04_company_name  VARCHAR,                  -- payer name, free text
    in1_05_company_address VARCHAR,                -- <street>^<line 2>^<city>^<state>^<zip>^<country>
    in1_07_company_phone VARCHAR,
    in1_08_group_number  VARCHAR,
    in1_12_plan_effective_date VARCHAR,
    in1_15_plan_type     VARCHAR,                  -- free text: 'Insurance', 'Medicare', 'Medicaid', 'MB', ...
    in1_16_insured_name  VARCHAR,
    in1_17_insured_relationship VARCHAR,           -- free text and codes: 'Self', '1', 'Spouse', 'SEL', ...
    in1_18_insured_birth_date VARCHAR,
    in1_19_insured_address VARCHAR,
    in1_22_cob_priority  VARCHAR,
    in1_31_agreement_type VARCHAR,
    in1_32_billing_status VARCHAR,
    in1_36_policy_number VARCHAR,
    in1_42_insured_employment_status VARCHAR,
    in1_43_insured_sex   VARCHAR,
    in1_44_insured_employer_address VARCHAR,
    in1_47_coverage_type VARCHAR,                  -- 'T', 'C', 'A', 'P', ...
    in1_49_insured_id_number VARCHAR
);

-- hl7.guarantor: one row per GT1 (BAR messages) | partition: received_month=YYYY-MM
CREATE TABLE hl7.guarantor (
    guarantor_uid        VARCHAR PRIMARY KEY,
    message_uid          VARCHAR NOT NULL REFERENCES hl7.message(message_uid),
    file_id              VARCHAR NOT NULL, seg_ord INTEGER NOT NULL,
    gt1_01_set_id        INTEGER,
    gt1_02_guarantor_number VARCHAR,
    gt1_03_guarantor_name VARCHAR,
    gt1_05_address       VARCHAR,
    gt1_06_phone_home    VARCHAR,
    gt1_07_phone_business VARCHAR,
    gt1_08_birth_date    VARCHAR,
    gt1_09_sex           VARCHAR,                  -- 'F', 'M', 'U' and variants: 'f', 'Female', 'male', ...
    gt1_10_guarantor_type VARCHAR,
    gt1_11_relationship  VARCHAR,                  -- 'Self', 'Other', 'SLF', '1', '99', 'Self^Self', ...
    gt1_20_employment_status VARCHAR
);

-- hl7.billing: one row per BLG (ORM messages) | partition: received_month=YYYY-MM
CREATE TABLE hl7.billing (
    billing_uid          VARCHAR PRIMARY KEY,
    message_uid          VARCHAR NOT NULL REFERENCES hl7.message(message_uid),
    file_id              VARCHAR NOT NULL, seg_ord INTEGER NOT NULL,
    blg_01_1_when_to_charge VARCHAR,               -- 'T'
    blg_01_2_charge_at   TIMESTAMP,                -- BLG-1 component 2; NULL if it is not yyyymmdd[HHMM[SS]]
    blg_02_charge_type   VARCHAR,
    blg_03_account_id    VARCHAR
);
