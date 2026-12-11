-- =============================================================================
-- Gold layer of a customer's lake: the tables build_gold.py writes.
-- Generated from the builder's queries (python harness/render_schema.py); do not edit by hand.
--
-- In S3:  <gold>/<table>/received_month=YYYY-MM/part-NNNNNNNN-<8 hex>.parquet   (zstd, sorted by the key shown)
--         <gold>/_manifest.json lists the live parts; a part it does not list must not be read
-- received_month is the partition directory; the views expose it as the last column.
--
-- Three families, each present only where the lake's silver holds its files (detected, never configured):
--   835_837   the six 835 / 837P tables
--   277       status_277
--   hl7       the four HL7 tables
-- A lake that never received a 277 or an HL7 file has no parts, manifest entries or views for those tables.
--
-- To query it: build_gold.create_gold_views(connection, 's3://bucket/.../CUSTOMER/gold/') lays one view per table
-- of the families present and returns them; build_gold.gold_context(families) is the query agent's guide.
-- =============================================================================

-- -----------------------------------------------------------------------------
-- Family 835_837: 835 remittances and 837P claims (X12)
-- -----------------------------------------------------------------------------

-- payment_835: one row per 835 transaction (BPR / TRN). Sorted by (trn02_check_eft_number, payment_uid).
CREATE TABLE payment_835 (
    payment_uid                                VARCHAR,
    file_id                                    VARCHAR,
    bpr01_transaction_handling                 VARCHAR,
    bpr02_total_paid                           DECIMAL(18,2),
    bpr03_credit_debit                         VARCHAR,
    bpr04_payment_method                       VARCHAR,
    bpr16_effective_date                       DATE,
    trn02_check_eft_number                     VARCHAR,
    trn03_payer_id                             VARCHAR,
    dtm405_production_date                     DATE,
    n1_pr_payer_name                           VARCHAR,
    ref_2u_payer_id                            VARCHAR,
    n1_pe_payee_name                           VARCHAR,
    n1_pe_payee_id                             VARCHAR,
    ref_tj_payee_tax_id                        VARCHAR,
    received_month                             VARCHAR
);

-- claim_835: one row per CLP. Sorted by (clp01_patient_control_number, file_id, clp_ord_in_txn).
CREATE TABLE claim_835 (
    claim_payment_uid                          VARCHAR,
    payment_uid                                VARCHAR,
    file_id                                    VARCHAR,
    clp_ord_in_txn                             INTEGER,
    clp01_patient_control_number               VARCHAR,
    clp02_claim_status                         VARCHAR,
    clp03_total_charge                         DECIMAL(18,2),
    clp04_total_paid                           DECIMAL(18,2),
    clp05_patient_responsibility               DECIMAL(18,2),
    clp06_filing_indicator                     VARCHAR,
    clp07_payer_claim_control_number           VARCHAR,
    clp08_facility_type                        VARCHAR,
    clp09_frequency_code                       VARCHAR,
    nm1_qc_patient_last_name                   VARCHAR,
    nm1_qc_patient_first_name                  VARCHAR,
    nm1_qc_patient_id                          VARCHAR,
    nm1_il_insured_last_name                   VARCHAR,
    nm1_il_insured_first_name                  VARCHAR,
    nm1_il_insured_id                          VARCHAR,
    nm1_82_rendering_provider_id               VARCHAR,
    ref_1l_group_number                        VARCHAR,
    ref_ce_class_of_contract                   VARCHAR,
    ref_ea_medical_record_number               VARCHAR,
    dtm232_statement_from_date                 DATE,
    dtm233_statement_to_date                   DATE,
    dtm050_received_date                       DATE,
    amt_au_coverage_amount                     DECIMAL(18,2),
    moa_remark_codes                           VARCHAR[],
    n1_pr_payer_name                           VARCHAR,
    ref_2u_payer_id                            VARCHAR,
    trn03_payer_id                             VARCHAR,
    trn02_check_eft_number                     VARCHAR,
    bpr04_payment_method                       VARCHAR,
    bpr16_effective_date                       DATE,
    dtm405_production_date                     DATE,
    received_month                             VARCHAR
);

