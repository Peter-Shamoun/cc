"""Synthetic payer organizations and their many spellings (dimension data for make_lake.py).

Everything here is deterministic: ids come from sha256 of fixed strings, never from Python's random module.
Big organizations get a dominant upper-case spelling plus many variants (case, suffixes, abbreviations);
a long tail of small plans / TPAs is built from place x kind word lists.
"""
from __future__ import annotations

import hashlib
from dataclasses import dataclass, field

LONG_TAIL_ORGANIZATION_ID_START = 1000


def stable_digits(text: str, digit_count: int) -> str:
    return str(int(hashlib.sha256(text.encode()).hexdigest(), 16))[:digit_count].rjust(digit_count, "0")


@dataclass
class PayerOrganization:
    key: str
    volume_weight: float
    denial_rate: float
    allowed_ratio: float
    filing_indicator: str
    spellings_835_base_forms: list[str]
    spellings_837: list[str]
    dominant_spelling_share: float = 0.65
    excluded_spellings: tuple[str, ...] = ()
    extra_spellings: tuple[str, ...] = ()
    shares_payer_id_with: str | None = None
    sends_allowed_amount: bool = True
    denial_profile: int = 0          # 0 general CARC mix, 1 lab-benefit-manager mix (PI/OA heavy)
    prefers_high_cost_codes: bool = False
    is_unitedhealthcare: bool = False
    is_secondary_payer: bool = False
    organization_id: int = 0
    trn03_payer_ids: list[str] = field(default_factory=list)
    ref_2u_payer_ids: list[str] = field(default_factory=list)
    payer_id_837: str = ""


def P(key, weight, denial, allowed, filing, forms, forms_837, **extra) -> PayerOrganization:
    return PayerOrganization(key, weight, denial, allowed, filing, list(forms), list(forms_837), **extra)


