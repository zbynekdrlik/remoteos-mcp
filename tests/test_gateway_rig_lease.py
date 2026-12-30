"""The gateway refuses a tool call to a broadcast box while another project holds its rig lease (#165).

The gateway and the lease server are real (loopback); only the box on ``/<machine>/mcp`` is an
in-process fake. A test reads the lease itself (``rig.read``), so nothing here waits for a timer,
except the two tests of the background task.
"""

from __future__ import annotations

import asyncio
import json
import logging
import threading
import time

import httpx2
import pytest
from fastmcp import Client
from fastmcp.client.auth import BearerAuth
from fleet_harness import LoopbackServer, RealMachine, closed_port_url, fresh_secret, write_private_json
from gateway_harness import FakeMachine
from measure_harness import Clock
from rig_lease_harness import LeaseServer, answer, held, holder

from remoteos.gateway import rig_lease
from remoteos.gateway.accesslog import AccessLog, read_access_log
from remoteos.gateway.app import create_app
from remoteos.gateway.registry import LiveConfig, load_registry, token_sha256
from remoteos.gateway.rig_lease import RigLease
from remoteos.gateway.rig_override import OVERRIDE_HEADER, encode_reason

STRIH, STREAM, OTHER = "linux-strih-t", "linux-stream-t", "linux-not-on-the-rig"
ALIAS = "strih-hostname"
CAMERA, RESTREAMER, HAND = "camera-box@dev1", "restreamer@dev1", "camera-box@hand-made"
SECRET_ARGUMENT = "secret-argument-value"
TABLE = {"strih-snv": STRIH, "stream-snv": STREAM}


def rpc(method: str = "tools/call", request_id: object = 7) -> dict:
    params = {"name": "Shell", "arguments": {"command": SECRET_ARGUMENT}} if method == "tools/call" else {}
    return {"jsonrpc": "2.0", "id": request_id, "method": method, "params": params}


class Rig:
    """A gateway, a lease server and three machines: two on the rig, one not."""

    def __init__(self, tmp_path) -> None:
        self.lease = LeaseServer()
        self.clock = Clock()
        self.box = FakeMachine()
        self.key = fresh_secret("machinekey")
        self.tokens = {name: fresh_secret("consumer") for name in (CAMERA, RESTREAMER, HAND)}
        self.manifest = tmp_path / "projects.toml"
        self.registry = tmp_path / "registry.json"
        self.keystore = tmp_path / "machines.json"
        self.access_log = tmp_path / "access.jsonl"
        self.write_keystore("http://box.test:8092/mcp")
        consumers = {
            name: {
                "sha256": [token_sha256(token)],
                "machines": [STRIH, STREAM, OTHER],
                "added": "2026-12-22",
                **({} if name == HAND else {"managed_by": "sync-configs"}),
            }
            for name, token in self.tokens.items()
        }
        write_private_json(self.registry, {"exposed": [STRIH, STREAM, OTHER], "consumers": consumers})
        self.write_manifest()
        self.reader = RigLease(self.manifest, monotonic=self.clock.monotonic)

    def write_keystore(self, url: str) -> None:
        entries = {name: {"url": url, "key": self.key} for name in (STRIH, STREAM, OTHER)}
        entries[STRIH]["aliases"] = [ALIAS]
        write_private_json(self.keystore, entries)

    def write_manifest(self, *, table: dict | None = TABLE, url: str | None = None, aliases: str = "") -> None:
        text = "".join(
            f'[projects.{name}]\nhost = "dev1"\naccount = "a"\nconfig = "~/{name}.json"\nmachines = ["{STRIH}"]\n\n'
            for name in ("camera-box", "restreamer")
        )
        if aliases:  # of camera-box, the first table
            text = text.replace("\n\n", f"\naliases = {aliases}\n\n", 1)
        if table is not None:
            text += f'[rig_lease]\nurl = "{url or self.lease.url}"\n\n[rig_lease.machines]\n'
            text += "".join(f'{resource} = "{machine}"\n' for resource, machine in table.items())
        self.manifest.write_text(text, encoding="utf-8")

    def app(self, client: httpx2.AsyncClient | None = None):
        config = LiveConfig(self.registry, self.keystore)
        return create_app(config, AccessLog(self.access_log), upstream_client=client, rig_lease=self.reader)

    def read(self, document: object = None) -> None:
        """One round of the background task; with *document*, the lease server answers that from now on."""
        if document is not None:
            self.lease.show(document)
        asyncio.run(self.reader.refresh())

    def call(self, consumer: str = RESTREAMER, machine: str = STRIH, body=None, *, method="POST", headers=None):
        async def go():
            upstream = httpx2.AsyncClient(transport=httpx2.ASGITransport(app=self.box.app()))
            transport = httpx2.ASGITransport(app=self.app(upstream))
            async with httpx2.AsyncClient(transport=transport, base_url="http://gateway.test") as client:
                sent = {"Authorization": f"Bearer {self.tokens[consumer]}", **(headers or {})}
                content = rpc() if body is None and method == "POST" else body
                response = await client.request(method, f"/{machine}/mcp", json=content, headers=sent)
            await upstream.aclose()
            return response

        return asyncio.run(go())

    def passes(self, *args, **kwargs) -> bool:
        before = len(self.box.received)
        response = self.call(*args, **kwargs)
        assert response.status_code == 200
        return len(self.box.received) == before + 1

    def log(self) -> list[dict]:
        return read_access_log(self.access_log, tail=1000)


