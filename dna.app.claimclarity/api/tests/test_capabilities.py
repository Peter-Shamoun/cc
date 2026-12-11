import json

import pytest
from fastapi.testclient import TestClient

pytest.importorskip("demo")

from demo.api.app import DemoSettings, create_demo_app
from api.contract import CONTRACT_VERSION, schema
from demo.api import gen_contract_examples as gen_examples
from api.tests.conftest import DX, LABS, events
from api.tests.test_titles import _validator

REMOVED_CAPABILITY_KEYS = {"defaults", "strategies", "models", "scope"}


def test_capabilities_shape_and_example(client):
    r = client.get("/api/capabilities")
    assert r.status_code == 200 and r.headers["cache-control"] == "no-store"
    body = r.json()
    _validator("Capabilities").validate(body)
    assert body["contractVersion"] == CONTRACT_VERSION and body["demo"] is True
    assert not REMOVED_CAPABILITY_KEYS & set(body)
    assert json.loads((gen_examples.EXAMPLES / "capabilities.json").read_text()) == body, \
        "examples/capabilities.json drifted: python -m demo.api.gen_contract_examples"


def test_capabilities_do_not_depend_on_the_sign_in(client):
    public = client.get("/api/capabilities").json()
    assert client.get("/api/capabilities", headers=LABS).json() == public
    assert client.get("/api/capabilities", headers=DX).json() == public


def test_schema_has_no_strategy_or_model_choice():
    defs = schema()["$defs"]
    assert not {"StrategyOption", "ModelOption", "CostTier"} & set(defs)
    assert not REMOVED_CAPABILITY_KEYS & set(defs["Capabilities"]["properties"])
    assert "properties" not in defs["ChatRequest"]["properties"]["options"]
    assert "strategy" not in defs["MessageStart"]["properties"]


@pytest.mark.parametrize("options", [{"strategy": "tool_loop"}, {"model": "auto"}, {"model": None}])
def test_a_strategy_or_model_option_is_422_and_nothing_runs(options):
    app = create_demo_app(settings=DemoSettings(heartbeat_seconds=5))
    r = TestClient(app).post("/api/chat", json={"messages": [{"role": "user", "text": "Paid amount by payer"}],
                                                "options": options}, headers=LABS)
    assert r.status_code == 422 and r.json()["error"]["code"] == "validation"
    assert not [e for e in app.state.audit.events if e["event"] == "chat_message"]


def test_message_start_names_no_strategy(client):
    evs = events(client.post("/api/chat", json={"messages": [{"role": "user", "text": "Paid amount by payer"}]},
                             headers=LABS))
    assert evs[0]["type"] == "message.start" and "strategy" not in evs[0] and evs[0]["model"]
    assert evs[-1]["type"] == "message.end"