MAJOR_ORGANIZATIONS = [
    P("uhc", 14, 0.105, 0.42, "CI",
      ["UNITEDHEALTHCARE", "UHC", "UNITED HEALTHCARE", "UNITED HEALTHCARE INSURANCE COMPANY",
       "UNITEDHEALTHCARE COMMUNITY PLAN", "UNITED HEALTHCARE SERVICES INC", "UNITEDHEALTHCARE OF THE MIDWEST",
       "UHC COMMUNITY PLAN", "UNITEDHEALTHCARE MEDICARE SOLUTIONS", "UNITED HEALTHCARE OF NEW YORK",
       "UNITEDHEALTHCARE BENEFITS OF TEXAS", "UHC STUDENT RESOURCES"],
      ["UNITED HEALTHCARE", "UHC", "UnitedHealthcare", "UNITED HEALTHCARE COMMUNITY PLAN"],
      dominant_spelling_share=0.60, is_unitedhealthcare=True,
      extra_spellings=("United Healthcare", "UnitedHealthcare", "UNITED HEALTH CARE", "United HealthCare Insurance Co")),
    P("aetna", 8, 0.12, 0.45, "CI",
      ["AETNA", "AETNA LIFE INSURANCE CO", "AETNA LIFE INSURANCE COMPANY", "AETNA HEALTH INC", "AETNA BETTER HEALTH",
       "AETNA MEDICARE", "AETNA HEALTH OF CALIFORNIA", "AETNA OPEN ACCESS", "AETNA CHOICE POS II", "AETNA HMO"],
      ["AETNA", "AETNA HMO", "Aetna Medicare"],
      extra_spellings=("Aetna", "AETNA INC.", "Aetna Life Insurance Co.")),
    P("cigna", 6, 0.13, 0.44, "CI",
      ["CIGNA", "CIGNA HEALTHCARE", "CIGNA HEALTH AND LIFE INSURANCE COMPANY", "CIGNA HEALTH AND LIFE INS CO",
       "CONNECTICUT GENERAL LIFE INSURANCE CO", "CIGNA HEALTHSPRING", "CIGNA HEALTHCARE OF TEXAS"],
      ["CIGNA", "CIGNA HEALTHSPRING", "Cigna Healthcare"],
      excluded_spellings=("Cigna",)),
    P("humana", 5, 0.11, 0.40, "HM",
      ["HUMANA", "HUMANA INC", "HUMANA INSURANCE COMPANY", "HUMANA HEALTH PLAN INC", "HUMANA MEDICARE ADVANTAGE",
       "HUMANA GOLD PLUS", "HUMANA CLAIMS OFFICE"],
      ["HUMANA", "HUMANA MEDICARE", "HUMANA GOLD PLUS"],
      excluded_spellings=("Humana",)),
    P("anthem", 6, 0.11, 0.43, "BL",
      ["ANTHEM BLUE CROSS", "ANTHEM BLUE CROSS AND BLUE SHIELD", "ANTHEM BCBS", "ANTHEM INSURANCE COMPANIES INC",
       "ANTHEM BLUE CROSS LIFE AND HEALTH", "ELEVANCE HEALTH", "ANTHEM HEALTHKEEPERS"],
      ["ANTHEM BLUE CROSS", "ANTHEM BCBS"]),
    P("ibc", 5, 0.30, 0.42, "BL",
      ["INDEPENDENCE BLUE CROSS", "IBC", "INDEPENDENCE BLUE CROSS LLC", "KEYSTONE HEALTH PLAN EAST", "QCC INSURANCE CO"],
      ["INDEPENDENCE BLUE CROSS", "IBC"], dominant_spelling_share=0.80),
    P("avalon", 2.5, 0.45, 0.25, "CI",
      ["AVALON HEALTH SOLUTIONS", "AVALON HEALTHCARE SOLUTIONS", "AVALON HEALTH SOLUTIONS INC"],
      ["AVALON HEALTHCARE SOLUTIONS", "AVALON"], dominant_spelling_share=0.80, denial_profile=1,
      prefers_high_cost_codes=True),
    P("bcbstx", 3, 0.10, 0.44, "BL", ["BLUE CROSS BLUE SHIELD OF TEXAS", "BCBS OF TEXAS", "BCBSTX", "HEALTH CARE SERVICE CORPORATION"], ["BCBS TEXAS"], shares_payer_id_with="bcbsil"),
    P("bcbsil", 2.5, 0.10, 0.44, "BL", ["BLUE CROSS BLUE SHIELD OF ILLINOIS", "BCBS OF ILLINOIS", "BCBSIL"], ["BCBS ILLINOIS"]),
    P("bcbsmi", 2, 0.09, 0.45, "BL", ["BLUE CROSS BLUE SHIELD OF MICHIGAN", "BCBS OF MICHIGAN", "BCBSM", "BLUE CARE NETWORK OF MICHIGAN"], ["BCBS MICHIGAN"]),
    P("bcbsnc", 1.5, 0.09, 0.45, "BL", ["BLUE CROSS AND BLUE SHIELD OF NORTH CAROLINA", "BCBS OF NORTH CAROLINA", "BLUE CROSS NC"], ["BCBS NC"]),
    P("floridablue", 2, 0.10, 0.44, "BL", ["FLORIDA BLUE", "BLUE CROSS BLUE SHIELD OF FLORIDA", "BCBS OF FLORIDA"], ["FLORIDA BLUE"]),
    P("bcbsma", 1.2, 0.08, 0.46, "BL", ["BLUE CROSS BLUE SHIELD OF MASSACHUSETTS", "BCBS OF MASSACHUSETTS", "BCBSMA"], ["BCBS MASS"]),
    P("blueshieldca", 1.5, 0.10, 0.43, "BL", ["BLUE SHIELD OF CALIFORNIA", "BLUE SHIELD CA", "CALIFORNIA PHYSICIANS SERVICE"], ["BLUE SHIELD OF CA"]),
    P("highmark", 1.5, 0.10, 0.44, "BL", ["HIGHMARK BLUE CROSS BLUE SHIELD", "HIGHMARK INC", "HIGHMARK BCBS", "HIGHMARK BLUE SHIELD"], ["HIGHMARK"]),
    P("regence", 0.8, 0.09, 0.45, "BL", ["REGENCE BLUESHIELD", "REGENCE BLUE CROSS BLUE SHIELD OF OREGON", "REGENCE BCBS OF UTAH"], ["REGENCE"]),
    P("premera", 0.6, 0.09, 0.45, "BL", ["PREMERA BLUE CROSS", "PREMERA BLUE CROSS BLUE SHIELD OF ALASKA"], ["PREMERA"]),
    P("excellus", 0.6, 0.09, 0.45, "BL", ["EXCELLUS BCBS", "EXCELLUS BLUE CROSS BLUE SHIELD"], ["EXCELLUS"]),
    P("carefirst", 1, 0.10, 0.44, "BL", ["CAREFIRST BLUE CROSS BLUE SHIELD", "CAREFIRST BCBS", "CAREFIRST OF MARYLAND INC"], ["CAREFIRST"]),
    P("horizon", 1.5, 0.11, 0.43, "BL", ["HORIZON BLUE CROSS BLUE SHIELD OF NEW JERSEY", "HORIZON BCBSNJ", "HORIZON NJ HEALTH"], ["HORIZON BCBS NJ"]),
    P("empire", 1.2, 0.11, 0.43, "BL", ["EMPIRE BLUE CROSS BLUE SHIELD", "EMPIRE BCBS", "EMPIRE HEALTHCHOICE ASSURANCE"], ["EMPIRE BCBS"], shares_payer_id_with="anthem"),
    P("wellmark", 0.5, 0.08, 0.46, "BL", ["WELLMARK BLUE CROSS BLUE SHIELD", "WELLMARK BCBS OF IOWA"], ["WELLMARK"]),
    P("bcbsaz", 0.6, 0.09, 0.45, "BL", ["BLUE CROSS BLUE SHIELD OF ARIZONA", "BCBS OF ARIZONA", "BCBSAZ"], ["BCBS ARIZONA"]),
    P("bcbstn", 0.7, 0.09, 0.45, "BL", ["BLUECROSS BLUESHIELD OF TENNESSEE", "BCBS OF TENNESSEE", "BCBST"], ["BCBS TENNESSEE"]),
    P("bcbsal", 0.6, 0.09, 0.45, "BL", ["BLUE CROSS AND BLUE SHIELD OF ALABAMA", "BCBS OF ALABAMA"], ["BCBS ALABAMA"]),
    P("bcbskc", 0.4, 0.09, 0.45, "BL", ["BLUE CROSS AND BLUE SHIELD OF KANSAS CITY", "BLUE KC"], ["BLUE KC"]),
    P("novitas", 4, 0.07, 0.38, "MB", ["NOVITAS SOLUTIONS", "NOVITAS SOLUTIONS INC", "MEDICARE PART B NOVITAS", "NOVITAS JL"], ["MEDICARE NOVITAS", "MEDICARE"], sends_allowed_amount=True),
    P("noridian", 3, 0.07, 0.38, "MB", ["NORIDIAN HEALTHCARE SOLUTIONS", "NORIDIAN JF", "NORIDIAN JE PART B", "MEDICARE NORIDIAN"], ["MEDICARE NORIDIAN", "MEDICARE"]),
    P("palmetto", 2, 0.07, 0.38, "MB", ["PALMETTO GBA", "PALMETTO GBA JJ PART B", "PALMETTO GOVERNMENT BENEFITS ADMINISTRATORS"], ["MEDICARE PALMETTO", "MEDICARE"]),
    P("ngs", 2, 0.07, 0.38, "MB", ["NATIONAL GOVERNMENT SERVICES", "NGS MEDICARE", "NATIONAL GOVERNMENT SERVICES INC"], ["MEDICARE NGS", "MEDICARE"]),
    P("wps", 1.2, 0.07, 0.38, "MB", ["WPS GOVERNMENT HEALTH ADMINISTRATORS", "WPS GHA", "WISCONSIN PHYSICIANS SERVICE"], ["MEDICARE WPS", "MEDICARE"]),
    P("cgs", 1, 0.07, 0.38, "MB", ["CGS ADMINISTRATORS", "CGS ADMINISTRATORS LLC", "CGS MEDICARE"], ["MEDICARE CGS", "MEDICARE"]),
    P("firstcoast", 1.2, 0.07, 0.38, "MB", ["FIRST COAST SERVICE OPTIONS", "FIRST COAST SERVICE OPTIONS INC", "FCSO"], ["MEDICARE FCSO", "MEDICARE"]),
    P("molina", 2, 0.14, 0.33, "MC", ["MOLINA HEALTHCARE", "MOLINA HEALTHCARE OF CALIFORNIA", "MOLINA HEALTHCARE OF TEXAS", "MOLINA MEDICAID SOLUTIONS"], ["MOLINA", "MOLINA HEALTHCARE"], is_secondary_payer=True),
    P("centene", 1.5, 0.15, 0.33, "MC", ["AMBETTER", "CENTENE CORPORATION", "AMBETTER FROM SUNSHINE HEALTH", "SUNSHINE HEALTH", "SUPERIOR HEALTHPLAN"], ["AMBETTER", "CENTENE"]),
    P("wellcare", 1.2, 0.14, 0.34, "MC", ["WELLCARE HEALTH PLANS", "WELLCARE", "WELLCARE OF GEORGIA"], ["WELLCARE"], shares_payer_id_with="centene"),
    P("amerigroup", 1, 0.14, 0.33, "MC", ["AMERIGROUP", "AMERIGROUP CORPORATION", "AMERIGROUP COMMUNITY CARE"], ["AMERIGROUP"], shares_payer_id_with="anthem"),
    P("caresource", 0.8, 0.14, 0.33, "MC", ["CARESOURCE", "CARESOURCE OHIO", "CARESOURCE INDIANA"], ["CARESOURCE"], is_secondary_payer=True),
    P("medical", 1.5, 0.15, 0.30, "MC", ["MEDI-CAL", "CALIFORNIA MEDI-CAL", "MEDI CAL FFS"], ["MEDI-CAL"], is_secondary_payer=True, sends_allowed_amount=False),
    P("nymedicaid", 1.2, 0.15, 0.30, "MC", ["NEW YORK STATE MEDICAID", "NYS MEDICAID", "EMEDNY"], ["NY MEDICAID"], is_secondary_payer=True),
    P("txmedicaid", 1, 0.15, 0.30, "MC", ["TEXAS MEDICAID", "TMHP", "TEXAS MEDICAID AND HEALTHCARE PARTNERSHIP"], ["TX MEDICAID"], is_secondary_payer=True),
    P("kaiser", 1, 0.08, 0.45, "HM", ["KAISER PERMANENTE", "KAISER FOUNDATION HEALTH PLAN", "KAISER PERMANENTE NCAL"], ["KAISER"]),
    P("tricareeast", 0.6, 0.08, 0.40, "CH", ["HUMANA MILITARY", "TRICARE EAST", "HUMANA MILITARY HEALTHCARE SERVICES"], ["TRICARE EAST"]),
    P("triwest", 0.5, 0.08, 0.40, "CH", ["TRIWEST HEALTHCARE ALLIANCE", "TRIWEST", "TRICARE WEST"], ["TRIWEST"]),
    P("oscar", 0.5, 0.13, 0.42, "CI", ["OSCAR HEALTH", "OSCAR INSURANCE CORPORATION"], ["OSCAR"]),
    P("healthnet", 0.7, 0.12, 0.42, "CI", ["HEALTH NET", "HEALTH NET OF CALIFORNIA", "HEALTH NET LIFE INSURANCE CO"], ["HEALTH NET"], shares_payer_id_with="centene"),
    P("emblem", 0.7, 0.13, 0.42, "CI", ["EMBLEMHEALTH", "GHI EMBLEMHEALTH", "HIP HEALTH PLAN OF NEW YORK"], ["EMBLEMHEALTH"]),
    P("oxford", 0.8, 0.11, 0.43, "CI", ["OXFORD HEALTH PLANS", "OXFORD HEALTH INSURANCE INC", "OXFORD"], ["OXFORD"], shares_payer_id_with="uhc"),
    P("geha", 0.5, 0.08, 0.45, "CI", ["GEHA", "GOVERNMENT EMPLOYEES HEALTH ASSOCIATION"], ["GEHA"]),
    P("multiplan", 0.4, 0.12, 0.40, "CI", ["MULTIPLAN", "MULTIPLAN INC"], ["MULTIPLAN"], sends_allowed_amount=False),
    P("meritain", 0.4, 0.12, 0.42, "CI", ["MERITAIN HEALTH", "MERITAIN HEALTH INC"], ["MERITAIN"], shares_payer_id_with="aetna"),
    P("umr", 1, 0.12, 0.42, "CI", ["UMR", "UMR WAUSAU", "UMR INC"], ["UMR"], shares_payer_id_with="uhc"),
    P("healthpartners", 0.5, 0.09, 0.45, "CI", ["HEALTHPARTNERS", "HEALTHPARTNERS INC"], ["HEALTHPARTNERS"]),
    P("priority", 0.4, 0.09, 0.45, "CI", ["PRIORITY HEALTH", "PRIORITY HEALTH MEDICARE"], ["PRIORITY HEALTH"]),
    P("harvardpilgrim", 0.5, 0.09, 0.45, "CI", ["HARVARD PILGRIM HEALTH CARE", "HARVARD PILGRIM"], ["HARVARD PILGRIM"]),
    P("tufts", 0.4, 0.09, 0.45, "CI", ["TUFTS HEALTH PLAN", "TUFTS HEALTH PUBLIC PLANS"], ["TUFTS"]),
    P("geisinger", 0.3, 0.09, 0.45, "CI", ["GEISINGER HEALTH PLAN", "GEISINGER"], ["GEISINGER"]),
    P("upmc", 0.6, 0.10, 0.44, "CI", ["UPMC HEALTH PLAN", "UPMC FOR YOU"], ["UPMC"]),
    P("medicalmutual", 0.4, 0.09, 0.45, "CI", ["MEDICAL MUTUAL OF OHIO", "MEDICAL MUTUAL"], ["MEDICAL MUTUAL"]),
    P("avmed", 0.3, 0.10, 0.44, "CI", ["AVMED", "AVMED HEALTH PLANS"], ["AVMED"]),
    P("optum", 0.6, 0.12, 0.42, "CI", ["OPTUM", "OPTUMHEALTH", "OPTUM BEHAVIORAL HEALTH"], ["OPTUM"], shares_payer_id_with="uhc"),
    P("magellan", 0.2, 0.12, 0.42, "CI", ["MAGELLAN HEALTHCARE", "MAGELLAN HEALTH"], ["MAGELLAN"]),
    P("alliedbenefit", 0.2, 0.13, 0.40, "CI", ["ALLIED BENEFIT SYSTEMS", "ALLIED BENEFIT SYSTEMS LLC"], ["ALLIED BENEFIT"]),
    P("bright", 0.2, 0.14, 0.40, "CI", ["BRIGHT HEALTH", "BRIGHT HEALTH INSURANCE CO"], ["BRIGHT HEALTH"]),
    P("devoted", 0.2, 0.09, 0.40, "HM", ["DEVOTED HEALTH", "DEVOTED HEALTH PLAN"], ["DEVOTED"]),
    P("clover", 0.2, 0.09, 0.40, "HM", ["CLOVER HEALTH", "CLOVER INSURANCE COMPANY"], ["CLOVER"]),
    P("alignment", 0.2, 0.09, 0.40, "HM", ["ALIGNMENT HEALTH PLAN", "ALIGNMENT HEALTHCARE"], ["ALIGNMENT"]),
    P("scan", 0.2, 0.09, 0.40, "HM", ["SCAN HEALTH PLAN", "SCAN"], ["SCAN"]),
    P("fidelis", 0.5, 0.14, 0.33, "MC", ["FIDELIS CARE", "FIDELIS CARE NEW YORK"], ["FIDELIS"], shares_payer_id_with="centene"),
    P("healthfirst", 0.5, 0.14, 0.33, "MC", ["HEALTHFIRST", "HEALTHFIRST PHSP INC"], ["HEALTHFIRST"]),
    P("medica", 0.4, 0.09, 0.45, "CI", ["MEDICA", "MEDICA HEALTH PLANS"], ["MEDICA"]),
    P("quartz", 0.2, 0.09, 0.45, "CI", ["QUARTZ HEALTH SOLUTIONS", "QUARTZ"], ["QUARTZ"]),
    P("sentara", 0.3, 0.10, 0.44, "CI", ["SENTARA HEALTH PLANS", "OPTIMA HEALTH"], ["SENTARA"]),
    P("aarpsupp", 0.1, 0.05, 0.50, "MB", ["AARP MEDICARE SUPPLEMENT", "AARP SUPPLEMENTAL HEALTH INSURANCE"], ["AARP MEDICARE SUPPLEMENT"], is_secondary_payer=True),
]

