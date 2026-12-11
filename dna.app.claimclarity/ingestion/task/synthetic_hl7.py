"""Synthetic HL7 batch files in the shapes of the SONICCPL feed, for tests. Invented values only.

    name, body = batch_file(seed=1, created=datetime(2026, 1, 3, 22, 0), visits=40)

Shapes covered: the FHS / BHS / BTS / FTS envelope with CR LF lines; BAR^P01 (PID PV1 [DG1...] [GT1] IN1 [IN1]),
DFT^P03 (PID PV1 FT1...) and ORM^O01 (PID BLG) messages grouped by visit in file order; REDACTED patient fields;
both DG1 layouts; stub and full IN1 lines of several lengths; GT1 lines of several lengths; FT1-7 and FT1-16
repetitions; U+FFFD in PV1-7; the messy code values of many sending systems. cancel=True gives a CANCEL file: BAR /
DFT / ORM triples from MISYS COMLAB with MSH-6 '4', FT1-6 'C', and every line followed by two blank lines.
"""
from __future__ import annotations

import hashlib
import random
from datetime import datetime, timedelta

R = "REDACTED"
SENDERS = ["ATLAS"] * 12 + ["MISYS COMLAB"] * 6 + ["ECLI"] * 2 + ["ATHENANET", "EPIC", "PracticeFusion", "AdvancedMD"]
LAYOUT_B_SENDERS = {"MISYS COMLAB", "ECLI", "AdvancedMD"}        # DG1 layout by sending system
DOCTORS = [("1234567890", "SMITH", "JANE"), ("1987654321", "JONES", "ALEX"), ("1555000111", "NGUYEN", "KIM"),
           ("1444222333", "GARCIA", "LUIS M"), ("1777888999", "PATEL", "ASHA"), ("1666555444", "BROWN", "CHRIS"),
           ("1222333444", "O'NEIL", "SAM"), ("1333444555", "MULLER", "EVA")]
DIAGNOSES = [("E11.9", "SAMPLE TYPE 2 DIABETES"), ("I10", "SAMPLE HYPERTENSION"), ("Z00.00", "SAMPLE ROUTINE EXAM"),
             ("E78.5", "SAMPLE HYPERLIPIDEMIA"), ("D64.9", "SAMPLE ANEMIA"), ("N39.0", "SAMPLE URINARY INFECTION"),
             ("R53.83", "SAMPLE FATIGUE"), ("E03.9", "SAMPLE HYPOTHYROIDISM"), ("Z79.899", "SAMPLE DRUG THERAPY"),
             ("R73.03", "SAMPLE PREDIABETES"), ("K21.9", "SAMPLE REFLUX"), ("M54.5", "SAMPLE LOW BACK PAIN")]
PAYERS = [("1234", "SAMPLE HEALTH PLAN", "Insurance"), ("", "BCBS", ""), ("88001", "MEDICARE PART B", "Medicare"),
          ("88002", "STATE MEDICAID", "Medicaid"), ("4410^7", "UNITED SAMPLE CARE", "Commercial"),
          ("A77", "SAMPLE CHOICE PPO", "PI"), ("", "CITY EMPLOYEES TRUST", "OTH"), ("5120", "SAMPLE SENIOR ADVANTAGE", "MB")]
TEST_CODES = [("173", "2269"), ("450", "10231"), ("7600", "30010"), ("899", "4420"), ("1201", "55012"),
              ("305", "7781"), ("64", "1190"), ("2210", "60433"), ("918", "2030"), ("77", "9004")]
SITES = ["MAIN~CPLOE"] * 8 + ["MAIN~CPLOIRO"] * 4 + ["MAIN~CPLOIRO2", "MAIN~TXE", "DRL~CPLOE", "SRL~CPLOE"]
RELATIONSHIPS = ["Self"] * 10 + ["1", "1", "Other", "Spouse", "SEL", "99", "Child", "18", "2", "SE"]
GT1_RELATIONSHIPS = ["Self"] * 6 + ["Other", "SLF", "other", "1", "99", "Self^Self", "Mother", "SELF"]
GT1_SEXES = ["F"] * 6 + ["M"] * 3 + ["", "", "U", "f", "Female", "male", "("]
SUBSCRIBERS = ["DOE,JANE", "ROE,RICHARD Q", "SAMPLE,PAT", "Self", "Self"]