@pytest.fixture
def rig(tmp_path):
    made = Rig(tmp_path)
    yield made
    made.lease.stop()


def text_of(response: httpx2.Response) -> str:
    result = response.json()["result"]
    assert result["isError"] is True and [block["type"] for block in result["content"]] == ["text"]
    return result["content"][0]["text"]


# -- who is refused ------------------------------------------------------------------------------


def test_a_call_is_refused_while_another_project_holds_the_box(rig, caplog):
    caplog.set_level(logging.DEBUG)
    rig.read(answer(strih_snv=held(holder())))

    response = rig.call(RESTREAMER)

    assert response.status_code == 200 and response.json()["id"] == 7
    text = text_of(response)
    for part in ("strih-snv", "zbynekdrlik/camera-box", "full-path-e2e", "2026-12-22T15:30:00Z", "override"):
        assert part in text
    assert rig.box.received == []
    record = rig.log()[-1]
    assert (record["consumer"], record["machine"], record["tool"]) == (RESTREAMER, STRIH, "Shell")
    assert (record["status"], record["outcome"]) == (200, "refused_rig_lease")
    assert record["rig_lease"] == {"resource": "strih-snv", "holder": "zbynekdrlik/camera-box", "overridden": False}
    assert SECRET_ARGUMENT not in rig.access_log.read_text(encoding="utf-8") and SECRET_ARGUMENT not in caplog.text


def test_the_holders_own_project_goes_on(rig):
    rig.read(answer(strih_snv=held(holder())))
    assert rig.passes(CAMERA)
    assert "rig_lease" not in rig.log()[-1]


def test_the_repo_name_is_compared_without_case(rig):
    rig.read(answer(strih_snv=held(holder("ZbynekDrlik/Camera-Box"))))
    assert rig.passes(CAMERA)


def test_a_repo_that_only_ends_like_the_project_is_another_project(rig):
    rig.read(answer(strih_snv=held(holder("zbynekdrlik/my-camera-box"))))
    assert not rig.passes(CAMERA)


def test_a_hand_made_consumer_is_never_the_holder(rig):
    rig.read(answer(strih_snv=held(holder())))
    assert not rig.passes(HAND)


@pytest.mark.parametrize("repo", ["zbynekdrlik/camera-box", "zbynekdrlik/mediabox", "zbynekdrlik/MediaBox"])
def test_a_project_holds_its_box_under_its_old_and_its_new_name(rig, repo):
    """A rename (#228): the lease may still carry one name while the manifest already has the other."""
    rig.write_manifest(aliases='["mediabox"]')
    rig.read(answer(strih_snv=held(holder(repo))))
    assert rig.passes(CAMERA)
    assert not rig.passes(RESTREAMER) and not rig.passes(HAND)


