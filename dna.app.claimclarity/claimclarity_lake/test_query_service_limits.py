import pytest

from claimclarity_lake import query_service as query_service_module
from claimclarity_lake.audit_chain import HashChainLog
from claimclarity_lake.query_service import ControlRequestRefused, QueryService
from claimclarity_lake.session import LakeViews


class EmptyLake:
    def session_views(self, escalate):
        return LakeViews(version="v1", view_sql_by_relation={}, allowed_prefixes=[], secret_sql=None,
                         session_memory_limit="3GB")


class FakeQuackConnection:
    def execute(self, statement, parameters=None):
        return self

    def fetchone(self):
        return ("quack:localhost:1",)

    def fetchall(self):
        return []

    def close(self):
        pass


@pytest.fixture
def opened_lake_views(monkeypatch):
    opened = []

    def fake_open_hardened_connection(lake_views, escalate, before_configuration_lock=None):
        opened.append(lake_views)
        return FakeQuackConnection()

    monkeypatch.setattr(query_service_module, "open_hardened_connection", fake_open_hardened_connection)
    return opened


@pytest.fixture
def service(tmp_path, opened_lake_views):
    query_service = QueryService({"mock": EmptyLake()}, HashChainLog(tmp_path / "audit.jsonl"),
                                 memory_budget_megabytes=4096, maximum_open_sessions=2)
    yield query_service
    query_service.close_all()


def open_session(service):
    return service.open_session("mock", "analyst@mock.example", False, "request")


def test_third_session_is_refused_until_one_closes(service):
    first = open_session(service)
    open_session(service)
    with pytest.raises(ControlRequestRefused, match="query service is busy: 2 sessions open"):
        open_session(service)
    assert service.close_session(first["session_id"], first["quack_token"])
    assert open_session(service)["session_id"] in service.sessions


def test_a_refused_open_releases_its_slot(service):
    with pytest.raises(ControlRequestRefused, match="no lake"):
        service.open_session("labcorp", "analyst@labcorp.example", False, "request")
    assert service.sessions == {}


def test_each_session_gets_the_budget_divided_by_the_maximum_open_sessions(service, opened_lake_views):
    open_session(service)
    assert [lake_views.session_memory_limit for lake_views in opened_lake_views] == ["2048MB"]
