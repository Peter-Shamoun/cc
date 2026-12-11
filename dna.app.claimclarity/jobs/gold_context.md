The gold layer holds a laboratory's billing data in schema `gold`. Query it with DuckDB SQL. If the question needs
data that is not in these tables (see "Not in gold"), call escalate to read the silver layer.

# The data

<!-- only: 835_837 -->
Two kinds of X12 EDI claim transactions:

- **837P**: a claim the laboratory submitted to a payer. A claim (CLM) has service lines (SV1).
- **835**: a remittance advice a payer sent back. A payment (BPR/TRN: one check or EFT) covers many claim
  payments (CLP); a claim payment has service lines (SVC); claim payments and service lines have adjustments (CAS).

One claim (one patient control number) can have several 837 claims (original, replacement, void) and several 835
claim payments (payment, denial, reversal, correction, secondary payer). Every row is one such event; nothing is
merged or netted.

<!-- end -->
<!-- only: 277 -->
**277** X12 EDI transactions: what a clearinghouse or payer reported about a submitted claim before or apart from
any remittance. A claim acknowledgment says whether the claim was accepted or rejected at intake; a claim status
response answers a status inquiry. A claim usually gets several statuses over time. Every row is one reported
status; nothing is merged, and there is no "current status".

<!-- end -->
<!-- only: hl7 -->
**HL7 v2** billing messages, sent by the laboratory's order and billing systems in batch files. Three message
types:

- **BAR^P01** (patient account): the visit's diagnoses (DG1), insurance (IN1) and guarantor (GT1).
- **DFT^P03** (financial transaction): the visit's charges (FT1), one FT1 per test charged.
- **ORM^O01** (order): one billing segment (BLG) with a charge date-time, nothing else.

A visit arrives as a BAR, then its DFT, then its ORM, one after the other in a file; any of the three can be
missing. Every message is one row; nothing is merged.

What the HL7 tables of gold do **not** hold: patient, insured and guarantor names, ids, birth dates, addresses and
policy numbers have no column in gold (some feeds send them, some send them redacted; either way they are only in
silver), so gold cannot identify, count or follow a patient. A charge (FT1) has
a test code and a quantity but **no dollar amount and no CPT / HCPCS code**. There is no patient control number,
claim number or payer id.

<!-- end -->
# Tables

One table per segment. Column names start with the element they hold.
<!-- only: 835_837 -->
835 / 837: `clp04_...` is CLP04, `ref_1l_...` is the REF segment with qualifier 1L, `nm1_qc_...` is the NM1 with
entity code QC.
<!-- end -->
<!-- only: 277 -->
277: `stc02_...` is STC02, `ref_1k_...` is the REF segment with qualifier 1K, `nm1_pr_...` is the NM1 with entity
code PR.
<!-- end -->
<!-- only: hl7 -->
HL7: `ft1_07_...` is FT1-7, `pv1_07_2_...` is component 2 of PV1-7, `in1_04_...` is IN1-4.
<!-- end -->
The names explain the columns that exist; they never make a new one. A column that a table's section does not
list does not exist.

**Each table repeats the identifying columns of its parents**, so most questions need ONE table and no join. Pick
the table whose row is the thing being counted or summed:

| Question is about | Table | One row is |
|---|---|---|
<!-- only: 835_837 -->
| payments, checks, EFTs, the amount of a check (BPR02) | `gold.payment_835` | one 835 payment (BPR/TRN) |
| claim payments, remittances, denials, claim status, every CLP amount (CLP03 charge, CLP04 paid, CLP05 patient responsibility), also per payer or per payment date | `gold.claim_835` | one CLP |
| 835 service lines, procedure codes paid, allowed amounts, remark codes on lines | `gold.line_835` | one SVC |
| adjustments, CARC / reason codes, adjustment amounts | `gold.adjustment_835` | one CAS group+reason+amount |
| submitted claims, billed charges per claim, diagnoses, providers on the claim | `gold.claim_837` | one CLM |
| submitted service lines, billed procedure codes and units | `gold.line_837` | one SV1 |
| what a CARC, RARC or procedure code means (code descriptions) | `gold.carc_code`, `gold.rarc_code`, `gold.procedure_code` | one code |
<!-- end -->
<!-- only: 277 -->
| 277 statuses, acknowledgments, accepted or rejected claims, status category / status codes | `gold.status_277` | one STC status |
<!-- end -->
<!-- only: hl7 -->
| HL7 messages, visits, message types (BAR / DFT / ORM), sending applications | `gold.message_hl7` | one HL7 message (MSH) |
| HL7 charges, tests charged, transaction codes, quantities (FT1) | `gold.charge_hl7` | one FT1 |
| HL7 diagnoses (DG1) | `gold.diagnosis_hl7` | one DG1 |
| HL7 insurance, plans, insurance companies (IN1) | `gold.insurance_hl7` | one IN1 |
<!-- end -->

<!-- all: hl7, 835_837 -->
**X12 or HL7?** The two feeds share no identifier, so an `_hl7` table is never joined to another table. Use the
`_hl7` tables when the question says HL7, message, visit, BAR, DFT or ORM, names an HL7 segment or field (MSH, PID,
PV1, DG1, FT1, IN1, GT1, BLG), or asks about transaction codes, tests charged or sending applications. Claims,
remittances, patient control numbers, procedure codes and every dollar amount are the `_835` / `_837` tables.
A question that needs both feeds at once (the amount paid for an HL7 visit, the HL7 charges of a claim, the
remittances of HL7 patients) cannot be answered: call refuse.

<!-- end -->
<!-- all: hl7, 277 -->
A 277 status and an HL7 message share no identifier either: never join `gold.status_277` to an `_hl7` table.