def _ts(moment: datetime) -> str:
    return moment.strftime("%Y%m%d%H%M")


def _segment(*fields: str, length: int | None = None) -> str:
    """Fields joined with '|', padded with empty fields to length pieces (the segment id included)."""
    fields = list(fields)
    if length is not None:
        fields += [""] * (length - len(fields))
    return "|".join(fields)


def _pid(rng: random.Random) -> str:
    sex = rng.choices(["F", "M", "U", "O"], [630, 360, 9, 1])[0]
    return _segment("PID", "1", rng.choice([R] * 9 + [""]), R, rng.choice([R, f"{R}~{R}", f"{R}~{R}", ""]),
                    rng.choice([f"{R}^{R}^", f"{R}^{R}^{R}"]), "", R, sex, "", "",
                    rng.choice(["", f"{R}^^{R}^{R}^{R}", f"{R}^{R}^{R}^{R}^{R}^^^^{R}"]), "",
                    rng.choice(["", R, f"{R}^{R}^{R}^"]))


def _doctor(rng: random.Random) -> str:
    kind = rng.random()
    npi, last, first = rng.choice(DOCTORS)
    if kind < 0.25:
        return ""
    if kind < 0.30:
        return f"^DR.^{last}^"
    if kind < 0.33:
        return f"{npi}^{last[:3]}�{last[3:]}^{first}"      # damage from an earlier encoding conversion
    return f"{npi}^{last}^{first}"


def _pv1(rng: random.Random, location: str, doctor: str) -> str:
    referring = doctor if rng.random() < 0.9 else _doctor(rng)
    return _segment("PV1", "1", "L" if rng.random() < 0.999 else "O", location, "", "", "", doctor, referring,
                    length=46)


def _dg1(rng: random.Random, set_id: int, sender: str, diagnosis: tuple[str, str]) -> str:
    code, text = diagnosis
    kind = rng.choices(["F", "W", "Diagnosis To Order", "180;ORD", ""], [80, 10, 2, 1, 7])[0]
    if sender in LAYOUT_B_SENDERS:                              # coding method, code, description
        method = rng.choice(["I10"] * 12 + ["I1", "ICD-10-CM", "10", "ICD10", "ICD", "1"])
        fields = ["DG1", str(set_id), method, code, text]
    else:                                                       # code^description^system, twice
        fields = ["DG1", str(set_id), "", f"{code}^{text}^ICD-10", f"{code}^{text}^ICD-10"]
    shape = rng.random()
    if shape < 0.08:
        fields += [rng.choice(["", "202601031043"]), kind]
    elif shape < 0.10:
        fields += ["", kind] + [""] * 8 + ["1", f"{rng.randrange(10**6)}^SAMPLE^DOC^MD"]
    return "|".join(fields)


def _gt1(rng: random.Random) -> str:
    fields = ["GT1", "1" if rng.random() < 0.98 else "0", rng.choice(["", "", "", "", R]), f"{R}^{R}", "",
              rng.choice([f"{R}^^{R}^{R}^{R}", f"{R}^^{R}^{R}^{R}~{R}^^{R}^{R}^{R}"]), R,
              "" if rng.random() < 0.97 else R, rng.choice([R, R, ""]), rng.choice(GT1_SEXES)]
    length = rng.choice([10, 10, 10, 12, 12, 13, 21, 49, 56])
    if length == 10:
        return "|".join(fields)
    fields += [rng.choice(["", "", "", "P", "P/F", "Default Guarantor", "TP"]), rng.choice(GT1_RELATIONSHIPS)]
    fields += [""] * (length - len(fields))
    if length >= 21:
        fields[20] = rng.choice(["", "Aa", "AA", "9"])
    if length >= 56:                                            # source-system identifiers, not redacted
        fields[41] = "0f8fad5b-d9cb-469f-a165-70867728950e"
        fields[55] = f"{rng.randrange(10**7)}-{rng.randrange(10)}"
    return "|".join(fields)


