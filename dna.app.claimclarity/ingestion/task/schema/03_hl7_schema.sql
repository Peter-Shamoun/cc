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
