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
