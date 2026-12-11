import dataclasses
import json

import duckdb
import pytest
from fastapi.testclient import TestClient

from analyzer.opener import SessionHandle, SnapshotOpener
from api.app import Settings, create_app
from api.backends import AuthContext, AuthError
from api.store import Principal
from api.tests.scripted import claimclarity, scripted_analyzer
from claimclarity_lake.session import open_hardened_connection

LABS = {"Authorization": "Bearer demo:labcorp:analyst@labcorp.example"}
DX = {"Authorization": "Bearer demo:radpartners:analyst@radpartners.example"}


def events(response):
    return [json.loads(line[6:]) for line in response.text.splitlines() if line.startswith("data: ")]


def ask(client, text, headers=LABS, conversation_id=None):
    body = {"messages": [{"id": "u1", "role": "user", "text": text}]}
    if conversation_id:
        body["conversationId"] = conversation_id
    response = client.post("/api/chat", json=body, headers=headers)
    assert response.status_code == 200, response.text
    return response, events(response)


def parts(evs):
    return [e["part"] for e in evs if e["type"] == "part"]


SNAPSHOT_CUSTOMER = "labcorp"
CLAIM_835_ROWS = [(f"cp{number}", "f1", f"PCN{number}", "1", 100.00 + number, 50.00 + number, f"PAYER {number:02d}",
                   "2025-01-15", "2025-01") for number in range(1, 61)]


def write_snapshot(snapshot_dir):
    gold_dir = snapshot_dir / "data" / "gold"
    gold_dir.mkdir(parents=True)
    with duckdb.connect() as con:
        con.execute("CREATE TABLE claim_835 (claim_payment_uid VARCHAR, file_id VARCHAR, "
                    "clp01_patient_control_number VARCHAR, clp02_claim_status VARCHAR, "
                    "clp03_total_charge DECIMAL(18,2), clp04_total_paid DECIMAL(18,2), n1_pr_payer_name VARCHAR, "
                    "bpr16_effective_date DATE, received_month VARCHAR)")
        con.executemany("INSERT INTO claim_835 VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)", CLAIM_835_ROWS)
        con.execute(f"COPY claim_835 TO '{gold_dir / 'gold.claim_835.parquet'}' (FORMAT parquet)")
    (snapshot_dir / "meta.json").write_text(json.dumps(
        {"customer": SNAPSHOT_CUSTOMER, "gold_version": "test", "relations": ["gold.claim_835"]}))
    return snapshot_dir


class LocalSnapshotOpener(SnapshotOpener):
    def open(self, escalate: bool) -> SessionHandle:
        views = dataclasses.replace(self.lake.session_views(escalate), extensions_to_load=())
        return SessionHandle(self.customer, self.user, self.version, open_hardened_connection(views, escalate))


class SnapshotAuth:
    mode = "snapshot"

    def __init__(self, snapshot_dir):
        self.snapshot_dir = snapshot_dir

    def authenticate(self, token: str, request_id: str) -> AuthContext:
        prefix, _, rest = token.partition(":")
        customer, _, user = rest.partition(":")
        if prefix != "demo" or customer != SNAPSHOT_CUSTOMER or not user:
            raise AuthError("unknown token")
        opener = LocalSnapshotOpener(self.snapshot_dir, user)
        return AuthContext(Principal(customer, user), opener, email=user, tenant_context=opener.tenant_context)

    def sign_out(self, token: str) -> None:
        return None


PAID_BY_PAYER_SQL = ("SELECT n1_pr_payer_name AS payer_name, sum(clp04_total_paid) AS paid_amount FROM gold.claim_835 "
                     "GROUP BY 1 ORDER BY 2 DESC")
PAID_BY_PAYER_CHART = json.dumps({"type": "bar", "x": "payer_name", "y": "paid_amount"})


@pytest.fixture
def app(tmp_path):
    return create_app(SnapshotAuth(write_snapshot(tmp_path / "snapshot")), settings=Settings(heartbeat_seconds=5),
                      analyzer=scripted_analyzer(claimclarity("answer", "--sql", PAID_BY_PAYER_SQL, "--chart", PAID_BY_PAYER_CHART),
                                                 claimclarity("say", "PAYER 60 paid the most.")))


@pytest.fixture
def client(app):
    return TestClient(app)