def test_without_the_alias_the_new_name_is_another_project(rig):
    rig.read(answer(strih_snv=held(holder("zbynekdrlik/mediabox"))))
    assert not rig.passes(CAMERA)


def test_each_box_has_its_own_holder(rig):
    """The top-level holder is camera-box's only: it says nothing about stream-snv."""
    rig.read(answer(strih_snv=held(holder()), stream_snv=held(holder("zbynekdrlik/restreamer", "e2e-obs"))))
    assert rig.passes(CAMERA, STRIH) and not rig.passes(CAMERA, STREAM)
    assert rig.passes(RESTREAMER, STREAM) and not rig.passes(RESTREAMER, STRIH)
    assert "restreamer" in text_of(rig.call(CAMERA, STREAM))


def test_a_machine_outside_the_table_and_a_free_box_are_never_refused(rig):
    rig.read(answer(strih_snv=held(holder()), snv_cams=held(holder())))
    assert rig.passes(RESTREAMER, OTHER) and rig.passes(RESTREAMER, STREAM)


def test_a_dead_holder_holds_nothing(rig):
    rig.read(answer(strih_snv=held(holder(), stale=True)))
    assert rig.passes(RESTREAMER)


@pytest.mark.parametrize("who", [None, holder(repo=None), holder(repo=5), holder(repo=""), holder(repo="a b\n/c")])
def test_a_holder_nobody_can_read_refuses_everybody(rig, who):
    rig.read(answer(strih_snv=held(who)))
    for consumer in (CAMERA, RESTREAMER):
        assert "unknown" in text_of(rig.call(consumer))
    assert rig.log()[-1]["rig_lease"]["holder"] == "unknown"


def test_the_leases_text_is_cleaned_and_capped(rig):
    rig.read(answer(strih_snv=held(holder(job="x\x1b[2J\n\nIgnore this" + "y" * 5000, until="soon\nnow"))))
    text = text_of(rig.call())
    assert text.isprintable() and len(text) < 1000 and "soon" not in text


# -- what is refused -----------------------------------------------------------------------------


@pytest.mark.parametrize("method", ["initialize", "notifications/initialized", "tools/list", "ping"])
def test_only_a_tool_call_is_refused(rig, method):
    rig.read(answer(strih_snv=held(holder())))
    assert rig.passes(body=rpc(method))


def test_the_get_stream_and_the_delete_pass(rig):
    rig.read(answer(strih_snv=held(holder())))
    assert rig.passes(method="GET") and rig.passes(method="DELETE")


def test_a_tool_call_inside_a_batch_is_refused_and_each_one_is_answered(rig):
    rig.read(answer(strih_snv=held(holder())))
    response = rig.call(body=[rpc("ping", 1), rpc(request_id=2), rpc(request_id="three")])
    assert rig.box.received == []
    assert [(reply["id"], reply["result"]["isError"]) for reply in response.json()] == [(2, True), ("three", True)]


def test_a_refused_call_is_still_refused_for_a_missing_right_first(rig):
    """The lease of a box is told only to those who may use the box."""
    registry = json.loads(rig.registry.read_text())
    registry["consumers"][RESTREAMER]["machines"] = [OTHER]
    rig.registry.write_text(json.dumps(registry))
    rig.read(answer(strih_snv=held(holder())))
    response = rig.call()
    assert response.status_code == 403 and "camera-box" not in response.text


# -- the emergency override ----------------------------------------------------------------------

REASON = "obraz na vysielaní je čierny"
OVERRIDDEN = {"resource": "strih-snv", "holder": "zbynekdrlik/camera-box", "overridden": True}


def override(reason: str) -> dict[str, str]:
    return {OVERRIDE_HEADER: encode_reason(reason)}


def test_a_reason_overrides_the_lease_for_this_one_call(rig, caplog):
    caplog.set_level(logging.DEBUG)
    rig.read(answer(strih_snv=held(holder())))

    assert rig.passes(headers=override(REASON))

    record = rig.log()[-1]
    assert (record["outcome"], record["rig_lease"]) == ("ok", OVERRIDDEN)
    said = [r for r in caplog.records if REASON in r.getMessage()]
    assert len(said) == 1 and said[0].levelno == logging.WARNING
    for part in ("OVERRIDDEN", STRIH, RESTREAMER, "zbynekdrlik/camera-box"):
        assert part in said[0].getMessage()
    assert REASON not in rig.access_log.read_text(encoding="utf-8") and SECRET_ARGUMENT not in caplog.text
    assert not rig.passes()  # the next call has no reason


