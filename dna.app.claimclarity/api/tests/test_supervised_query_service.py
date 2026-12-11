from pathlib import Path

import pytest

from api import server


class FakeProcess:
    def __init__(self, exit_code):
        self.exit_code = exit_code

    def poll(self):
        return self.exit_code


class FakeQueryServiceProcess:
    def __init__(self, control_socket, exit_code=None):
        self.process = FakeProcess(exit_code)
        self.control_socket = control_socket
        self.stopped = False

    def stop(self):
        self.stopped = True


class FakeClient:
    failing_sockets: set = set()

    def __init__(self, control_socket):
        self.control_socket = control_socket

    def open_session(self, customer, user, escalate, request_id):
        if self.control_socket in self.failing_sockets:
            raise ConnectionRefusedError(self.control_socket)
        return {"control_socket": self.control_socket, "customer": customer}


@pytest.fixture
def started(monkeypatch):
    monkeypatch.setattr(server, "QueryServiceClient", FakeClient)
    monkeypatch.setattr(FakeClient, "failing_sockets", set())
    processes = []

    def start_query_service(directory, mock_snapshot_dir):
        processes.append(FakeQueryServiceProcess(Path(directory) / f"control-{len(processes)}.sock"))
        return processes[-1]

    return start_query_service, processes


def test_a_dead_service_is_restarted_and_the_request_retried(started):
    start_query_service, processes = started
    supervised = server.SupervisedQueryService(start_query_service, "state", None)
    processes[0].process.exit_code = -9
    session = supervised.open_session("mock", "analyst@mock.example", False, "request")
    assert len(processes) == 2 and processes[0].stopped
    assert session["control_socket"] == processes[1].control_socket


def test_an_unreachable_service_is_restarted_and_a_second_failure_raises(started):
    start_query_service, processes = started
    supervised = server.SupervisedQueryService(start_query_service, "state", None)
    FakeClient.failing_sockets.update({Path("state/control-0.sock"), Path("state/control-1.sock")})
    with pytest.raises(OSError):
        supervised.open_session("mock", "analyst@mock.example", False, "request")
    assert len(processes) == 2
