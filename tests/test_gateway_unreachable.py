"""Why a machine is unreachable: the 503 text carries one cause tag (#158).

airuleset's MCP-failure gate reads the text: ``[offline]`` (the host gives no answer at all, e.g.
switched off) is not an owner question, ``[agent-down]`` / ``[dns]`` / ``[no-reply]`` are real faults.
The refused-connection and DNS cases run over a real socket / a real resolver; the connect
timeout cannot be produced reliably on a CI runner, so it comes from a transport that raises it.
"""

from __future__ import annotations

import errno
import json
import socket
import time

import httpx2
import pytest
from gateway_harness import MACHINE, _tools_list, _write_json

from remoteos.gateway.accesslog import read_access_log
from remoteos.gateway.unreachable import cause_of, last_answered

PREFIX = f"Machine '{MACHINE}' is unreachable through the gateway"


def _point_machine_at(gw, url: str) -> None:
    data = json.loads(gw.machines_path.read_text())
    for entry in data["mcpServers"].values():
        entry["url"] = url
    _write_json(gw.machines_path, data)


def _closed_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]  # closed again when the block ends: nothing listens there


def _message(resp) -> str:
    assert resp.status_code == 503
    return resp.json()["error"]["message"]


def test_a_live_host_that_refuses_the_port_is_agent_down(gw):
    _point_machine_at(gw, f"http://127.0.0.1:{_closed_port()}/mcp")
    gw.upstream_transport = httpx2.AsyncHTTPTransport()

    message = _message(gw.call("POST", f"/{MACHINE}/mcp", json_body=_tools_list()))

    assert message.startswith(f"{PREFIX} (ConnectError) [agent-down]: ")
    assert "the host is up but its MCP agent refuses the connection" in message
    [record] = read_access_log(gw.access_log_path)
    assert (record["status"], record["outcome"]) == (503, "upstream_unreachable")


def test_a_name_that_does_not_resolve_is_dns(gw):
    _point_machine_at(gw, "http://no-such-box.invalid:8092/mcp")
    gw.upstream_transport = httpx2.AsyncHTTPTransport()

    message = _message(gw.call("POST", f"/{MACHINE}/mcp", json_body=_tools_list()))

    assert message.startswith(f"{PREFIX} (ConnectError) [dns]: ")
    assert "its host name no-such-box.invalid does not resolve" in message


def _raising(exc_type, text: str, cause: BaseException | None = None):
    def handler(request: httpx2.Request) -> httpx2.Response:
        raise exc_type(text, request=request) from cause

    return httpx2.MockTransport(handler)


@pytest.mark.parametrize(
    ("exc_type", "text", "cause"),
    [
        (httpx2.ConnectTimeout, "timed out", None),
        (httpx2.ConnectError, "[Errno 113] No route to host", OSError(113, "No route to host")),
        (httpx2.ConnectError, "[Errno 101] Network is unreachable", OSError(101, "Network is unreachable")),
    ],
)
def test_no_answer_from_the_host_is_offline(gw, exc_type, text, cause):
    gw.upstream_transport = _raising(exc_type, text, cause)

    message = _message(gw.call("POST", f"/{MACHINE}/mcp", json_body=_tools_list()))

    assert message.startswith(f"{PREFIX} ({exc_type.__name__}) [offline]: ")
    assert "the host gives no answer (switched off, asleep or off the network)" in message
    assert "last answered" not in message  # no status file: nothing is claimed


@pytest.fixture
def bratislava(monkeypatch):
    monkeypatch.setenv("TZ", "Europe/Bratislava")
    time.tzset()
    yield
    monkeypatch.undo()
    time.tzset()  # the process-wide zone back as it was for the tests after this one


def test_offline_names_when_check_last_saw_the_machine(gw, bratislava):
    status = gw.tmp / "state" / "machines-status.json"
    _write_json(status, {"machines": {MACHINE: {"state": "unreachable", "last_ok": "2026-12-06T12:48:30.674+00:00"}}})
    gw.status_path = status
    gw.upstream_transport = _raising(httpx2.ConnectTimeout, "timed out")

    message = _message(gw.call("POST", f"/{MACHINE}/mcp", json_body=_tools_list()))

    assert message.endswith("; last answered 2026-12-06 13:48 CET")