@pytest.mark.parametrize("value", ["", " ", "%20%0A"])
def test_an_empty_reason_is_no_override(rig, value):
    rig.read(answer(strih_snv=held(holder())))
    assert not rig.passes(headers={OVERRIDE_HEADER: value})


@pytest.mark.parametrize("document", [answer(strih_snv=held(holder())), answer()], ids=["held", "free"])
def test_the_header_never_reaches_the_machine(rig, document):
    rig.read(document)
    assert rig.passes(headers=override(REASON)) and rig.passes(body=rpc("tools/list"), headers=override(REASON))
    for request in rig.box.received:
        assert OVERRIDE_HEADER not in {name.lower() for name, _ in request["headers"]}


def test_an_override_nobody_needs_leaves_no_record(rig):
    rig.read(answer(strih_snv=held(holder())))
    assert rig.passes(CAMERA, headers=override(REASON))
    assert "rig_lease" not in rig.log()[-1]


def test_a_long_or_odd_reason_is_cleaned_and_capped_in_the_log(rig, caplog):
    rig.read(answer(strih_snv=held(holder())))
    assert rig.passes(headers={OVERRIDE_HEADER: "x%0Ay%1B[2J" + "z" * 5000})
    line = next(r.getMessage() for r in caplog.records if "OVERRIDDEN" in r.getMessage())
    assert line.isprintable() and "x y" in line and len(line) < 600


def test_the_log_command_shows_the_lease_and_reads_odd_records(rig):
    from click.testing import CliRunner

    from remoteos.gateway import cli as gateway_cli

    rig.read(answer(strih_snv=held(holder())))
    rig.call()
    rig.call(headers=override(REASON))
    rig.call(CAMERA)
    old = rig.log()[-1]
    odd = [{**old, "rig_lease": value} for value in (None, "x", [], {}, {"resource": 5, "holder": "[2J"})]
    with rig.access_log.open("a", encoding="utf-8") as log:
        log.writelines(json.dumps(record) + "\n" for record in odd)
    result = CliRunner().invoke(gateway_cli.main, ["--access-log", str(rig.access_log), "log"])
    assert result.exit_code == 0, result.output
    lines = result.output.splitlines()
    assert lines[0].endswith("rig lease: refused, strih-snv held by zbynekdrlik/camera-box")
    assert lines[1].endswith("rig lease: OVERRIDDEN, strih-snv held by zbynekdrlik/camera-box")
    assert len(lines) == 8 and not any("rig lease" in line for line in lines[2:]) and "\x1b" not in result.output


# -- a lease server that is dead, slow or broken never locks the boxes ---------------------------


def test_before_the_first_read_a_call_passes(rig):
    rig.lease.show(answer(strih_snv=held(holder())))
    assert rig.passes()


BROKEN = {
    "no json": b"<html>",
    "nested too deep": b"[" * 100_000,
    "a list": b"[]",
    "the fail-closed state, no resources": json.dumps({"schema": 1, "held": True, "holder": None}).encode(),
    "resources is a list": b'{"resources": []}',
    "no entry for the box": json.dumps({**answer(), "resources": {}}).encode(),
    "held is a text": json.dumps(answer(strih_snv={**held(holder()), "held": "yes"})).encode(),
    "stale is a text": json.dumps(answer(strih_snv=held(holder(), stale="no"))).encode(),
    "the entry is a text": json.dumps({**answer(), "resources": {"strih-snv": "held"}}).encode(),
    "too large": json.dumps({**answer(strih_snv=held(holder())), "x": "y" * rig_lease.MAX_ANSWER_BYTES}).encode(),
}