def _in1(rng: random.Random, set_id: int) -> str:
    if rng.random() < 0.42:                                     # the stub of a non-insurance bill
        return f"IN1|{set_id}|{rng.choices(['C', 'P', 'NS'], [560, 430, 10])[0]}|"
    company_id, name, plan_type = rng.choice(PAYERS)
    length = rng.choices([37, 44, 48, 50, 100, 107], [7, 70, 18, 3, 1, 1])[0]
    fields = [""] * length
    fields[:9] = ["IN1", str(set_id), "I", company_id, name, f"PO BOX {rng.randrange(1000, 9999)}^^SPRINGFIELD^XX^"
                  f"{rng.randrange(10000, 99999)}-1000^USA", "", rng.choice(["", "(800) 555-0100", "(800)555-0199"]),
                  rng.choice(["", f"{rng.randrange(10**8, 10**9)}", "GRP0042", f"{rng.randrange(1000)}"])]
    fields[12] = rng.choice(["", "", "", "20250101"])
    fields[15] = plan_type
    fields[16], fields[17] = f"{R}^{R}^{R}", rng.choice(RELATIONSHIPS)
    fields[18], fields[19] = rng.choice([R, R, R, R, ""]), f"{R}^^{R}^{R}^{R}"
    fields[22] = rng.choice([""] * 8 + ["1", "2*"])
    fields[31], fields[32] = rng.choice([""] * 30 + ["N", "Y"]), rng.choice([""] * 40 + ["I", "INSURANCE"])
    fields[36] = R
    if length > 42:
        fields[42] = rng.choice(SUBSCRIBERS + [""] * 6)         # synthetic names, as IN1-42 holds in the feed
    if length > 43:
        fields[43] = rng.choice([R] * 6 + [""])
    if length > 47:
        fields[47] = rng.choice(["T"] * 15 + ["C", "A", "P", "Insurance"])
    if length > 49:
        fields[49] = rng.choice([R] * 5 + [""])
    if length > 99:
        fields[length - 1] = f"{rng.randrange(10**6)}^ABC^XY^^^123^{rng.randrange(10**4)}"
    return "|".join(fields)


def _ft1(rng: random.Random, set_id: int, moment: datetime, cancel: bool) -> str:
    first, second = rng.choice(TEST_CODES)
    if cancel:                                                  # a shorter segment, one code, the site alone
        return _segment("FT1", str(set_id), "", "", _ts(moment), "", "C", first, "", "", "1", "", "", "", "", "", "MAIN")
    kind = rng.choices(["D", "U", "T"], [520, 472, 8])[0]
    codes = f"{first}~{second}" if rng.random() < 0.7 else first
    quantity = rng.choices(["1", "0", str(rng.randrange(2, 13))], [990, 6, 4])[0]
    description = "SAMPLE IHC STAIN" if rng.random() < 0.002 else ""
    return _segment("FT1", str(set_id), "", "", _ts(moment), "", kind, codes, description, "", quantity, "",
                    "?.??" if rng.random() < 0.002 else "", "", "", "", rng.choice(SITES), "", "", "~", "")