@pytest.mark.parametrize(
    "content",
    [
        "not json",
        json.dumps({"machines": {MACHINE: {"last_ok": 5}}}),
        json.dumps({"machines": {MACHINE: {"last_ok": "2026-12-06T12:48:30"}}}),  # no zone: not trusted
        json.dumps({"machines": ["not", "a", "dict"]}),
        json.dumps([1, 2]),
    ],
)
def test_an_unreadable_status_file_only_drops_the_time(gw, content):
    status = gw.tmp / "state" / "machines-status.json"
    status.parent.mkdir(parents=True, exist_ok=True)
    status.write_text(content)
    gw.status_path = status
    gw.upstream_transport = _raising(httpx2.ConnectTimeout, "timed out")

    message = _message(gw.call("POST", f"/{MACHINE}/mcp", json_body=_tools_list()))

    assert "[offline]" in message
    assert "last answered" not in message


def test_any_other_request_error_is_no_reply(gw):
    gw.upstream_transport = _raising(httpx2.RemoteProtocolError, "Server disconnected without sending a response.")

    message = _message(gw.call("POST", f"/{MACHINE}/mcp", json_body=_tools_list()))

    assert message.startswith(f"{PREFIX} (RemoteProtocolError) [no-reply]: ")


def _group(*errors: OSError) -> BaseException:
    """What anyio raises when every address failed: an OSError caused by a group of attempts."""
    try:
        raise OSError("All connection attempts failed") from ExceptionGroup("attempts", list(errors))
    except OSError as exc:
        return exc


def _wrapped(inner: BaseException, outer=httpx2.ConnectError) -> BaseException:
    try:
        raise outer("All connection attempts failed") from inner
    except outer as exc:
        return exc


@pytest.mark.parametrize("code", [errno.EHOSTUNREACH, errno.ENETUNREACH, errno.EHOSTDOWN, errno.ETIMEDOUT])
def test_every_no_answer_errno_in_a_group_is_offline(code):
    assert cause_of(_wrapped(_group(OSError(code, "x")))) == "offline"


def test_one_refusing_address_proves_a_live_host():
    group = _group(OSError(errno.EHOSTUNREACH, "x"), ConnectionRefusedError(errno.ECONNREFUSED, "y"))
    assert cause_of(_wrapped(group)) == "agent-down"


def test_a_resolver_error_anywhere_is_dns():
    assert cause_of(_wrapped(socket.gaierror(-2, "Name or service not known"))) == "dns"


def test_a_connect_timeout_under_a_wrapper_is_offline():
    assert cause_of(_wrapped(httpx2.ConnectTimeout("timed out"))) == "offline"


def test_a_status_file_over_the_cap_only_drops_the_time(tmp_path, monkeypatch):
    import remoteos.gateway.unreachable as unreachable

    status = tmp_path / "machines-status.json"
    status.write_text(json.dumps({"machines": {MACHINE: {"last_ok": "2026-12-06T12:48:30+00:00"}}}))
    monkeypatch.setattr(unreachable, "_MAX_STATUS_BYTES", 10)
    assert last_answered(status, MACHINE) is None


def test_the_status_file_is_reread_after_check_rewrites_it(tmp_path, bratislava):
    status = tmp_path / "machines-status.json"
    status.write_text(json.dumps({"machines": {MACHINE: {"last_ok": "2026-12-06T12:48:30+00:00"}}}))
    assert last_answered(status, MACHINE) == "2026-12-06 13:48 CET"
    status.write_text(json.dumps({"machines": {MACHINE: {"last_ok": "2026-12-06T13:58:30.123+00:00"}}}))
    assert last_answered(status, MACHINE) == "2026-12-06 14:58 CET"


def test_a_last_ok_that_overflows_local_time_only_drops_the_time(tmp_path, bratislava):
    status = tmp_path / "machines-status.json"  # UTC+1 pushes it past datetime.max
    status.write_text(json.dumps({"machines": {MACHINE: {"last_ok": "9999-12-31T23:59:00+00:00"}}}))
    assert last_answered(status, MACHINE) is None