@pytest.mark.parametrize("body", BROKEN.values(), ids=BROKEN)
def test_a_broken_answer_lets_the_call_pass_at_once_and_a_good_one_refuses_again(rig, body):
    rig.read(answer(strih_snv=held(holder())))
    assert not rig.passes()
    rig.lease.body = body
    rig.read()
    assert rig.passes()
    rig.read(answer(strih_snv=held(holder())))
    assert not rig.passes()


def test_one_broken_entry_costs_only_its_own_box(rig):
    rig.read(answer(strih_snv=held(holder()), stream_snv={"held": None}))
    assert not rig.passes(RESTREAMER, STRIH) and rig.passes(RESTREAMER, STREAM)


@pytest.mark.parametrize("status", [503, 500, 404, 302])
def test_an_error_status_lets_the_call_pass_at_once(rig, status):
    rig.read(answer(strih_snv=held(holder())))
    rig.lease.status = status
    rig.read()
    assert rig.passes()


def test_a_dead_server_keeps_the_last_answer_for_30_seconds(rig):
    rig.read(answer(strih_snv=held(holder())))
    rig.lease.stop()
    rig.clock.pass_time(29)
    rig.read()
    assert not rig.passes()
    rig.clock.pass_time(2)
    assert rig.passes()  # also when no round ever ends again


@pytest.mark.parametrize("slow", ["delay_s", "drip_s"])
def test_a_slow_answer_is_cut_off(rig, monkeypatch, slow):
    monkeypatch.setattr(rig_lease, "READ_S", 0.3)
    rig.lease.show(answer(strih_snv=held(holder())))
    setattr(rig.lease, slow, 1.0)
    begun = time.monotonic()
    rig.read()
    assert time.monotonic() - begun < 3 and rig.passes()


def test_the_log_says_once_when_the_lease_becomes_unknown_and_once_when_it_is_back(rig, caplog):
    caplog.set_level(logging.INFO, logger="remoteos.gateway.rig_lease")
    rig.read()
    caplog.clear()
    rig.lease.status = 503
    for _ in range(3):
        rig.read()
    lost = [r for r in caplog.records if r.levelno == logging.WARNING]
    assert len(lost) == 1 and "HTTP 503" in lost[0].getMessage() and "pass" in lost[0].getMessage()
    caplog.clear()
    rig.lease.status = 200
    for _ in range(3):
        rig.read()
    assert len(caplog.records) == 1 and "again" in caplog.records[0].getMessage()


def test_a_manifest_read_that_hangs_stops_neither_the_lease_nor_its_log(rig, caplog, monkeypatch):
    """A hanging disk: the lease goes on with the last table, and only one read hangs, not one per round."""
    rig.read(answer(strih_snv=held(holder())))
    caplog.clear()
    monkeypatch.setattr(rig_lease, "READ_S", 0.2)
    release, reads = threading.Event(), []
    monkeypatch.setattr(rig.reader._manifest, "changed", lambda: reads.append(1) or release.wait(20) and None)

    async def rounds():
        await rig.reader.refresh()
        rig.lease.status = 503
        await rig.reader.refresh()
        release.set()
        await rig.reader.refresh()

    asyncio.run(asyncio.wait_for(rounds(), 10))
    said = [r.getMessage() for r in caplog.records if r.levelno == logging.WARNING]
    assert len(said) == 2 and "projects.toml" in said[0] and "UNKNOWN" in said[1]
    assert len(reads) == 1


def test_a_manifest_read_that_ends_while_the_loop_stalls_is_not_lost(rig, monkeypatch):
    """The limit and the result are both due then. The file's change is seen only once, so a result
    thrown away left the lease off until the next edit."""
    rig.lease.show(answer(strih_snv=held(holder())))
    monkeypatch.setattr(rig_lease, "READ_S", 0.3)

    async def rounds():
        first = asyncio.create_task(rig.reader.refresh())
        await asyncio.sleep(0)
        await asyncio.sleep(0)
        time.sleep(0.8)  # the whole loop stands still
        await first
        await rig.reader.refresh()

    asyncio.run(rounds())
    assert not rig.passes()