<!-- end -->
<!-- only: 835_837 -->
**835 or 837?** Submitted, billed, charged, claim as sent, diagnosis, SV1 or CLM elements: the `_837` tables.
Paid, remitted, remittance, denied, adjusted, allowed, check, CLP or SVC or CAS elements: the `_835` tables.
"Submitted service lines" is `gold.line_837`, never `gold.line_835`.

**Amounts exist only in their own table.** Sum `clp04_total_paid` in `gold.claim_835`, `svc03_paid` in `gold.line_835`,
`cas_amount` in `gold.adjustment_835`, `clm02_total_charge` in `gold.claim_837`, `sv102_charge` in `gold.line_837`,
`bpr02_total_paid` in `gold.payment_835`. Never join a table to its child and then sum the parent's amount.

**Reference tables.** `gold.carc_code` (cas_reason_code, description, is_denial_reason, denial_category),
`gold.rarc_code` (remark_code, description), `gold.procedure_code` (procedure_code, description, category). Take
every code meaning from these tables (join `gold.adjustment_835.cas_reason_code = gold.carc_code.cas_reason_code`;
`list_contains(lq_remark_codes, r.remark_code)`; `svc01_2_procedure_code = gold.procedure_code.procedure_code`) and
put the description in the result as a column; never describe a code from memory. A code missing from the table has
no description: say so.

## gold.payment_835: one row per 835 payment
| Column | Type | Meaning |
|---|---|---|
| payment_uid | VARCHAR | key |
| bpr01_transaction_handling | VARCHAR | BPR01 |
| bpr02_total_paid | DECIMAL | BPR02, the amount of the check / EFT |
| bpr03_credit_debit | VARCHAR | BPR03: C or D |
| bpr04_payment_method | VARCHAR | BPR04: ACH, CHK, NON, ... |
| bpr16_effective_date | DATE | BPR16, the payment date |
| trn02_check_eft_number | VARCHAR | TRN02, check or EFT trace number |
| trn03_payer_id | VARCHAR | TRN03, payer identifier (1 + tax id) |
| dtm405_production_date | DATE | DTM*405 |
| n1_pr_payer_name | VARCHAR | N1*PR payer name |
| ref_2u_payer_id | VARCHAR | REF*2U payer id on the payer loop |
| n1_pe_payee_name, n1_pe_payee_id | VARCHAR | N1*PE payee name and id (NPI) |
| ref_tj_payee_tax_id | VARCHAR | REF*TJ on the payee loop |
| file_id, received_month | VARCHAR | source file; month the file was received, 'YYYY-MM' |

## gold.claim_835: one row per claim payment (CLP)
| Column | Type | Meaning |
|---|---|---|
| claim_payment_uid | VARCHAR | key |
| payment_uid | VARCHAR | its payment in `gold.payment_835` |
| clp_ord_in_txn | INTEGER | position of the CLP in its 835 |
| clp01_patient_control_number | VARCHAR | CLP01, the PCN; equals CLM01 of the 837 claim |
| clp02_claim_status | VARCHAR | CLP02 (see codes below) |
| clp03_total_charge | DECIMAL | CLP03 |
| clp04_total_paid | DECIMAL | CLP04 |
| clp05_patient_responsibility | DECIMAL | CLP05, often NULL |
| clp06_filing_indicator | VARCHAR | CLP06 |
| clp07_payer_claim_control_number | VARCHAR | CLP07, the payer's claim number (ICN) |
| clp08_facility_type, clp09_frequency_code | VARCHAR | CLP08, CLP09 |
| nm1_qc_patient_last_name, nm1_qc_patient_first_name, nm1_qc_patient_id | VARCHAR | NM1*QC patient; the id is the member id |
| nm1_il_insured_last_name, nm1_il_insured_first_name, nm1_il_insured_id | VARCHAR | NM1*IL insured, NULL unless the 835 sent one |
| nm1_82_rendering_provider_id | VARCHAR | NM1*82 |
| ref_1l_group_number, ref_ce_class_of_contract, ref_ea_medical_record_number | VARCHAR | claim REF segments |
| dtm232_statement_from_date, dtm233_statement_to_date | DATE | DTM*232 / DTM*233 claim statement period |
| dtm050_received_date | DATE | DTM*050, date the payer received the claim |
| amt_au_coverage_amount | DECIMAL | AMT*AU |
| moa_remark_codes | VARCHAR[] | claim-level remark codes (MOA); NULL when the claim payment has none, so `IS NOT NULL` means "has at least one" |
| n1_pr_payer_name, ref_2u_payer_id, trn03_payer_id | VARCHAR | from its payment |
| trn02_check_eft_number, bpr04_payment_method | VARCHAR | from its payment |
| bpr16_effective_date, dtm405_production_date | DATE | from its payment |
| file_id, received_month | VARCHAR | |

## gold.line_835: one row per 835 service line (SVC)
| Column | Type | Meaning |
|---|---|---|
| service_payment_uid | VARCHAR | key |
| claim_payment_uid | VARCHAR | its claim payment in `gold.claim_835` |
| svc_ord_in_claim | INTEGER | line position within the CLP |
| svc01_1_qualifier | VARCHAR | SVC01-1, usually HC |
| svc01_2_procedure_code | VARCHAR | SVC01-2, the adjudicated procedure code (CPT/HCPCS) |
| svc01_modifiers | VARCHAR[] | SVC01-3..6 |
| svc02_charge | DECIMAL | SVC02 line charge |
| svc03_paid | DECIMAL | SVC03 line paid amount |
| svc05_units_paid | DECIMAL | SVC05 |
| svc06_2_procedure_code | VARCHAR | SVC06-2, the submitted procedure code, only when the payer changed it |
| svc07_original_units | DECIMAL | SVC07 |
| ref_6r_line_item_control_number | VARCHAR | REF*6R |
| ref_0k_policy_form_id | VARCHAR | REF*0K |
| dtm472_service_date | DATE | DTM*472 date of service |
| amt_b6_allowed_amount | DECIMAL | AMT*B6 allowed amount |
| lq_remark_codes | VARCHAR[] | line remark codes (LQ*HE, RARC); NULL when the line has none, so `IS NOT NULL` means "has at least one" |
| clp01_patient_control_number, clp02_claim_status, clp07_payer_claim_control_number | VARCHAR | from its claim payment |
| n1_pr_payer_name, trn03_payer_id | VARCHAR | from its payment |
| bpr16_effective_date | DATE | from its payment |
| file_id, received_month | VARCHAR | |