SUFFIXES = (" INC", ", INC.", " CO", " LLC", " PLAN", " ", ".", " - PPO", " - HMO", " CLAIMS")
ABBREVIATIONS = ((" INSURANCE ", " INS "), (" COMPANY", " CO"), ("BLUE CROSS BLUE SHIELD", "BCBS"),
                 ("HEALTHCARE", "HEALTH CARE"), (" AND ", " & "), (" OF ", " "))


def spellings_of(organization: PayerOrganization) -> list[str]:
    forms = organization.spellings_835_base_forms
    candidates = [forms[0].upper()]
    candidates += [form.upper() for form in forms[1:]]
    candidates += list(organization.extra_spellings)
    candidates += [form.title() for form in forms]
    suffix_count = min(len(SUFFIXES), int(organization.volume_weight * 1.5) + 2)
    candidates += [forms[0].upper() + suffix for suffix in SUFFIXES[:suffix_count]]
    for old, new in ABBREVIATIONS:
        candidates += [form.upper().replace(old, new) for form in forms if old in form.upper()]
    if organization.volume_weight >= 3:
        candidates += [form.upper() + " " for form in forms[1:]]
        candidates += [form.title() + " Inc" for form in forms[:3]]
    unique = []
    for spelling in candidates:
        if spelling not in unique and spelling not in organization.excluded_spellings:
            unique.append(spelling)
    return unique