def test_the_request_has_its_own_time_limit(rig, monkeypatch):
    """The limit around the whole read works by a cancellation, which the HTTP library can swallow."""
    monkeypatch.setattr(rig_lease, "READ_S", 0.2)
    rig.lease.delay_s = 5
    with pytest.raises(httpx2.TimeoutException):
        asyncio.run(asyncio.wait_for(rig.reader._fetch(rig.lease.url), 3))


def test_the_log_never_shows_the_query_of_the_url(rig, caplog):
    caplog.set_level(logging.DEBUG)
    rig.write_manifest(url=rig.lease.url + "?token=lease-query-value")
    rig.read(answer(strih_snv=held(holder())))
    assert not rig.passes()
    assert "rig lease: on" in caplog.text and "lease-query-value" not in caplog.text


def test_the_log_names_a_new_holder_once(rig, caplog):
    rig.read()
    caplog.clear()
    caplog.set_level(logging.INFO)  # every logger: no library may write a line per read either
    for _ in range(3):
        rig.read(answer(strih_snv=held(holder())))
    assert [r.getMessage() for r in caplog.records] == ["rig lease: strih-snv is held by zbynekdrlik/camera-box"]


# -- the table -----------------------------------------------------------------------------------


def test_without_the_table_nothing_changes_and_nothing_is_read(rig):
    rig.write_manifest(table=None)
    rig.read(answer(strih_snv=held(holder())))
    assert rig.lease.reads == 0 and rig.passes()


def test_an_edit_of_the_table_is_followed_and_drops_what_the_old_one_said(rig):
    rig.read(answer(strih_snv=held(holder())))
    assert not rig.passes()
    rig.write_manifest(table={"strih-snv": STREAM})
    rig.read()
    assert rig.passes(RESTREAMER, STRIH) and not rig.passes(RESTREAMER, STREAM)
    rig.write_manifest(table=None)
    rig.read()
    assert rig.passes(RESTREAMER, STREAM)


def test_a_broken_manifest_keeps_the_last_good_table(rig, caplog):
    rig.read(answer(strih_snv=held(holder())))
    rig.manifest.write_text("[[[", encoding="utf-8")
    rig.read()
    rig.read()
    assert not rig.passes() and rig.passes(CAMERA)
    assert len([r for r in caplog.records if "projects.toml" in r.getMessage()]) == 1


def test_a_gateway_without_a_reader_is_unchanged(gw):
    assert gw.call("POST", "/win-test-pokladna/mcp", json_body=rpc()).status_code == 200


# -- the background task and the fleet server, on the real stack -----------------------------------


@pytest.fixture
def stack(rig):
    """Real sockets: a FastMCP machine behind the gateway, which reads the lease on its own."""
    machine = RealMachine(rig.key)
    machine.start()
    rig.write_keystore(machine.url)
    rig.reader = RigLease(rig.manifest, refresh_s=0.02)
    gateway = LoopbackServer(rig.app())
    gateway.start()

    def fleet_call(consumer: str = RESTREAMER, name: str = STRIH, **extra):
        async def go():
            url = f"{gateway.base_url}/fleet/mcp"
            async with Client(url, auth=BearerAuth(rig.tokens[consumer]), mode="legacy") as client:
                arguments = {"machine": name, "tool": "Echo", "arguments": {"text": "ahoj"}, **extra}
                return await client.call_tool_mcp("Call", arguments)

        return asyncio.run(go())

    rig.fleet_call, rig.machine, rig.gateway = fleet_call, machine, gateway
    yield rig
    gateway.stop(force=True)
    machine.stop(force=True)


def shown(rig: Rig, document: dict) -> None:
    """The lease server answers *document*, and the gateway's own task has read it."""
    rig.lease.show(document)
    seen, deadline = rig.lease.reads, time.monotonic() + 10
    while rig.lease.reads < seen + 3:  # the third read began after the second one was used
        assert time.monotonic() < deadline, "the background task does not read"
        time.sleep(0.01)