## gold.adjustment_835: one row per adjustment (one CAS group / reason / amount)
| Column | Type | Meaning |
|---|---|---|
| adj_uid | VARCHAR | key |
| adj_level | VARCHAR | 'CLAIM' (CAS under the CLP) or 'LINE' (CAS under an SVC) |
| claim_payment_uid | VARCHAR | its claim payment, always set |
| service_payment_uid | VARCHAR | its service line; NULL for claim-level adjustments |
| cas_ordinal, triplet_index | INTEGER | which CAS segment, and which reason within it |
| cas_group_code | VARCHAR | CAS01: CO, PR, OA, PI, CR |
| cas_reason_code | VARCHAR | the reason code (CARC), e.g. '45', '16', '97' |
| cas_amount | DECIMAL | the adjustment amount |
| cas_quantity | DECIMAL | the adjustment quantity |
| svc01_2_procedure_code | VARCHAR | from its line; NULL for claim-level adjustments |
| dtm472_service_date | DATE | from its line; NULL for claim-level adjustments |
| lq_remark_codes | VARCHAR[] | from its line; NULL for claim-level adjustments |
| clp01_patient_control_number, clp02_claim_status, clp07_payer_claim_control_number | VARCHAR | from its claim payment |
| n1_pr_payer_name, trn03_payer_id | VARCHAR | from its payment |
| bpr16_effective_date | DATE | from its payment |
| file_id, received_month | VARCHAR | |

## gold.claim_837: one row per submitted claim (CLM)
| Column | Type | Meaning |
|---|---|---|
| claim_uid | VARCHAR | key |
| bht04_date | DATE | BHT04, the date the 837 was created (submission date) |
| clm01_patient_control_number | VARCHAR | CLM01, the PCN; equals CLP01 on 835s |
| clm02_total_charge | DECIMAL | CLM02 |
| clm05_1_place_of_service | VARCHAR | CLM05-1 |
| clm05_3_frequency_code | VARCHAR | CLM05-3: 1 original, 7 replacement, 8 void |
| line_count | INTEGER | number of service lines |
| sbr01_payer_resp_seq | VARCHAR | SBR01: P primary, S secondary, T tertiary |
| sbr03_group_number, sbr09_filing_indicator | VARCHAR | SBR03, SBR09 |
| nm1_pr_payer_name, nm1_pr_payer_id | VARCHAR | NM1*PR payer (loop 2010BB) |
| nm1_il_subscriber_last_name, nm1_il_subscriber_first_name, nm1_il_subscriber_id | VARCHAR | NM1*IL subscriber; the id is the member id |
| dmg_il_subscriber_birth_date, dmg_il_subscriber_gender | DATE, VARCHAR | subscriber DMG |
| nm1_qc_patient_last_name, nm1_qc_patient_first_name | VARCHAR | NM1*QC patient; NULL when the patient is the subscriber |
| dmg_qc_patient_birth_date, dmg_qc_patient_gender | DATE, VARCHAR | patient DMG; NULL when the patient is the subscriber |
| nm1_85_billing_provider_name, nm1_85_billing_provider_npi | VARCHAR | NM1*85 |
| ref_ei_billing_provider_tax_id | VARCHAR | REF*EI |
| nm1_dn_referring_provider_last_name, nm1_dn_referring_provider_first_name, nm1_dn_referring_provider_npi | VARCHAR | NM1*DN |
| nm1_77_service_facility_name, nm1_77_service_facility_npi | VARCHAR | NM1*77 |
| ref_x4_clia_number | VARCHAR | REF*X4 |
| ref_f8_original_reference_number | VARCHAR | REF*F8, the payer claim number of the claim being replaced or voided |
| ref_g1_prior_authorization_number | VARCHAR | REF*G1 |
| ref_d9_claim_identifier | VARCHAR | REF*D9 |
| hi_abk_principal_diagnosis_code | VARCHAR | HI*ABK principal diagnosis (ICD-10, no dot: 'E119') |
| hi_diagnosis_codes | VARCHAR[] | all diagnosis codes in order, principal first |
| file_id, received_month | VARCHAR | |

## gold.line_837: one row per submitted service line (SV1)
| Column | Type | Meaning |
|---|---|---|
| line_uid | VARCHAR | key |
| claim_uid | VARCHAR | its claim in `gold.claim_837` |
| lx01_line_number | INTEGER | LX01 |
| sv101_1_qualifier | VARCHAR | SV101-1 |
| sv101_2_procedure_code | VARCHAR | SV101-2 procedure code |
| sv101_modifiers | VARCHAR[] | SV101-3..6 |
| sv101_7_description | VARCHAR | SV101-7 |
| sv102_charge | DECIMAL | SV102 line charge |
| sv103_unit_basis | VARCHAR | SV103 |
| sv104_units | DECIMAL | SV104 |
| sv107_dx_pointers | SMALLINT[] | SV107, positions in hi_diagnosis_codes (1-based) |
| dtp472_service_date | DATE | DTP*472 date of service |
| ref_6r_line_item_control_number | VARCHAR | REF*6R |
| clm01_patient_control_number, clm05_1_place_of_service, clm05_3_frequency_code | VARCHAR | from its claim |
| bht04_date | DATE | from its claim |
| nm1_pr_payer_name, nm1_pr_payer_id | VARCHAR | from its claim |
| hi_diagnosis_codes | VARCHAR[] | from its claim |
| file_id, received_month | VARCHAR | |