-- line_835: one row per SVC. Sorted by (clp01_patient_control_number, claim_payment_uid, svc_ord_in_claim).
CREATE TABLE line_835 (
    service_payment_uid                        VARCHAR,
    claim_payment_uid                          VARCHAR,
    file_id                                    VARCHAR,
    svc_ord_in_claim                           INTEGER,
    svc01_1_qualifier                          VARCHAR,
    svc01_2_procedure_code                     VARCHAR,
    svc01_modifiers                            VARCHAR[],
    svc02_charge                               DECIMAL(18,2),
    svc03_paid                                 DECIMAL(18,2),
    svc05_units_paid                           DECIMAL(18,4),
    svc06_2_procedure_code                     VARCHAR,
    svc07_original_units                       DECIMAL(18,4),
    ref_6r_line_item_control_number            VARCHAR,
    ref_0k_policy_form_id                      VARCHAR,
    dtm472_service_date                        DATE,
    amt_b6_allowed_amount                      DECIMAL(18,2),
    lq_remark_codes                            VARCHAR[],
    clp01_patient_control_number               VARCHAR,
    clp02_claim_status                         VARCHAR,
    clp07_payer_claim_control_number           VARCHAR,
    n1_pr_payer_name                           VARCHAR,
    trn03_payer_id                             VARCHAR,
    bpr16_effective_date                       DATE,
    received_month                             VARCHAR
);

-- adjustment_835: one row per CAS reason (claim level and line level). Sorted by (clp01_patient_control_number, claim_payment_uid, service_payment_uid, cas_ordinal, triplet_index).
CREATE TABLE adjustment_835 (
    adj_uid                                    VARCHAR,
    adj_level                                  VARCHAR,
    claim_payment_uid                          VARCHAR,
    service_payment_uid                        VARCHAR,
    file_id                                    VARCHAR,
    cas_ordinal                                INTEGER,
    triplet_index                              SMALLINT,
    cas_group_code                             VARCHAR,
    cas_reason_code                            VARCHAR,
    cas_amount                                 DECIMAL(18,2),
    cas_quantity                               DECIMAL(18,4),
    svc01_2_procedure_code                     VARCHAR,
    dtm472_service_date                        DATE,
    lq_remark_codes                            VARCHAR[],
    clp01_patient_control_number               VARCHAR,
    clp02_claim_status                         VARCHAR,
    clp07_payer_claim_control_number           VARCHAR,
    n1_pr_payer_name                           VARCHAR,
    trn03_payer_id                             VARCHAR,
    bpr16_effective_date                       DATE,
    received_month                             VARCHAR
);

-- claim_837: one row per CLM. Sorted by (clm01_patient_control_number, claim_uid).
CREATE TABLE claim_837 (
    claim_uid                                  VARCHAR,
    file_id                                    VARCHAR,
    bht04_date                                 DATE,
    clm01_patient_control_number               VARCHAR,
    clm02_total_charge                         DECIMAL(18,2),
    clm05_1_place_of_service                   VARCHAR,
    clm05_3_frequency_code                     VARCHAR,
    line_count                                 INTEGER,
    sbr01_payer_resp_seq                       VARCHAR,
    sbr03_group_number                         VARCHAR,
    sbr09_filing_indicator                     VARCHAR,
    nm1_pr_payer_name                          VARCHAR,
    nm1_pr_payer_id                            VARCHAR,
    nm1_il_subscriber_last_name                VARCHAR,
    nm1_il_subscriber_first_name               VARCHAR,
    nm1_il_subscriber_id                       VARCHAR,
    dmg_il_subscriber_birth_date               DATE,
    dmg_il_subscriber_gender                   VARCHAR,
    nm1_qc_patient_last_name                   VARCHAR,
    nm1_qc_patient_first_name                  VARCHAR,
    dmg_qc_patient_birth_date                  DATE,
    dmg_qc_patient_gender                      VARCHAR,
    nm1_85_billing_provider_name               VARCHAR,
    nm1_85_billing_provider_npi                VARCHAR,
    ref_ei_billing_provider_tax_id             VARCHAR,
    nm1_dn_referring_provider_last_name        VARCHAR,
    nm1_dn_referring_provider_first_name       VARCHAR,
    nm1_dn_referring_provider_npi              VARCHAR,
    nm1_77_service_facility_name               VARCHAR,
    nm1_77_service_facility_npi                VARCHAR,
    ref_x4_clia_number                         VARCHAR,
    ref_f8_original_reference_number           VARCHAR,
    ref_g1_prior_authorization_number          VARCHAR,
    ref_d9_claim_identifier                    VARCHAR,
    hi_abk_principal_diagnosis_code            VARCHAR,
    hi_diagnosis_codes                         VARCHAR[],
    received_month                             VARCHAR
);