def batch_file(seed: int, created: datetime, visits: int, cancel: bool = False, test: bool = False) -> tuple[str, bytes]:
    """(file name, bytes) of one batch file with about `visits` visits."""
    rng = random.Random(f"{seed}/{created}/{visits}/{cancel}/{test}")
    lines = [f"FHS|^~\\&||||4|{_ts(created)}", f"BHS|^~\\&|||||{_ts(created)}"]
    control_id = 0

    def msh(sender: str, message_type: str) -> str:
        nonlocal control_id
        control_id += 1
        moment = _ts(created + timedelta(minutes=rng.choice([0, 0, 1, 2, 5])))
        if cancel:
            return f"MSH|^~\\&|{sender}|LABV342|FIN|4|{moment}||{message_type}|{control_id}|P|2.3"
        return f"MSH|^~\\&|{sender}|LABV342|FIN||{moment}||{message_type}|{control_id}|P|2.3||"

    for _ in range(visits):
        sender = "MISYS COMLAB" if cancel else rng.choice(SENDERS)
        shape = ["BAR", "DFT", "ORM"] if cancel else rng.choices(
            [["BAR", "DFT"], ["DFT", "ORM"], ["BAR", "DFT", "ORM"], ["DFT"], ["BAR"]], [44, 42, 4, 5, 5])[0]
        location = str(rng.randrange(10**4, 10**5) if rng.random() < 0.61 else rng.randrange(10, 10**7))
        doctor = _doctor(rng)
        service = created - timedelta(days=rng.randrange(0, 30), minutes=rng.randrange(0, 1440))
        for message_code in shape:
            if message_code == "BAR":
                lines += [msh(sender, "BAR^P01"), _pid(rng), _pv1(rng, location, doctor)]
                diagnoses = [] if rng.random() < 0.34 else rng.sample(DIAGNOSES, rng.choice([1, 1, 2, 2, 3, 4, 6]))
                if diagnoses and rng.random() < 0.1:
                    diagnoses.append(diagnoses[0])              # the same code twice, with another set id
                lines += [_dg1(rng, number, sender, diagnosis) for number, diagnosis in enumerate(diagnoses, 1)]
                if diagnoses and rng.random() < 0.5:
                    lines.append(_gt1(rng))
                lines += [_in1(rng, number) for number in range(1, rng.choices([2, 3], [9, 1])[0])]
            elif message_code == "DFT":
                # A DFT is not always its BAR's: now and then another visit's charges follow a BAR.
                own_location = location if rng.random() < 0.97 else str(rng.randrange(10**5, 10**6))
                charges = rng.choices([1, 2, 3, 4, 6, 12, 55], [46, 24, 21, 15, 8, 3, 1])[0]
                lines += [msh(sender, "DFT^P03"), _pid(rng), _pv1(rng, own_location, doctor)]
                lines += [_ft1(rng, number, service, cancel) for number in range(1, charges + 1)]
            else:
                lines += [msh(sender, "ORM^O01"), _pid(rng), f"BLG|T^{_ts(service - timedelta(hours=rng.randrange(1, 72)))}|"]
    lines += [f"BTS|{control_id}", "FTS|1"]
    terminator = "\r\n\r\n\r\n" if cancel else "\r\n"
    kind = ("TEST" if test else "PROD") + ("_CANCEL" if cancel else "")
    name = f"XIFIN_HL7_CPL_{kind}_{_ts(created + timedelta(minutes=rng.choice([0, 2, 2, 3])))}_redacted.DAT"
    return name, (terminator.join(lines) + terminator).encode("utf-8")


def metadata(file_id: str, body: bytes) -> dict:
    """The provenance a downloader hands the parser."""
    return dict(s3_uri=f"s3://synthetic/hl7/{file_id}", s3_bucket="synthetic", s3_key=f"hl7/{file_id}",
                s3_version_id=None, s3_etag=hashlib.md5(body).hexdigest(), s3_last_modified=datetime(2026, 10, 1),
                s3_storage_class="STANDARD", s3_region="us-west-2", kms_key_arn=None, original_filename=file_id,
                source_system="s3:synthetic", size_bytes=len(body), sha256=hashlib.sha256(body).hexdigest(),
                compression="none", character_encoding="ascii" if body.isascii() else "latin-1",
                received_at=datetime(2026, 10, 1))
