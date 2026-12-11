from __future__ import annotations

import csv
from pathlib import Path

DATA_DIRECTORY = Path(__file__).resolve().parent / "data"
X12_CARC_LIST = DATA_DIRECTORY / "x12_carc.csv"
X12_RARC_LIST = DATA_DIRECTORY / "x12_rarc.csv"
X12_CLAIM_STATUS_CATEGORY_LIST = DATA_DIRECTORY / "x12_claim_status_category.csv"
X12_CLAIM_STATUS_LIST = DATA_DIRECTORY / "x12_claim_status.csv"
ACKNOWLEDGMENT_OUTCOMES = {
    "A0": "forwarded", "A1": "received", "A2": "accepted", "A3": "rejected",
    "A4": "not_found", "A5": "split", "A6": "rejected", "A7": "rejected", "A8": "rejected",
}
PROCEDURE_CODE_LIST = DATA_DIRECTORY / "procedure_codes.csv"

DENIAL_CARCS = ['4', '11', '15', '16', '18', '22', '24', '27', '29', '50', '55', '96', '97', '109', '119', '151', '167', '183',
 '197', '198', '204', '234', '236', '242', '252', '288', 'B1', 'B7', 'B15']

CATEGORY_OF_CARC = {'97': 'bundling',
 '234': 'bundling',
 '236': 'bundling',
 'B15': 'bundling',
 '96': 'non_covered',
 '204': 'non_covered',
 'B1': 'non_covered',
 '119': 'non_covered',
 '242': 'non_covered',
 '197': 'prior_auth',
 '15': 'prior_auth',
 '198': 'prior_auth',
 '288': 'prior_auth',
 '4': 'modifier',
 '22': 'cob',
 '24': 'cob',
 '55': 'experimental',
 '109': 'wrong_payer',
 '16': 'information',
 '252': 'information',
 '50': 'medical_necessity',
 '11': 'medical_necessity',
 '167': 'medical_necessity',
 '27': 'eligibility',
 '183': 'pecos',
 'B7': 'clia',
 '18': 'duplicate',
 '29': 'timely_filing',
 '151': 'units_mue'}

NEXT_STEP_OF_DENIAL_CATEGORY: dict[str, tuple[str, str]] = {
    "information": ("correct_and_resubmit", "add the missing or invalid claim information and resubmit"),
    "modifier": ("correct_and_resubmit", "correct the missing or invalid modifier and resubmit"),
    "clia": ("correct_and_resubmit", "add the lab's valid CLIA number for the test and resubmit"),
    "pecos": ("correct_and_resubmit", "fix the ordering provider's PECOS enrollment or NPI and resubmit"),
    "units_mue": ("correct_and_resubmit", "correct the units to the MUE limit or split per payer rules and resubmit"),
    "medical_necessity": ("appeal", "appeal with the order, diagnosis codes and medical records supporting necessity"),
    "prior_auth": ("appeal", "appeal with the prior authorization or a retro-authorization request"),
    "bundling": ("appeal", "appeal with modifier support showing the test was separate and distinct"),
    "experimental": ("appeal", "appeal with clinical evidence and coverage policy support for the test"),
    "cob": ("rebill_elsewhere", "bill the primary payer first, then this payer with the primary's remittance"),
    "wrong_payer": ("rebill_elsewhere", "bill the payer responsible for the claim"),
    "eligibility": ("rebill_elsewhere", "verify coverage and bill the patient's active payer or the patient"),
    "duplicate": ("usually_final", "check the original claim was paid; otherwise review only for payer error"),
    "timely_filing": ("usually_final", "appeal only with proof of timely filing; otherwise write off"),
    "non_covered": ("usually_final", "review only for payer error; otherwise bill the patient if an ABN is on file or write off"),
}

PLB_REASON_DESCRIPTIONS = {'WO': 'Overpayment recovery',
 '72': 'Authorized return (refund)',
 'FB': 'Forward balance',
 'L6': 'Interest owed',
 'J1': 'Nonreimbursable',
 'CS': 'Adjustment',
 'IR': 'Internal Revenue Service withholding'}


def _load_procedure_codes() -> dict[str, tuple[str, str]]:
    with open(PROCEDURE_CODE_LIST, encoding="utf-8") as list_file:
        rows = csv.DictReader(line for line in list_file if not line.startswith("#"))
        return {row["code"]: (row["description"], row["category"]) for row in rows}


def _load_x12_code_descriptions(code_list: Path) -> dict[str, str]:
    with open(code_list, encoding="utf-8") as list_file:
        rows = csv.DictReader(line for line in list_file if not line.startswith("#"))
        return {row["code"]: row["description"] for row in rows}


PROCEDURE_CODES = _load_procedure_codes()
CARC_DESCRIPTIONS = _load_x12_code_descriptions(X12_CARC_LIST)
RARC_DESCRIPTIONS = _load_x12_code_descriptions(X12_RARC_LIST)