-- line_837: one row per SV1. Sorted by (clm01_patient_control_number, claim_uid, lx01_line_number).
CREATE TABLE line_837 (
    line_uid                                   VARCHAR,
    claim_uid                                  VARCHAR,
    file_id                                    VARCHAR,
    lx01_line_number                           INTEGER,
    sv101_1_qualifier                          VARCHAR,
    sv101_2_procedure_code                     VARCHAR,
    sv101_modifiers                            VARCHAR[],
    sv101_7_description                        VARCHAR,
    sv102_charge                               DECIMAL(18,2),
    sv103_unit_basis                           VARCHAR,
    sv104_units                                DECIMAL(18,4),
    sv107_dx_pointers                          SMALLINT[],
    dtp472_service_date                        DATE,
    ref_6r_line_item_control_number            VARCHAR,
    clm01_patient_control_number               VARCHAR,
    clm05_1_place_of_service                   VARCHAR,
    clm05_3_frequency_code                     VARCHAR,
    bht04_date                                 DATE,
    nm1_pr_payer_name                          VARCHAR,
    nm1_pr_payer_id                            VARCHAR,
    hi_diagnosis_codes                         VARCHAR[],
    received_month                             VARCHAR
);

-- -----------------------------------------------------------------------------
-- Family 277: 277 claim acknowledgments and status responses (X12)
-- -----------------------------------------------------------------------------

-- status_277: one row per STC status at claim or line level. Sorted by (patient_control_number, report_uid, status_uid).
CREATE TABLE status_277 (
    status_uid                                 VARCHAR,
    report_uid                                 VARCHAR,
    line_report_uid                            VARCHAR,
    file_id                                    VARCHAR,
    status_level                               VARCHAR,
    report_kind                                VARCHAR,
    implementation                             VARCHAR,
    bht04_date                                 DATE,
    trn02_reference_id                         VARCHAR,
    patient_control_number                     VARCHAR,
    stc_composite_position                     SMALLINT,
    stc_category_code                          VARCHAR,
    stc_status_code                            VARCHAR,
    stc_entity_code                            VARCHAR,
    stc02_status_effective_date                DATE,
    stc03_action_code                          VARCHAR,
    stc04_charge_amount                        DECIMAL(18,2),
    ref_1k_payer_claim_control_number          VARCHAR,
    ref_d9_claim_identifier                    VARCHAR,
    ref_ej_patient_account_number              VARCHAR,
    dtp472_service_date                        DATE,
    svc01_2_procedure_code                     VARCHAR,
    svc01_modifiers                            VARCHAR[],
    svc02_charge                               DECIMAL(18,2),
    ref_fj_line_item_control_number            VARCHAR,
    nm1_pr_payer_name                          VARCHAR,
    nm1_pr_payer_id                            VARCHAR,
    nm1_provider_npi                           VARCHAR,
    nm1_patient_last_name                      VARCHAR,
    nm1_patient_first_name                     VARCHAR,
    nm1_patient_id                             VARCHAR,
    received_month                             VARCHAR
);

-- -----------------------------------------------------------------------------
-- Family hl7: HL7 v2 billing messages (BAR^P01, DFT^P03, ORM^O01)
-- -----------------------------------------------------------------------------

-- message_hl7: one row per message (MSH), with PID-8, PV1, its first IN1, its GT1, its BLG and its DG1 codes.
-- visit_uid is the message_uid of the message that opens the visit: a DFT joins the BAR immediately before it in the
-- file when both carry the same PV1-3, an ORM joins the DFT immediately before it. Sorted by (file_id, message_ord).
CREATE TABLE message_hl7 (
    message_uid                                VARCHAR,
    visit_uid                                  VARCHAR,
    file_id                                    VARCHAR,
    original_filename                          VARCHAR,
    message_ord                                INTEGER,
    msh_03_sending_application                 VARCHAR,
    msh_07_message_at                          TIMESTAMP,
    msh_09_1_message_code                      VARCHAR,
    msh_09_2_trigger_event                     VARCHAR,
    msh_10_control_id                          VARCHAR,
    pid_08_sex                                 VARCHAR,
    pv1_02_patient_class                       VARCHAR,
    pv1_03_assigned_location                   VARCHAR,
    pv1_07_1_attending_doctor_id               VARCHAR,
    pv1_07_2_attending_doctor_last_name        VARCHAR,
    pv1_07_3_attending_doctor_first_name       VARCHAR,
    pv1_08_1_referring_doctor_id               VARCHAR,
    pv1_08_2_referring_doctor_last_name        VARCHAR,
    pv1_08_3_referring_doctor_first_name       VARCHAR,
    diagnosis_count                            INTEGER,
    dg1_03_1_codes                             VARCHAR[],
    insurance_count                            INTEGER,
    in1_02_plan_id                             VARCHAR,
    in1_03_company_id                          VARCHAR,
    in1_04_company_name                        VARCHAR,
    in1_15_plan_type                           VARCHAR,
    gt1_09_sex                                 VARCHAR,
    gt1_10_guarantor_type                      VARCHAR,
    gt1_11_relationship                        VARCHAR,
    charge_count                               INTEGER,
    blg_01_2_charge_at                         TIMESTAMP,
    received_month                             VARCHAR
);