def spelling_weights(organization: PayerOrganization, spelling_count: int) -> list[float]:
    dominant = organization.dominant_spelling_share
    tail = [1.0 / (rank + 1) for rank in range(1, spelling_count)]
    tail_total = sum(tail) or 1.0
    return [dominant] + [(1 - dominant) * weight / tail_total for weight in tail]


LONG_TAIL_PLACES = (
    "ACME", "ALLEGHENY", "APPALACHIAN", "ARROWHEAD", "ATLANTIC", "BAYOU", "BLUEGRASS", "BRAZOS", "CAPITAL", "CASCADE",
    "CENTRAL STATES", "CHESAPEAKE", "COASTAL", "COLUMBIA", "CUMBERLAND", "DELTA", "DESERT", "EMPIRE STATE", "FIRST STATE",
    "FRONTIER", "GARDEN STATE", "GOLDEN STATE", "GRANITE", "GREAT LAKES", "GREAT PLAINS", "GULF COAST", "HEARTLAND",
    "HUDSON VALLEY", "KEYSTONE", "LAKESHORE", "LONE STAR", "MAGNOLIA", "MERIDIAN", "MIDAMERICA", "MIDSOUTH", "MOHAWK",
    "MOUNTAIN STATES", "NORTHERN", "NORTHWEST", "OZARK", "PACIFIC", "PALMETTO STATE", "PIEDMONT", "PINNACLE",
    "PRAIRIE", "RED RIVER", "RIO GRANDE", "ROCKY MOUNTAIN", "SANTA FE", "SAVANNAH", "SIERRA", "SOUTHERN", "SUMMIT",
    "SUNBELT", "TIDEWATER", "TRI-COUNTY", "TRI-STATE", "VALLEY", "WABASH", "WESTERN RESERVE", "WILLAMETTE",
)
LONG_TAIL_KINDS = (
    "HEALTH PLAN", "BENEFIT ADMINISTRATORS", "EMPLOYEE BENEFIT TRUST", "TPA", "MEDICAL PLAN", "TEACHERS HEALTH TRUST",
    "CARPENTERS HEALTH FUND", "LABORERS WELFARE FUND", "PLUMBERS LOCAL HEALTH FUND", "TEAMSTERS HEALTH AND WELFARE",
    "COUNTY EMPLOYEE PLAN", "MUNICIPAL HEALTH BENEFITS", "SCHOOL DISTRICT BENEFITS", "BENEFIT SERVICES", "HEALTH ALLIANCE",
    "CARE NETWORK", "HEALTH COOPERATIVE", "MUTUAL INSURANCE", "LIFE AND HEALTH", "SELF FUNDED PLAN",
    "ELECTRICAL WORKERS FUND", "RETIREE HEALTH PLAN", "STUDENT HEALTH PLAN", "FARM BUREAU HEALTH", "IPA",
    "PHYSICIANS HEALTH PLAN", "COMMUNITY HEALTH CHOICE", "BENEFIT PLAN ADMINISTRATORS", "CLAIMS ADMINISTRATION",
    "HEALTH SERVICES", "MEDICAID PLAN", "SENIOR CARE PLAN", "WORKERS COMP", "AUTO MEDICAL", "PPO NETWORK",
    "HEALTH TRUST", "EMPLOYERS HEALTH", "UNION HEALTH CENTER", "BENEFIT FUND", "HEALTH SOLUTIONS",
)
LONG_TAIL_TRN03_POOL_SIZE = 450
LONG_TAIL_REF_2U_POOL_SIZE = 120
LONG_TAIL_837_PAYER_ID_POOL_SIZE = 300


