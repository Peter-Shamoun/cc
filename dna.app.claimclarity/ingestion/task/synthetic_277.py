"""Hand-written synthetic 277 X212/X214 files for the parser tests and jobs/test_load_silver.py."""
from datetime import datetime


def envelope(transactions, implementation="005010X214", component=":", functional_id="HN"):
    repetition = "{" if component == "^" else "^"
    isa = f"ISA*00*          *00*          *ZZ*SYNTHSENDER    *ZZ*SYNTHRECEIVER  *261001*1200*{repetition}*00501*000000001*0*T*{component}"
    assert len(isa) == 105
    segments = [isa, f"GS*{functional_id}*SYNTHSENDER*SYNTHRECEIVER*20261001*1200*1*X*{implementation}"]
    for number, body in enumerate(transactions, 1):
        segments += [f"ST*{'837' if functional_id == 'HC' else '277'}*{number:04d}*{implementation}",
                     *body, f"SE*{len(body)+2}*{number:04d}"]
    segments += [f"GE*{len(transactions)}*1", "IEA*1*000000001"]
    return ("~".join(segments) + "~").encode("latin-1")


def report_277(*, implementation="005010X214", component=":", category="A2", claim="SYN-001",
               batch="SYN-BATCH", report_date="20261002", party="PR", line=False, extra=False,
               missing_parent=False):
    ack = implementation.endswith("X214")
    body = [f"BHT*{'0085' if ack else '0010'}*08*SYN-REPORT*{report_date}*1200*{'TH' if ack else 'DG'}",
            "HL*1**20*1", f"NM1*{party}*2*Synthetic Payer*****PI*SYN-PAYER",
            "TRN*1*SYN-SOURCE", "HL*2*1*21*1", "NM1*41*2*Synthetic Lab*****46*SYN-LAB",
            f"TRN*2*{batch}", f"HL*3*{'99' if missing_parent else '2'}*19*1",
            "NM1*85*2*Synthetic Lab*****XX*1111111111",
            f"HL*4*3*{'PT' if ack else '22'}*0", f"NM1*{'QC' if ack else 'IL'}*1*Synthetic*Patient",
            f"TRN*2*{claim if ack else 'SYN-INQUIRY'}",
            f"STC*{category}{component}20*{report_date}*WQ*100"]
    if not ack:
        body += [f"REF*EJ*{claim}"]
    body += ["REF*D9*SYN-TRACE", "DTP*472*RD8*20260901-20260902"]
    if extra:
        body += [f"STC*A7{component}21{component}85*{report_date}*U*100******A7{component}23*A7{component}24"]
    if line:
        body += [f"SVC*HC{component}85025{component}25*100*0**1",
                 f"STC*A7{component}21*{report_date}*U*100", "REF*6R*SYN-LINE"]
    return envelope([body], implementation, component)


def metadata(key, body):
    return dict(s3_uri=f"s3://synthetic/{key}", s3_bucket="synthetic", s3_key=key,
                size_bytes=len(body), sha256=key, received_at=datetime(2026, 10, 1))
