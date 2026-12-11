import json
import os

os.environ.setdefault("CLAIMCLARITY_API_DEMO_PACE", "0")

import pytest
from fastapi.testclient import TestClient

from demo.api.app import DemoSettings, create_demo_app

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


@pytest.fixture
def app():
    return create_demo_app(settings=DemoSettings(heartbeat_seconds=5))


@pytest.fixture
def client(app):
    return TestClient(app)


def claimclarity(*words):
    from demo.api.scripted_model import ScriptedTurn
    from demo.api.scenarios import command
    return ScriptedTurn(tool_calls=[("claimclarity", {"command": command(*words)})])


def scripted_analyzer(*turns, seconds_per_turn: float = 0.0):
    from demo.api.scripted_model import ScriptedModel, scripted_turns
    from api.strands_analyzer import AnalyzerSettings, StrandsAnalyzer
    return StrandsAnalyzer(AnalyzerSettings(model_kind="scripted"),
                           lambda scenario=None: ScriptedModel(scripted_turns(*turns), seconds_per_turn=seconds_per_turn),
                           "scripted")