-- charge_hl7: one row per FT1, with its DFT's MSH / PID-8 / PV1 and, in the bar_ columns, the first IN1 and the DG1 codes
-- of the BAR that opens its visit (NULL when the visit has no BAR). Sorted by (file_id, message_uid, ft1_01_set_id, charge_uid).
CREATE TABLE charge_hl7 (
    charge_uid                                 VARCHAR,
    message_uid                                VARCHAR,
    visit_uid                                  VARCHAR,
    file_id                                    VARCHAR,
    original_filename                          VARCHAR,
    ft1_01_set_id                              INTEGER,
    ft1_04_transaction_at                      TIMESTAMP,
    ft1_06_transaction_type                    VARCHAR,
    ft1_07_transaction_code_1                  VARCHAR,
    ft1_07_transaction_code_2                  VARCHAR,
    ft1_08_description                         VARCHAR,
    ft1_10_quantity                            DECIMAL(18,4),
    ft1_16_location_1                          VARCHAR,
    ft1_16_location_2                          VARCHAR,
    msh_03_sending_application                 VARCHAR,
    msh_07_message_at                          TIMESTAMP,
    pid_08_sex                                 VARCHAR,
    pv1_03_assigned_location                   VARCHAR,
    pv1_07_1_attending_doctor_id               VARCHAR,
    pv1_07_2_attending_doctor_last_name        VARCHAR,
    pv1_08_1_referring_doctor_id               VARCHAR,
    bar_message_uid                            VARCHAR,
    bar_in1_02_plan_id                         VARCHAR,
    bar_in1_03_company_id                      VARCHAR,
    bar_in1_04_company_name                    VARCHAR,
    bar_in1_15_plan_type                       VARCHAR,
    bar_dg1_03_1_codes                         VARCHAR[],
    received_month                             VARCHAR
);

-- diagnosis_hl7: one row per DG1, with its BAR's MSH / PID-8 / PV1 and first IN1. Sorted by (file_id, message_uid, dg1_01_set_id, diagnosis_uid).
CREATE TABLE diagnosis_hl7 (
    diagnosis_uid                              VARCHAR,
    message_uid                                VARCHAR,
    visit_uid                                  VARCHAR,
    file_id                                    VARCHAR,
    original_filename                          VARCHAR,
    dg1_01_set_id                              INTEGER,
    dg1_02_coding_method                       VARCHAR,
    dg1_03_1_code                              VARCHAR,
    dg1_03_2_text                              VARCHAR,
    dg1_03_3_coding_system                     VARCHAR,
    dg1_04_description                         VARCHAR,
    dg1_06_diagnosis_type                      VARCHAR,
    msh_03_sending_application                 VARCHAR,
    msh_07_message_at                          TIMESTAMP,
    pid_08_sex                                 VARCHAR,
    pv1_03_assigned_location                   VARCHAR,
    pv1_07_1_attending_doctor_id               VARCHAR,
    pv1_07_2_attending_doctor_last_name        VARCHAR,
    in1_02_plan_id                             VARCHAR,
    in1_03_company_id                          VARCHAR,
    in1_04_company_name                        VARCHAR,
    in1_15_plan_type                           VARCHAR,
    received_month                             VARCHAR
);

-- insurance_hl7: one row per IN1, with its BAR's MSH / PID-8 / PV1 and DG1 codes. Sorted by (file_id, message_uid, in1_01_set_id, insurance_uid).
CREATE TABLE insurance_hl7 (
    insurance_uid                              VARCHAR,
    message_uid                                VARCHAR,
    visit_uid                                  VARCHAR,
    file_id                                    VARCHAR,
    original_filename                          VARCHAR,
    in1_01_set_id                              INTEGER,
    in1_02_plan_id                             VARCHAR,
    in1_03_company_id                          VARCHAR,
    in1_04_company_name                        VARCHAR,
    in1_08_group_number                        VARCHAR,
    in1_15_plan_type                           VARCHAR,
    in1_17_insured_relationship                VARCHAR,
    in1_22_cob_priority                        VARCHAR,
    in1_47_coverage_type                       VARCHAR,
    msh_03_sending_application                 VARCHAR,
    msh_07_message_at                          TIMESTAMP,
    pid_08_sex                                 VARCHAR,
    pv1_03_assigned_location                   VARCHAR,
    pv1_07_1_attending_doctor_id               VARCHAR,
    pv1_07_2_attending_doctor_last_name        VARCHAR,
    dg1_03_1_codes                             VARCHAR[],
    received_month                             VARCHAR
);