def long_tail_organizations() -> list[dict]:
    organizations = []
    for place_index, place in enumerate(LONG_TAIL_PLACES):
        for kind_index, kind in enumerate(LONG_TAIL_KINDS):
            index = place_index * len(LONG_TAIL_KINDS) + kind_index
            canonical = f"{place} {kind}"
            spellings = [canonical]
            if index % 2 == 0:
                spellings.append(canonical.title())
            if index % 3 == 0:
                spellings.append(canonical.replace("BENEFIT", "BEN").replace("ADMINISTRATORS", "ADMIN")
                                 .replace("HEALTH", "HLTH") + " ")
            organizations.append({
                "organization_id": LONG_TAIL_ORGANIZATION_ID_START + index, "canonical": canonical,
                "spellings": list(dict.fromkeys(spellings)),
                "trn03": "1" + stable_digits(f"tail-trn03-{(index * 7) % LONG_TAIL_TRN03_POOL_SIZE}", 9),
                "ref_2u": ("TP" + stable_digits(f"tail-2u-{index % LONG_TAIL_REF_2U_POOL_SIZE}", 5)
                           if index % 3 == 0 else None),
                "payer_id_837": stable_digits(f"tail-837-{index % LONG_TAIL_837_PAYER_ID_POOL_SIZE}", 5),
            })
    return organizations


def major_organizations() -> list[PayerOrganization]:
    by_key = {}
    for position, organization in enumerate(MAJOR_ORGANIZATIONS):
        organization.organization_id = position + 1
        id_count = 1 + (organization.volume_weight > 2) + (organization.volume_weight > 5) + (organization.volume_weight > 10)
        organization.trn03_payer_ids = ["1" + stable_digits(f"{organization.key}-trn03-{k}", 9) for k in range(id_count)]
        organization.ref_2u_payer_ids = ([] if organization.filing_indicator == "MB" else
                                         [stable_digits(f"{organization.key}-2u-{k}", 5)
                                          for k in range(1 + (organization.volume_weight > 5))])
        organization.payer_id_837 = stable_digits(f"{organization.key}-837", 5)
        by_key[organization.key] = organization
    for organization in MAJOR_ORGANIZATIONS:
        if organization.shares_payer_id_with:
            organization.trn03_payer_ids.append(by_key[organization.shares_payer_id_with].trn03_payer_ids[0])
    return MAJOR_ORGANIZATIONS