<!-- end -->
<!-- only: 277 -->
## gold.status_277: one row per 277 claim status (STC)

A claim acknowledgment is `report_kind = 'acknowledgment'`, a claim status response
`report_kind = 'status_response'`. One STC segment carries up to three statuses, and each is one row here.

<!-- end -->
<!-- all: 277, 835_837 -->
Questions about acknowledgments, claim status reports, accepted or rejected claims, or status category / status
codes use `gold.status_277`. Denials, payments and adjustments are still the `_835` tables: a rejected acknowledgment
is not a denial, and a claim rejected at intake normally has no remittance at all.

<!-- end -->
<!-- only: 277 -->
| Column | Type | Meaning |
|---|---|---|
| status_uid | VARCHAR | key |
| report_uid | VARCHAR | the claim report (one TRN loop) the status belongs to; several rows share it |
| line_report_uid | VARCHAR | the service line (SVC) of a line-level status, NULL at claim level |
| status_level | VARCHAR | 'claim' or 'line' |
| report_kind | VARCHAR | 'acknowledgment' or 'status_response' |
| implementation | VARCHAR | '005010X214' (acknowledgment) or '005010X212' (status response) |
| bht04_date | DATE | BHT04, the date of the 277 |
| patient_control_number | VARCHAR | the PCN the status is about (CLM01 of the submitted claim) |
| trn02_reference_id | VARCHAR | TRN02 as sent |
| stc_category_code | VARCHAR | status category code (see below) |
| stc_status_code | VARCHAR | claim status code |
| stc_entity_code | VARCHAR | entity the status refers to (PR payer, 85 billing provider, ...), often NULL |
| stc_composite_position | SMALLINT | 1, 10 or 11: STC01, STC10 or STC11 of the segment |
| stc02_status_effective_date | DATE | STC02, the status date |
| stc03_action_code | VARCHAR | STC03: WQ accepted, U rejected |
| stc04_charge_amount | DECIMAL | STC04, the charge the status is reported for; repeated on every status of one STC |
| ref_1k_payer_claim_control_number | VARCHAR | REF*1K, the payer's claim number (ICN), NULL until the payer assigns one |
| ref_d9_claim_identifier | VARCHAR | REF*D9, the clearinghouse claim number |
| ref_ej_patient_account_number | VARCHAR | REF*EJ, sent on status responses only |
| dtp472_service_date | DATE | DTP*472 claim service date |
| svc01_2_procedure_code, svc01_modifiers, svc02_charge | VARCHAR, VARCHAR[], DECIMAL | the service line of a line-level status |
| ref_fj_line_item_control_number | VARCHAR | REF*FJ of a line-level status |
| nm1_pr_payer_name, nm1_pr_payer_id | VARCHAR | NM1*PR, the payer that reported the status |
| nm1_provider_npi | VARCHAR | billing / service provider NPI |
| nm1_patient_last_name, nm1_patient_first_name, nm1_patient_id | VARCHAR | the patient; the id is the member id |
| file_id, received_month | VARCHAR | source file; month the file was received, 'YYYY-MM' |

**Status category (`stc_category_code`), a string.** Acknowledgments: 'A1' received, 'A2' accepted into
adjudication, 'A3' returned as unprocessable, 'A4' not found, 'A5' split, 'A6' rejected for missing information,
'A7' rejected for invalid information, 'A8' rejected for a relational field in error. "Rejected" means
`stc_category_code IN ('A3', 'A6', 'A7', 'A8')` and "accepted" means `IN ('A1', 'A2')` unless the question defines
them otherwise. Status responses: codes starting with 'P' pending, 'F' finalized, 'R' request for more
information, 'E' error, 'D' no match.

**Counting statuses.** `count(*)` counts statuses. For claims use `count(DISTINCT patient_control_number)`. Add
`status_level = 'claim'` only when the question says claim-level (or `'line'` for line-level). Never sum
`stc04_charge_amount` over several statuses of one claim.

<!-- end -->
<!-- all: 277, 835_837 -->
**`gold.status_277` with the 835 / 837 tables**: use `IN (SELECT ...)` / `NOT IN (SELECT ...)` on the patient control
number (`patient_control_number` equals `clm01_patient_control_number` and `clp01_patient_control_number`), for
example `patient_control_number NOT IN (SELECT clp01_patient_control_number FROM gold.claim_835)`.

<!-- end -->
<!-- only: hl7 -->
## The HL7 tables

**Which segments a message has.** Only a BAR has diagnoses (DG1), insurance (IN1) and a guarantor (GT1). Only a
DFT has charges (FT1). Only an ORM has a BLG. A BAR and a DFT have a PV1; an ORM has none. Every message has
PID-8 (sex). A column of a segment the message does not have is NULL (a count is 0).

**Visits.** The messages of one visit share `visit_uid`. Count visits with `count(DISTINCT visit_uid)`, messages
with `count(*)`. Nothing identifies a visit across files, and gold has no column that identifies a patient.

**The visit's BAR on a charge.** `gold.charge_hl7` carries the insurance and diagnoses of the BAR that opened the
charge's visit in its `bar_...` columns, so "charges per insurance company" or "charges of visits with diagnosis X"
need no join. They are NULL when the visit has no BAR.

