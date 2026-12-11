import pytest
from fastapi.testclient import TestClient

from api.app import Settings, create_app

pytest.importorskip("demo")

from demo.api.app import DemoSettings, create_demo_app
from api.backends import AuthBackend, AuthContext, AuthError
from demo.api.auth import DemoAuth
from api.store import Principal
from api.tests.conftest import LABS

TOKEN = LABS["Authorization"].split(" ", 1)[1]


def _client():
    return TestClient(create_demo_app(settings=DemoSettings(heartbeat_seconds=5)))


def test_cookie_session_mutation_needs_csrf_header():
    c = _client()
    c.cookies.set("claimclarity_session", TOKEN)
    r = c.delete("/api/conversations/c1")
    assert r.status_code == 403
    assert r.json() == {"error": {"code": "access_denied", "message": "Missing CSRF header."}}
    assert "default-src 'none'" in r.headers["content-security-policy"] and r.headers["cache-control"] == "no-store"
    assert c.delete("/api/conversations/c1", headers={"x-claimclarity-csrf": "1"}).status_code == 404


def test_cookie_session_reads_need_no_csrf_header():
    c = _client()
    c.cookies.set("claimclarity_session", TOKEN)
    assert c.get("/api/conversations").status_code == 200


def test_bearer_requests_are_not_csrf_checked():
    c = _client()
    assert c.delete("/api/conversations/c1", headers=LABS).status_code == 404


def test_csrf_check_covers_every_mutating_method():
    c = _client()
    c.cookies.set("claimclarity_session", TOKEN)
    for method, path in [("POST", "/api/chat"),
                         ("PATCH", "/api/conversations/c1"), ("DELETE", "/api/conversations/c1"),
                         ("POST", "/api/conversations/search")]:
        assert c.request(method, path, json={}).status_code == 403, (method, path)


def test_token_is_never_read_from_the_url():
    c = _client()
    for q in ("token", "access_token", "claimclarity_session", "authorization"):
        assert c.get(f"/api/conversations?{q}={TOKEN}").status_code == 401


def test_production_create_app_has_no_demo_fallback():
    with pytest.raises(TypeError, match="auth"):
        create_app(settings=Settings())


class FakeRealAuth:
    mode = "real"

    def authenticate(self, token: str, request_id: str) -> AuthContext:
        if token != "opaque-session-123":
            raise AuthError("invalid or expired session")
        inner = DemoAuth().authenticate(TOKEN, request_id).opener
        return AuthContext(Principal("labcorp", "analyst@labcorp.example"), inner)


def test_a_real_backend_plugs_in_through_the_protocol():
    auth: AuthBackend = FakeRealAuth()
    c = TestClient(create_demo_app(auth=auth, settings=DemoSettings(heartbeat_seconds=5)))
    c.cookies.set("claimclarity_session", "opaque-session-123")
    assert c.get("/api/conversations").status_code == 200
    c.cookies.set("claimclarity_session", "expired")
    r = c.get("/api/conversations")
    assert r.status_code == 401 and r.json()["error"]["code"] == "auth_expired"