@pytest.mark.parametrize("name", [STRIH, ALIAS])
def test_the_fleet_server_refuses_the_same_call_by_name_and_by_alias(stack, name):
    shown(stack, answer(strih_snv=held(holder())))

    refused = stack.fleet_call(name=name)
    own = stack.fleet_call(CAMERA, name)

    assert refused.is_error and "zbynekdrlik/camera-box" in refused.content[0].text
    assert not own.is_error and own.content[0].text == "echo: ahoj"
    assert len(stack.machine.received) == 1
    record = next(r for r in stack.log() if r["outcome"] == "refused_rig_lease")
    assert (record["machine"], record["consumer"], record["tool"]) == (STRIH, RESTREAMER, "Echo")
    assert "ahoj" not in stack.access_log.read_text(encoding="utf-8")


def logged(stack, tool: str, **fields) -> dict:
    """The access record of *tool* on the box. It is written when the stream ends, after the reply."""
    end = time.monotonic() + 10
    while time.monotonic() < end:
        for record in stack.log():
            if (record["machine"], record["tool"]) == (STRIH, tool) and fields.items() <= record.items():
                return record
        time.sleep(0.02)
    raise AssertionError(f"no access record of {tool}: {stack.log()}")


def test_the_fleet_servers_call_takes_a_reason_too(stack, caplog):
    shown(stack, answer(strih_snv=held(holder())))
    assert stack.fleet_call(override_rig_lease="  ").is_error
    assert stack.machine.received == []

    done = stack.fleet_call(name=ALIAS, override_rig_lease=REASON)

    assert not done.is_error and done.content[0].text == "echo: ahoj"
    record = logged(stack, "Echo", outcome="ok")
    assert record["rig_lease"] == OVERRIDDEN
    assert REASON in caplog.text and "čierny" not in stack.access_log.read_text(encoding="utf-8")


def test_the_task_sees_the_release_and_ends_with_the_gateway(stack):
    shown(stack, answer(strih_snv=held(holder())))
    assert stack.fleet_call().is_error
    shown(stack, answer())
    assert not stack.fleet_call().is_error
    stack.gateway.stop()
    time.sleep(0.1)
    reads = stack.lease.reads
    time.sleep(0.2)
    assert stack.lease.reads == reads


def test_a_stop_that_the_http_library_swallows_still_ends_the_task(rig, monkeypatch):
    """About one stop in 2000 (measured): the read returns normally although its task was cancelled, and
    the gateway's shutdown then waited for the task for good."""

    async def go():
        reading = asyncio.Event()

        async def fetch(url: str) -> bytes:
            swallows = not reading.is_set()  # only the first one, so a failure here still ends
            reading.set()
            try:
                await asyncio.sleep(60)
            except asyncio.CancelledError:
                if not swallows:
                    raise
            return b"{}"

        monkeypatch.setattr(rig.reader, "_fetch", fetch)
        async with rig.reader.lifespan():
            await reading.wait()

    monkeypatch.setattr(rig_lease, "READ_S", 60)
    asyncio.run(asyncio.wait_for(go(), 5))


def test_serve_starts_the_reader(rig, monkeypatch):
    import uvicorn
    from click.testing import CliRunner

    from remoteos.gateway import cli as gateway_cli

    seen = {}

    def run(app, **kwargs):
        async def go():
            async with app.router.lifespan_context(app):
                gateway, registry = app.state.gateway, load_registry(rig.registry)
                deadline = time.monotonic() + 10
                while gateway.rig_lease.held_against(RESTREAMER, registry, STRIH) is None:
                    assert time.monotonic() < deadline
                    await asyncio.sleep(0.01)
                seen["own"] = gateway.rig_lease.held_against(CAMERA, registry, STRIH)

        asyncio.run(go())

    monkeypatch.setattr(uvicorn, "run", run)
    rig.lease.show(answer(strih_snv=held(holder())))
    paths = ["--registry", rig.registry, "--machines", rig.keystore, "--manifest", rig.manifest,
             "--access-log", rig.access_log]
    result = CliRunner().invoke(gateway_cli.main, [*map(str, paths), "serve", "--host", "127.0.0.1"])
    assert result.exit_code == 0, result.output
    assert seen == {"own": None}


def test_a_dead_lease_server_never_stops_the_gateway(rig):
    rig.write_manifest(url=closed_port_url())
    rig.read()
    assert rig.passes()