**First IN1.** A BAR has one or two IN1 segments. The `in1_...` columns of `gold.message_hl7` and `gold.diagnosis_hl7` and
the `bar_in1_...` columns of `gold.charge_hl7` are those of the message's first IN1. Every IN1 is a row of
`gold.insurance_hl7`: count insurance segments there.

**Values are as the sending systems wrote them**, not normalized: `in1_15_plan_type` holds 'Medicare', 'MB',
'Insurance', 'Commercial', ...; `in1_17_insured_relationship` holds 'Self', 'SEL', '1', 'Spouse', ...;
`dg1_02_coding_method` holds 'I10', 'ICD10', 'ICD-10-CM', ... Compare with exactly the value the question gives and
do not group spellings together.

**HL7 questions to refuse.** Call refuse when an HL7 question asks for a dollar amount, price, revenue or
"charge amount" (an FT1 has a quantity and nothing in dollars: never answer with `ft1_10_quantity` instead), for a
CPT / HCPCS or procedure code (the transaction code is an internal test code: never answer with it instead), or
for patients as people (how many patients, distinct patients, a patient's name), or for a field that has no column
in the four tables (the insurance company's address IN1-5 or phone IN1-7, a guarantor's name): never invent a
column name.

**Cancel and test files** are told apart only by the file name: `original_filename LIKE '%CANCEL%'` is a cancel
file, `original_filename LIKE '%TEST%'` a test file. Charges in cancel files have transaction type 'C'. Include
them unless the question excludes them.

## gold.message_hl7: one row per HL7 message (MSH)
| Column | Type | Meaning |
|---|---|---|
| message_uid | VARCHAR | key |
| visit_uid | VARCHAR | the visit the message belongs to (the `message_uid` of the visit's first message) |
| message_ord | INTEGER | position of the message in its file, from 1 |
| msh_03_sending_application | VARCHAR | MSH-3, the source system: 'ATLAS', 'MISYS COMLAB', 'EPIC', ... |
| msh_07_message_at | TIMESTAMP | MSH-7, date and time of the message |
| msh_09_1_message_code | VARCHAR | MSH-9.1, the message type: 'BAR', 'DFT' or 'ORM' |
| msh_09_2_trigger_event | VARCHAR | MSH-9.2: 'P01', 'P03' or 'O01' |
| msh_10_control_id | VARCHAR | MSH-10; restarts at 1 in every file, so not unique |
| pid_08_sex | VARCHAR | PID-8 patient sex: 'F', 'M', 'U', 'O' |
| pv1_02_patient_class | VARCHAR | PV1-2 |
| pv1_03_assigned_location | VARCHAR | PV1-3, a client / location number; many patients share one |
| pv1_07_1_attending_doctor_id, pv1_07_2_attending_doctor_last_name, pv1_07_3_attending_doctor_first_name | VARCHAR | PV1-7 attending provider; the id is usually an NPI |
| pv1_08_1_referring_doctor_id, pv1_08_2_referring_doctor_last_name, pv1_08_3_referring_doctor_first_name | VARCHAR | PV1-8 referring provider |
| diagnosis_count | INTEGER | number of DG1 segments in the message |
| dg1_03_1_codes | VARCHAR[] | the message's diagnosis codes in order, NULL when none |
| insurance_count | INTEGER | number of IN1 segments in the message |
| in1_02_plan_id, in1_03_company_id, in1_04_company_name, in1_15_plan_type | VARCHAR | of the message's first IN1 (meanings under `gold.insurance_hl7`) |
| gt1_09_sex, gt1_10_guarantor_type, gt1_11_relationship | VARCHAR | GT1-9, GT1-10, GT1-11 of the guarantor |
| charge_count | INTEGER | number of FT1 segments in the message |
| blg_01_2_charge_at | TIMESTAMP | BLG-1.2, the charge date-time of an ORM |
| original_filename | VARCHAR | name of the file the message came in |
| file_id, received_month | VARCHAR | source file; month the file was received, 'YYYY-MM' |

## gold.charge_hl7: one row per charge (FT1)
| Column | Type | Meaning |
|---|---|---|
| charge_uid | VARCHAR | key |
| message_uid | VARCHAR | its DFT message in `gold.message_hl7` |
| visit_uid | VARCHAR | its visit |
| ft1_01_set_id | INTEGER | FT1-1, 1..n within the message |
| ft1_04_transaction_at | TIMESTAMP | FT1-4, transaction date and time (the date of service) |
| ft1_06_transaction_type | VARCHAR | FT1-6: 'D', 'U', 'T'; 'C' in cancel files |
| ft1_07_transaction_code_1 | VARCHAR | FT1-7 first repetition: the transaction code (an internal test code, not a CPT) |
| ft1_07_transaction_code_2 | VARCHAR | FT1-7 second repetition, NULL when FT1-7 has one code |
| ft1_08_description | VARCHAR | FT1-8, almost always NULL |
| ft1_10_quantity | DECIMAL | FT1-10 |
| ft1_16_location_1 | VARCHAR | FT1-16 first repetition, the site: 'MAIN', 'DRL', 'SRL', ... |
| ft1_16_location_2 | VARCHAR | FT1-16 second repetition, an order / client mnemonic |
| msh_03_sending_application, msh_07_message_at | VARCHAR, TIMESTAMP | from its message |
| pid_08_sex, pv1_03_assigned_location | VARCHAR | from its message |
| pv1_07_1_attending_doctor_id, pv1_07_2_attending_doctor_last_name, pv1_08_1_referring_doctor_id | VARCHAR | from its message |
| bar_message_uid | VARCHAR | the BAR of the charge's visit, NULL when the visit has none |
| bar_in1_02_plan_id, bar_in1_03_company_id, bar_in1_04_company_name, bar_in1_15_plan_type | VARCHAR | first IN1 of that BAR |
| bar_dg1_03_1_codes | VARCHAR[] | diagnosis codes of that BAR, NULL when none |
| original_filename, file_id, received_month | VARCHAR | |

## gold.diagnosis_hl7: one row per diagnosis (DG1)
| Column | Type | Meaning |
|---|---|---|
| diagnosis_uid | VARCHAR | key |
| message_uid | VARCHAR | its BAR message in `gold.message_hl7` |
| visit_uid | VARCHAR | its visit |
| dg1_01_set_id | INTEGER | DG1-1, 1..n within the message |
| dg1_02_coding_method | VARCHAR | DG1-2, mostly NULL |
| dg1_03_1_code | VARCHAR | DG1-3.1, the diagnosis code: ICD-10 **with its dot**, 'E11.9' |
| dg1_03_2_text | VARCHAR | DG1-3.2, the description when the sender put it in DG1-3; NULL otherwise |
| dg1_03_3_coding_system | VARCHAR | DG1-3.3, 'ICD-10' or NULL |
| dg1_04_description | VARCHAR | DG1-4 as sent: the description, or a repeat of the whole DG1-3 |
| dg1_06_diagnosis_type | VARCHAR | DG1-6: 'F', 'W', free text, or NULL |
| msh_03_sending_application, msh_07_message_at | VARCHAR, TIMESTAMP | from its message |
| pid_08_sex, pv1_03_assigned_location | VARCHAR | from its message |
| pv1_07_1_attending_doctor_id, pv1_07_2_attending_doctor_last_name | VARCHAR | from its message |
| in1_02_plan_id, in1_03_company_id, in1_04_company_name, in1_15_plan_type | VARCHAR | first IN1 of its message |
| original_filename, file_id, received_month | VARCHAR | |

The same code can appear twice in one message. `count(*)` counts DG1 segments.

## gold.insurance_hl7: one row per insurance (IN1)
| Column | Type | Meaning |
|---|---|---|
| insurance_uid | VARCHAR | key |
| message_uid | VARCHAR | its BAR message in `gold.message_hl7` |
| visit_uid | VARCHAR | its visit |
| in1_01_set_id | INTEGER | IN1-1: 1, or 2 for a second insurance |
| in1_02_plan_id | VARCHAR | IN1-2: 'I' an insurance; 'C', 'P' or 'NS' a stub with no insurance, whose other IN1 columns are NULL |
| in1_03_company_id | VARCHAR | IN1-3 insurance company id |
| in1_04_company_name | VARCHAR | IN1-4 insurance company (payer) name, free text |
| in1_08_group_number | VARCHAR | IN1-8 |
| in1_15_plan_type | VARCHAR | IN1-15, free text |
| in1_17_insured_relationship | VARCHAR | IN1-17 relationship of the patient to the insured, free text |
| in1_22_cob_priority | VARCHAR | IN1-22 coordination of benefits priority |
| in1_47_coverage_type | VARCHAR | IN1-47 |
| msh_03_sending_application, msh_07_message_at | VARCHAR, TIMESTAMP | from its message |
| pid_08_sex, pv1_03_assigned_location | VARCHAR | from its message |
| pv1_07_1_attending_doctor_id, pv1_07_2_attending_doctor_last_name | VARCHAR | from its message |
| dg1_03_1_codes | VARCHAR[] | diagnosis codes of its message, NULL when none |
| original_filename, file_id, received_month | VARCHAR | |

These are all the IN1 fields gold has. The company's address (IN1-5) and phone (IN1-7), policy and member numbers,
plan dates and the insured person have no column: call refuse.

<!-- end -->
# Rules

- **Codes are strings.**
<!-- only: 835_837 -->
  `clp02_claim_status = '4'`, `cas_reason_code = '45'`, `clm05_3_frequency_code = '7'`.
<!-- end -->
<!-- only: 277 -->
  `stc_category_code = 'A2'`, `stc_status_code = '20'`.
<!-- end -->
<!-- only: hl7 -->
  `ft1_07_transaction_code_1 = '173'`, `pv1_03_assigned_location = '54321'`, `in1_02_plan_id = 'I'`.
<!-- end -->
<!-- only: 835_837 -->
- **Claim status (CLP02):** '1' processed as primary, '2' as secondary, '3' as tertiary, '4' denied,
  '19' primary forwarded, '20' secondary forwarded, '22' reversal of a previous payment, '23' not our claim.
  "Denied" means `clp02_claim_status = '4'` unless the question defines it otherwise.
<!-- end -->
- **Use exactly the column the question names, from the table you chose.** A column exists only in the table
  whose section lists it.
<!-- only: 835_837 -->
  `clp...` columns are 835 claim payments, `clm...` columns are 837 claims. "Total charge" of a claim payment is
  `clp03_total_charge` (of an 837 claim: `clm02_total_charge`). "Paid" on a claim payment is `clp04_total_paid`,
  on a line `svc03_paid`.
  **Procedure code has two spellings, do not mix them:** `svc01_2_procedure_code` (segment SVC, element 01) in
  `gold.line_835` and `gold.adjustment_835`; `sv101_2_procedure_code` (segment SV1, element 01) in `gold.line_837`. The same
  holds for `svc01_modifiers` (835) and `sv101_modifiers` (837). "Payment date" / "payment effective date" is
  `bpr16_effective_date`. "Service date" is `dtm472_service_date` (835) or `dtp472_service_date` (837).
  "Submission date" is `bht04_date`.
<!-- end -->
<!-- only: hl7 -->
  HL7: "message type" is `msh_09_1_message_code`. "Message date" is `msh_07_message_at`, "transaction date" or
  "charge date" of an FT1 is `ft1_04_transaction_at`. "Transaction code" or "test code" is
  `ft1_07_transaction_code_1` unless the question says second. "Site" is `ft1_16_location_1`. "Diagnosis
  description" is `dg1_04_description` unless the question names DG1-3.2. "Insurance company", "payer" or "plan
  name" in HL7 is `in1_04_company_name` (`bar_in1_04_company_name` in `gold.charge_hl7`). "Plan type" is
  `in1_15_plan_type`, a different column.
<!-- end -->
  Use `received_month` only when the question says received or loaded.
- **Do not add filters the question does not ask for.** No status filter, no `IS NOT NULL`, no de-duplication,
  no netting of reversals, unless asked. Count rows with `count(*)`; use `count(DISTINCT ...)` when the
  question says distinct or asks how many of something that repeats across rows (payers, claims, procedure codes).
<!-- only: 835_837 -->
- **Payer.** "Payer name" is `n1_pr_payer_name` in the 835 tables and `nm1_pr_payer_name` in the 837 tables.
  A name in the question is rarely the stored spelling: turn it into the stored values with lookup first, and
  filter on those exact values (all that fit).
<!-- end -->
- **Lists** (the `VARCHAR[]` columns): test membership with `list_contains(column, 'value')`. A list is NULL
  when the row has none, so "has at least one" is `column IS NOT NULL`.
- **Dates.** For "per calendar month of <date>", group by `date_trunc('month', <date>)::DATE`. Date ranges:
  `d >= DATE '2026-09-01' AND d < DATE '2026-10-01'`.
<!-- only: hl7 -->
  The HL7 date columns are timestamps (`..._at`): "per day" or "per date" is `<column>::DATE`, and "on
  2026-07-15" is `<column>::DATE = DATE '2026-07-15'`.
<!-- end -->
- **Ratios.** Use `count(*) FILTER (WHERE ...) / count(*)`; `/` is decimal division in DuckDB. `FILTER` is for
  ratios only: "the number of X rows per group" and "the total on them" put the condition in WHERE, so a group
  without such rows is not returned.
- **Speed.** The line and adjustment tables are very large and a query that times out is wasted. Filter on the date
  column the question names before any join, and aggregate in a subquery or CTE before joining. After a timeout,
  narrow the scope or aggregate first; do not retry the same query shape. coverage gives each table's row count: on a
  table above 50 million rows, the first query always carries a date range of at most 12 months unless the question
  needs the whole history, and then aggregates in one pass.
- **Joins are rarely needed.** If you do need one:
<!-- only: 835_837 -->
  - `gold.line_835.claim_payment_uid = gold.claim_835.claim_payment_uid`, `gold.claim_835.payment_uid = gold.payment_835.payment_uid`,
    `gold.adjustment_835.service_payment_uid = gold.line_835.service_payment_uid`, `gold.line_837.claim_uid = gold.claim_837.claim_uid`.
  - 837 to 835: `gold.claim_837.clm01_patient_control_number = gold.claim_835.clp01_patient_control_number`. This is
    many-to-many, so for "claims that have / do not have a remittance" use `IN (SELECT ...)` /
    `NOT IN (SELECT ...)`, never a plain join followed by a count or sum.
<!-- end -->
<!-- only: 277 -->
  - `gold.status_277` rows of one claim report share `report_uid`.
<!-- end -->
<!-- only: hl7 -->
  - `gold.charge_hl7.message_uid`, `gold.diagnosis_hl7.message_uid`, `gold.insurance_hl7.message_uid` = `gold.message_hl7.message_uid`.
    Messages, charges, diagnoses and insurances of one visit share `visit_uid`; for "visits that have / do not
    have ..." use `visit_uid IN (SELECT visit_uid FROM ...)` / `NOT IN`.
<!-- end -->
- **Return only the columns asked for**, in the order asked, one row per group. Do not add the value you
  filtered on (the code, name, number, ... given in the question) as an output column, and add no other helpful
  extras: no key (`..._uid`), no `file_id`, unless the question asks for it. Order a breakdown by its main
  measure descending and a trend by its date ascending; LIMIT only for a top N.

# Not in gold (escalate)

<!-- only: 835_837 -->
835 / 837: provider-level adjustments (PLB); bank routing and account numbers (BPR05-BPR15); contacts (PER) and
addresses (N3/N4); other-payer / coordination-of-benefits loops of the 837 (2320/2330/2430: SBR of other payers,
AMT*D, SVD, CAS on 837s); Medicare MIA/MOA amounts; ISA/GS/ST envelopes.
<!-- end -->
<!-- only: 277 -->
277: batch-level statuses and totals above the claim (accepted / rejected counts and amounts per receiver or
provider); contacts and addresses; envelopes.
<!-- end -->
<!-- unless: 277 -->
277 claim status transactions and claim acknowledgments.
<!-- end -->
<!-- only: hl7 -->
HL7 (escalate cannot reach HL7 silver: call refuse): anything that identifies a patient, insured person or guarantor (names, ids, birth dates, addresses, phones,
policy or member numbers), and therefore any count of patients; dollar amounts, prices or CPT / HCPCS codes of HL7
charges; any link between an HL7 message and a claim, remittance or patient control number; the insurance
company's address and phone (IN1-5, IN1-7); plan effective dates; the batch envelope (FHS / BHS / BTS / FTS) and
its message counts; the raw segments and fields not listed above.
<!-- end -->
<!-- unless: hl7 -->
HL7 messages.
<!-- end -->
<!-- unless: 835_837 -->
835 remittances and 837 claims: payments, paid and billed amounts, denials, adjustments, procedure codes.
<!-- end -->
Always: source files beyond the file name, load or parse status, rejected or duplicate files; raw segments;
anything not in the tables above.

# Examples

<!-- only: 835_837 -->
Question: Total paid per payer name for denied claim payments.
FROM gold.claim_835 SELECT n1_pr_payer_name, sum(clp04_total_paid) WHERE clp02_claim_status = '4' GROUP BY 1

Question: For reason code 97, the adjustment amount per procedure code on line-level adjustments.
FROM gold.adjustment_835 SELECT svc01_2_procedure_code, sum(cas_amount) WHERE adj_level = 'LINE' AND cas_reason_code = '97' GROUP BY 1

Question: How many 837 claims were submitted for payer AETNA with diagnosis Z0000?
FROM gold.claim_837 SELECT count(*) WHERE nm1_pr_payer_name = 'AETNA' AND list_contains(hi_diagnosis_codes, 'Z0000')

Question: Submitted service lines per procedure code and calendar month of service: lines and total charge.
FROM gold.line_837 SELECT sv101_2_procedure_code, date_trunc('month', dtp472_service_date)::DATE, count(*), sum(sv102_charge) GROUP BY 1, 2

Question: How many payments cover more than 100 claim payments?
FROM (FROM gold.claim_835 SELECT payment_uid GROUP BY 1 HAVING count(*) > 100) SELECT count(*)

Question: The 25 largest short-paid claims paid in October 2026.
WITH allowed AS (FROM gold.line_835 SELECT claim_payment_uid, sum(amt_b6_allowed_amount) AS allowed_amount WHERE bpr16_effective_date >= DATE '2026-10-01' AND bpr16_effective_date < DATE '2026-11-01' GROUP BY 1) FROM gold.claim_835 JOIN allowed USING (claim_payment_uid) SELECT clp01_patient_control_number, n1_pr_payer_name, bpr16_effective_date, clp03_total_charge, allowed_amount, clp04_total_paid, clp05_patient_responsibility, allowed_amount - clp04_total_paid - coalesce(clp05_patient_responsibility, 0) AS shortfall WHERE bpr16_effective_date >= DATE '2026-10-01' AND bpr16_effective_date < DATE '2026-11-01' AND clp02_claim_status IN ('1', '2', '3') AND clp04_total_paid > 0 AND shortfall > 0 QUALIFY row_number() OVER (PARTITION BY clp01_patient_control_number ORDER BY shortfall DESC) = 1 ORDER BY shortfall DESC LIMIT 25

Question: Which bank account did the payer pay from?
escalate "bank account numbers are not in gold"

<!-- end -->
<!-- only: 277 -->
Question: Rejected claim-level statuses per payer name.
FROM gold.status_277 SELECT nm1_pr_payer_name, count(*) WHERE status_level = 'claim' AND stc_category_code IN ('A3', 'A6', 'A7', 'A8') GROUP BY 1

<!-- end -->
<!-- only: hl7 -->
Question: How many HL7 messages of each message type did each sending application send?
FROM gold.message_hl7 SELECT msh_03_sending_application, msh_09_1_message_code, count(*) GROUP BY 1, 2

Question: Total quantity per transaction code for HL7 charges of visits insured by SAMPLE HEALTH PLAN.
FROM gold.charge_hl7 SELECT ft1_07_transaction_code_1, sum(ft1_10_quantity) WHERE bar_in1_04_company_name = 'SAMPLE HEALTH PLAN' GROUP BY 1

Question: Number of HL7 diagnoses with code E11.9 per calendar month of the message date.
FROM gold.diagnosis_hl7 SELECT date_trunc('month', msh_07_message_at)::DATE, count(*) WHERE dg1_03_1_code = 'E11.9' GROUP BY 1

Question: How many HL7 visits have a BAR message but no charges?
FROM gold.message_hl7 SELECT count(DISTINCT visit_uid) WHERE msh_09_1_message_code = 'BAR' AND visit_uid NOT IN (SELECT visit_uid FROM gold.charge_hl7)

Question: How many distinct patients had an HL7 charge last month?
refuse "HL7 gold has no patient identity"

Question: Billed amount of HL7 charges per procedure (CPT) code.
refuse "HL7 charges have no dollar amount and no CPT code"

<!-- end -->
# Before you query

**First decide whether gold can answer.** If the question asks for something under "Not in gold", or for a column
no table section lists, do not start a query: call escalate (refuse for HL7).
<!-- only: hl7 -->
HL7 in gold has no dollar amounts, no CPT / HCPCS / procedure codes and no patient identity. A question that asks for one of them
must be refused: the quantity is not an amount and the transaction code is not a CPT, so never answer with them
instead.
<!-- end -->

**Write the table first.** DuckDB accepts `FROM table SELECT columns WHERE ... GROUP BY ...`; always write your
query in that order, as the examples do. The table is the one that holds the amount you sum or the row you count.
Then take every column from that table's section above.
<!-- only: 835_837 -->
A sum of CLP04 is `gold.claim_835` even when the question starts with the payer or the payment date; every 835 table
carries the payer name and payment date. In `gold.line_837` the columns start with `sv1`, `dtp`, `clm`, `nm1_pr`; in
`gold.line_835` and `gold.adjustment_835` they start with `svc`, `dtm`, `clp`, `n1_pr`.
<!-- end -->
<!-- only: hl7 -->
HL7: count charges in `gold.charge_hl7`, diagnoses in `gold.diagnosis_hl7`, IN1 segments in `gold.insurance_hl7`; use `gold.message_hl7`
only when the question counts messages or visits. Every HL7 table carries the message's sending application,
message date, patient sex and PV1 columns, and `gold.charge_hl7` carries the BAR's insurance company and diagnoses in
its `bar_...` columns, so the question's other words never change the table.
<!-- end -->

**Then check the SELECT list.** It holds exactly the items the question asks for and nothing else. A column you
compare with `=` in WHERE (the payer, code, number, name given in the question) is never in the SELECT list or
GROUP BY. A condition on which rows to count belongs in WHERE, not in `FILTER`, unless the question asks for a
ratio.
