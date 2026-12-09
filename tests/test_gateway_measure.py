"""Measurement windows and the call counter in the running gateway (#151, airuleset#1419). FLAG ONLY:
no call is ever refused, delayed or changed because of a window.

The real gateway app with its real lifespan, and real files under ``tmp_path``. Only the box's
transport is replaced (the repo's fake machine, or one that holds a call open). The two clocks are
injected, so nothing here waits for a minute to pass.
"""

from __future__ import annotations

import asyncio
import datetime as dt
import errno
import json
import logging
import os
import signal
import stat
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from contextlib import asynccontextmanager
from pathlib import Path

import httpx2
import pytest
from click.testing import CliRunner
from fastmcp import Client
from fastmcp.client.auth import BearerAuth
from fleet_harness import (
    LoopbackServer,
    RealMachine,
    closed_port_url,
    free_port,
    fresh_secret,
    hermetic_child_env,
    write_private_json,
)
from gateway_harness import (
    MACHINE,
    MACHINE_KEY_VALUE,
    OTHER_MACHINE,
    OTHER_TOKEN,
    SSE_BODY,
    TOKEN,
    WRONG_TOKEN,
    FakeMachine,
)
from measure_harness import DECISION, Clock, MeasureDir

from remoteos.gateway import cli as gateway_cli
from remoteos.gateway import counter_file as counter_module
from remoteos.gateway import measure as measure_module
from remoteos.gateway.accesslog import AccessLog, read_access_log
from remoteos.gateway.app import create_app
from remoteos.gateway.bounded import call_within, in_daemon_thread
from remoteos.gateway.check import hold_machines
from remoteos.gateway.counter_file import CounterFile
from remoteos.gateway.keystore import load_keystore
from remoteos.gateway.manifest import load_manifest
from remoteos.gateway.measure import CallCounter, Measurement
from remoteos.gateway.measure_registry import ProblemLog, current_account
from remoteos.gateway.registry import LiveConfig, load_registry, token_sha256

HOST = "gw-test-host"
BOX = "rig-a"
BOX_IP = "192.0.2.10"
OTHER_IP = "192.0.2.20"
ALPHA, BETA = "proj-alpha@gw-test-host", "proj-beta@gw-test-host"
AWAY, HAND = "proj-away@other-host", "alpha@gw-test-host"
PERIOD = 60
LOCK = ".mcp-calls.lock"
SECRET_ARGUMENT = "secret-argument-value"
TOOL_CALL = {
    "jsonrpc": "2.0",
    "id": 7,
    "method": "tools/call",
    "params": {"name": "Shell", "arguments": {"command": SECRET_ARGUMENT}},
}


class Rounds:
    """Keeps what production guarantees. There, one task does all the refreshes and another all the
    writes, so two of a kind never overlap. A test that calls ``refresh`` or ``write`` itself breaks
    that: a background read from before a clock jump could end after the test's own newer one and set
    its time back, and two first tries for the lock could make the gateway refuse itself.

    So all rounds of a kind wait for each other, and ``first_are_over`` waits until the first
    BACKGROUND rounds have really ended. Nothing may call them before that. Make this before the start.
    """

    def __init__(self, measurement: Measurement, *, writes: bool = True) -> None:
        self._over: dict[str, threading.Event] = {}  # not asyncio's: a test's server may run in another thread
        for name in ("refresh", "write") if writes else ("refresh",):
            setattr(measurement, name, self._one_at_a_time(name, getattr(measurement, name)))

    def _one_at_a_time(self, name: str, real):
        turn, over = asyncio.Lock(), threading.Event()
        self._over[name] = over

        async def round_() -> None:
            try:
                async with turn:
                    await real()
            finally:
                over.set()

        return round_

    async def first_are_over(self, *names: str) -> None:
        """Of the kinds in *names* ("refresh", "write"), or of all."""
        for name in names or self._over:
            assert await asyncio.to_thread(self._over[name].wait, 30), f"the first background {name} did not end"


class Rig:
    """A gateway with a measurement registry: two machines, and consumers of every kind."""

    def __init__(self, tmp_path) -> None:
        self.tmp = tmp_path
        self.clock = Clock()
        self.measure = MeasureDir(tmp_path / "measure")
        self.own = self.measure.account(current_account())
        self.counter_file = self.own / "mcp-calls.json"
        self.machine = FakeMachine()
        self.transport: httpx2.AsyncBaseTransport | None = None
        self.access_log = tmp_path / "state" / "access.jsonl"
        self.keystore = tmp_path / "cfg" / "machines.json"
        self.registry = tmp_path / "cfg" / "registry.json"
        self.manifest = tmp_path / "cfg" / "projects.toml"
        self.tokens = {name: fresh_secret("consumer") for name in (ALPHA, BETA, AWAY, HAND)}
        self.machines({MACHINE: BOX_IP, OTHER_MACHINE: OTHER_IP})
        write_private_json(
            self.registry,
            {
                "exposed": [MACHINE, OTHER_MACHINE],
                "consumers": {
                    name: {
                        "sha256": [token_sha256(token)],
                        "machines": [MACHINE, OTHER_MACHINE, "win-unexposed", "win-missing"],
                        "added": "2026-11-30",
                        **({} if name == HAND else {"managed_by": "sync-configs"}),
                    }
                    for name, token in self.tokens.items()
                },
            },
        )
        self.projects(
            {"proj-alpha": (HOST, "alpha"), "proj-beta": (HOST, "beta"), "proj-away": ("other-host", "alpha")}
        )
        self.measure.declare("alpha", {BOX: [BOX_IP]})

    def machines(self, hosts: dict[str, str]) -> None:
        write_private_json(
            self.keystore,
            {name: {"url": f"http://{host}:8092/mcp", "key": MACHINE_KEY_VALUE} for name, host in hosts.items()},
        )

    def projects(self, projects: dict[str, tuple[str, str]]) -> None:
        text = "".join(
            f'[projects.{name}]\nhost = "{host}"\naccount = "{account}"\n'
            f'config = "~/{name}.json"\nmachines = ["{MACHINE}"]\n'
            for name, (host, account) in projects.items()
        )
        self.manifest.write_text(text, encoding="utf-8")

    def hold(self, account: str, box: str = BOX, seconds: float = 600) -> None:
        self.measure.window(account, box, self.clock.wall + seconds)

    @asynccontextmanager
    async def running(self, **timing):
        """The started gateway. Its two tasks run once at the start and then an hour apart, so a test
        decides when the registry is read and the counter is written. *timing* changes that, and
        ``ready=False`` does not wait for those first rounds. Such a test waits for what it needs
        itself (``Running.rounds``), before it moves the clock."""
        ready = timing.pop("ready", True)
        timing = {"refresh_s": 3600, "write_s": 3600, "write_counter": True, **timing}
        config = LiveConfig(self.registry, self.keystore)
        measurement = Measurement(
            config,
            self.measure.root,
            manifest_path=self.manifest,
            local_host=HOST,
            clock=self.clock,
            **timing,
        )
        rounds = Rounds(measurement, writes=timing["write_counter"])
        upstream = httpx2.AsyncClient(transport=self.transport or httpx2.ASGITransport(app=self.machine.app()))
        app = create_app(config, AccessLog(self.access_log), upstream_client=upstream, measurement=measurement)
        async with app.router.lifespan_context(app):
            transport = httpx2.ASGITransport(app=app)
            async with httpx2.AsyncClient(transport=transport, base_url="http://gateway.test") as client:
                if ready:
                    await rounds.first_are_over()
                yield Running(self, measurement, client, rounds)

    def log(self) -> list[dict]:
        return read_access_log(self.access_log, tail=1000)

    def counted(self) -> dict:
        return json.loads(self.counter_file.read_text(encoding="utf-8"))


class Running:
    def __init__(
        self, rig: Rig, measurement: Measurement, client: httpx2.AsyncClient, rounds: Rounds
    ) -> None:
        self.rounds = rounds
        self.rig = rig
        self.measurement = measurement
        self.client = client

    async def call(self, consumer: str = BETA, machine: str = MACHINE, body: dict | None = TOOL_CALL,
                   method: str = "POST", token: str | None = None) -> httpx2.Response:
        headers = {"Authorization": f"Bearer {token or self.rig.tokens[consumer]}"}
        return await self.client.request(method, f"/{machine}/mcp", json=body, headers=headers)

    async def write(self) -> None:
        """A whole round: the counter needs a recent read of the registry."""
        await self.measurement.refresh()
        await self.measurement.write()

    async def count(self, box: str = BOX) -> int | None:
        """What the counter file says now (None = the box is not in it)."""
        await self.write()
        return self.rig.counted()["boxes"].get(box)


@pytest.fixture
def rig(tmp_path, caplog):
    caplog.set_level("DEBUG", logger="remoteos")
    return Rig(tmp_path)


def _flag(kind: str, account: str, box: str = BOX) -> dict:
    return {"box": box, "account": account, "kind": kind}


def _flags(rig: Rig) -> list:
    return [record.get("measure_window") for record in rig.log()]


def _window_lines(caplog) -> list[str]:
    return [r.getMessage() for r in caplog.records if "held box" in r.getMessage()]


async def _until(condition) -> None:
    for _ in range(1000):
        if condition():
            return
        await asyncio.sleep(0.01)
    raise AssertionError("the condition did not come true in 10 s")


# -- the flag ----------------------------------------------------------------------------------


def test_a_foreign_call_is_flagged_in_both_logs_and_answered_unchanged(rig, caplog):
    rig.hold("alpha")

    async def go():
        async with rig.running() as gateway:
            return await gateway.call(BETA)

    response = asyncio.run(go())

    assert (response.status_code, response.content) == (200, SSE_BODY)
    [received] = rig.machine.received
    assert json.loads(received["body"]) == TOOL_CALL
    [record] = rig.log()
    assert record["measure_window"] == [_flag("foreign", "alpha")]
    assert (record["status"], record["outcome"]) == (200, "ok")
    [line] = _window_lines(caplog)
    assert all(text in line for text in (MACHINE, BETA, BOX, "account=alpha", "kind=foreign", "Shell"))
    written = caplog.text + rig.access_log.read_text()
    for secret in (*rig.tokens.values(), MACHINE_KEY_VALUE, SECRET_ARGUMENT, DECISION, BOX_IP):
        assert secret not in written


def test_the_windows_own_account_is_not_flagged_and_another_box_is_free(rig, caplog):
    rig.hold("alpha")

    async def go():
        async with rig.running() as gateway:
            await gateway.call(ALPHA)
            await gateway.call(BETA, OTHER_MACHINE)

    asyncio.run(go())

    assert _flags(rig) == [None, None]
    assert all("measure_window" not in record for record in rig.log())  # the old record shape
    assert _window_lines(caplog) == []


def test_another_project_of_the_same_account_cannot_be_told_apart(rig):
    """The stated limit: the registry knows accounts, not projects."""
    rig.projects({"proj-alpha": (HOST, "alpha"), "proj-beta": (HOST, "alpha")})
    rig.hold("alpha")

    async def go():
        async with rig.running() as gateway:
            await gateway.call(BETA)

    asyncio.run(go())
    assert _flags(rig) == [None]


def test_a_call_from_the_windows_own_account_is_not_flagged_although_check_skips_the_box(rig):
    """The two rules differ on purpose: ``check`` is never part of a measurement, a call may be."""
    own = current_account()
    rig.projects({"proj-alpha": (HOST, own), "proj-beta": (HOST, "beta")})
    rig.hold(own)

    async def go():
        async with rig.running() as gateway:
            await gateway.call(ALPHA)
            await gateway.call(BETA)

    asyncio.run(go())
    assert _flags(rig) == [None, [_flag("foreign", own)]]
    moment = dt.datetime.fromtimestamp(rig.clock.wall, dt.timezone.utc)
    assert set(hold_machines(load_keystore(rig.keystore), rig.measure.root, moment).machines) == {MACHINE}


def test_closed_and_expired_windows_do_not_flag_and_one_ends_on_time_without_a_new_read(rig):
    rig.hold("gamma", seconds=-1)
    rig.measure.window("delta", BOX, rig.clock.wall + 600, state="closed")
    rig.hold("alpha", seconds=30)

    async def go():
        async with rig.running() as gateway:
            await gateway.call(BETA)
            rig.clock.pass_time(30)
            await gateway.call(BETA)

    asyncio.run(go())
    assert _flags(rig) == [[_flag("foreign", "alpha")], None]


def test_a_box_held_by_several_accounts_is_flagged_for_every_other_one(rig):
    rig.hold("alpha")
    rig.hold("beta")
    rig.hold("gamma")

    async def go():
        async with rig.running() as gateway:
            await gateway.call(BETA)

    asyncio.run(go())
    assert _flags(rig) == [[_flag("foreign", "alpha"), _flag("foreign", "gamma")]]


@pytest.mark.parametrize("consumer", [AWAY, HAND])
def test_a_consumer_without_a_mapping_is_never_the_owner(rig, caplog, consumer):
    """AWAY runs as "alpha" on ANOTHER host; HAND is a hand-made consumer called "alpha@..."."""
    rig.hold("alpha")

    async def go():
        async with rig.running() as gateway:
            return await gateway.call(consumer)

    assert asyncio.run(go()).status_code == 200
    assert _flags(rig) == [[_flag("unmapped", "alpha")]]
    [line] = _window_lines(caplog)
    assert "kind=unmapped" in line and consumer in line


def test_a_hand_made_consumer_with_a_projects_name_is_not_mapped(rig):
    data = json.loads(rig.registry.read_text())
    del data["consumers"][ALPHA]["managed_by"]
    write_private_json(rig.registry, data)
    rig.hold("alpha")

    async def go():
        async with rig.running() as gateway:
            await gateway.call(ALPHA)

    asyncio.run(go())
    assert _flags(rig) == [[_flag("unmapped", "alpha")]]


def test_the_mapping_follows_the_manifest_and_a_broken_one_keeps_the_last(rig, caplog):
    rig.hold("alpha")

    async def go():
        async with rig.running() as gateway:
            await gateway.call(ALPHA)
            rig.manifest.write_text('[gateway]\nurl = "secret-url-value"\n', encoding="utf-8")
            for _ in range(3):
                await gateway.measurement.refresh()
            await gateway.call(ALPHA)
            rig.projects({"proj-alpha": (HOST, "somebody")})
            await gateway.measurement.refresh()
            await gateway.call(ALPHA)
            rig.manifest.unlink()
            await gateway.measurement.refresh()
            await gateway.call(ALPHA)

    asyncio.run(go())
    assert _flags(rig) == [None, None, [_flag("foreign", "alpha")], [_flag("unmapped", "alpha")]]
    assert caplog.text.count("cannot be used") == 1
    assert "secret-url-value" not in caplog.text


def test_no_manifest_no_registry_and_no_folder_of_our_own_never_matter_to_a_call(rig, caplog):
    rig.manifest.unlink()
    rig.measure.root = rig.tmp / "nothing-here"

    async def go():
        async with rig.running() as gateway:
            responses = []
            for _ in range(3):
                await gateway.measurement.refresh()
                rig.clock.pass_time(PERIOD)
                await gateway.measurement.write()
                responses.append(await gateway.call(BETA))
            return responses

    assert [r.status_code for r in asyncio.run(go())] == [200, 200, 200]
    assert _flags(rig) == [None, None, None]
    assert caplog.text.count("nothing-here: cannot be read") == 1
    assert caplog.text.count("the call counter: cannot be written") == 1
    assert not (rig.tmp / "nothing-here").exists()  # airuleset makes these folders, never we


def test_one_read_serves_many_calls_and_the_next_read_is_seen(rig):
    async def go():
        async with rig.running() as gateway:
            rig.hold("alpha")  # after the read at the start
            for _ in range(3):
                await gateway.call(BETA)
            await gateway.measurement.refresh()
            await gateway.call(BETA)

    asyncio.run(go())
    assert _flags(rig) == [None, None, None, [_flag("foreign", "alpha")]]


def test_the_running_gateway_reads_the_registry_by_itself(rig):
    async def go():
        async with rig.running(refresh_s=0.01) as gateway:
            rig.hold("alpha")
            await _until(lambda: gateway.measurement.registry.windows)
            await gateway.call(BETA)

    asyncio.run(go())
    assert _flags(rig) == [[_flag("foreign", "alpha")]]


def test_a_machine_with_several_boxes_is_flagged_but_never_counted(rig, caplog):
    """A wrong boxes.json of one account must not hide another project's window."""
    rig.measure.declare("evil", {"alias": [BOX_IP]})
    rig.hold("alpha")

    async def go():
        async with rig.running() as gateway:
            rig.clock.pass_time(PERIOD)
            await gateway.call(BETA)
            return [(await gateway.count(), await gateway.count("alias")) for _ in range(3)]

    assert asyncio.run(go()) == [(None, None)] * 3
    assert _flags(rig) == [[_flag("foreign", "alpha")]]
    errors = [r.getMessage() for r in caplog.records if r.levelno == logging.ERROR]
    assert len(errors) == 2  # once for each account that declares one of the boxes
    assert all(MACHINE in error and "alias" in error and BOX in error for error in errors)
    assert any(" alpha: " in error for error in errors) and any(" evil: " in error for error in errors)


def test_list_machines_records_one_flag_for_two_machines_on_one_held_box(rig, caplog):
    with RealMachine(MACHINE_KEY_VALUE) as box:
        entry = {"url": box.url, "key": MACHINE_KEY_VALUE}
        write_private_json(rig.keystore, {MACHINE: entry, OTHER_MACHINE: entry})
        rig.measure.declare("alpha", {BOX: ["127.0.0.1"]})
        rig.hold("alpha")

        async def go():
            async with rig.running() as gateway:
                headers = {"Authorization": f"Bearer {rig.tokens[BETA]}",
                           "Accept": "application/json, text/event-stream"}
                body = {"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                        "params": {"name": "ListMachines", "arguments": {}}}
                return await gateway.client.post("/fleet/mcp", json=body, headers=headers)

        assert asyncio.run(go()).status_code == 200

    [record] = rig.log()
    assert (record["tool"], record["measure_window"]) == ("ListMachines", [_flag("foreign", "alpha")])
    lines = _window_lines(caplog)  # the service log still names each machine
    assert len(lines) == 2 and all(any(name in line for line in lines) for name in (MACHINE, OTHER_MACHINE))


def test_a_fault_in_the_flag_or_the_counter_never_reaches_the_call(rig, caplog, monkeypatch):
    def broken(*args, **kwargs):
        raise RuntimeError("secret-internal-text")

    rig.hold("alpha")

    async def go():
        async with rig.running() as gateway:
            monkeypatch.setattr(measure_module, "machine_host", broken)
            return [await gateway.call(BETA) for _ in range(3)]

    assert [r.status_code for r in asyncio.run(go())] == [200] * 3
    assert caplog.text.count("RuntimeError") == 1
    assert "secret-internal-text" not in caplog.text


# -- the test setup itself -----------------------------------------------------------------------


@pytest.mark.parametrize(
    ("target", "name"), [(measure_module, "read_registry"), (CounterFile, "take")], ids=["refresh", "write"]
)
def test_the_rig_waits_until_the_first_background_rounds_are_over(rig, monkeypatch, target, name):
    """A first read that ends after a clock jump would bring back the time before the jump."""
    real = getattr(target, name)
    first = _Stuck(real)
    monkeypatch.setattr(target, name, lambda *args: real(*args) if first.calls else first(*args))

    async def go():
        asyncio.get_running_loop().call_later(0.5, first.release.set)
        async with rig.running():
            return first.finished

    assert asyncio.run(go()) == 1


def test_a_tests_own_round_never_overlaps_a_background_one(rig, monkeypatch):
    """As in production, where one task does all the reads, one after the other."""
    real, active, most = measure_module.read_registry, [], []

    def slow(*args):
        active.append(1)
        most.append(len(active))
        time.sleep(0.02)
        active.pop()
        return real(*args)

    monkeypatch.setattr(measure_module, "read_registry", slow)

    async def go():
        async with rig.running(refresh_s=0.001) as gateway:
            for _ in range(10):
                await gateway.measurement.refresh()
                await asyncio.sleep(0.005)  # a background round can start here

    asyncio.run(go())
    assert len(most) > 11 and max(most) == 1


# -- what is counted ---------------------------------------------------------------------------


def test_every_request_sent_to_the_box_counts_and_only_those(rig):
    data = json.loads(rig.keystore.read_text())
    write_private_json(rig.keystore, {**data, "win-unexposed": {**data[MACHINE], "url": "http://192.0.2.30:8092/mcp"}})
    rig.measure.declare("alpha", {BOX: [BOX_IP], "rig-off": ["192.0.2.30"], "rig-free": [OTHER_IP]})
    rig.hold("alpha")

    async def go():
        async with rig.running() as gateway:
            rig.clock.pass_time(PERIOD)
            assert await gateway.count() == 0
            for method in ("initialize", "notifications/initialized", "tools/list"):
                assert (await gateway.call(body={"jsonrpc": "2.0", "id": 1, "method": method})).status_code == 200
            await gateway.call()
            await gateway.call(method="GET", body=None)
            await gateway.call(method="DELETE", body=None)
            refused = [
                await gateway.call(token=WRONG_TOKEN),
                await gateway.call(token=OTHER_TOKEN),
                await gateway.call(machine="win-not-allowed"),
                await gateway.call(machine="win-unexposed"),
                await gateway.call(machine="win-missing"),
                await gateway.call(machine="bad name"),
                await gateway.client.post(
                    f"/{MACHINE}/mcp", content=b"x",
                    headers={"Authorization": f"Bearer {rig.tokens[BETA]}", "content-length": "99999999"},
                ),
            ]
            assert [r.status_code for r in refused] == [401, 401, 403, 404, 404, 404, 413]
            return await gateway.count(), await gateway.count("rig-off"), await gateway.count("rig-free")

    assert asyncio.run(go()) == (6, 0, 0)
    assert len(rig.machine.received) == 6
    flagged = [record for record in rig.log() if record.get("measure_window")]
    assert len(flagged) == 6 and {record["machine"] for record in flagged} == {MACHINE}


class _Held(httpx2.AsyncBaseTransport):
    """A box that has the request and keeps the answer (before or after its headers) until released."""

    def __init__(self, *, headers_first: bool) -> None:
        self.headers_first = headers_first
        self.arrived = 0
        self.release = asyncio.Event()

    async def handle_async_request(self, request: httpx2.Request) -> httpx2.Response:
        self.arrived += 1
        if not self.headers_first:
            await self.release.wait()
        return httpx2.Response(200, headers={"content-type": "text/event-stream"}, stream=_HeldBody(self.release))


class _HeldBody(httpx2.AsyncByteStream):
    def __init__(self, release: asyncio.Event) -> None:
        self.release = release

    async def __aiter__(self):
        yield b"data: started\n\n"
        await self.release.wait()
        yield b"data: done\n\n"


@pytest.mark.parametrize("headers_first", [False, True])
def test_a_running_call_counts_for_as_long_as_it_runs_and_one_period_after(rig, headers_first):
    async def go():
        rig.transport = box = _Held(headers_first=headers_first)
        async with rig.running() as gateway:
            rig.clock.pass_time(PERIOD)
            running = asyncio.create_task(gateway.call())
            await _until(lambda: box.arrived == 1)
            counts = [await gateway.count()]
            rig.clock.pass_time(50 * PERIOD)
            counts.append(await gateway.count())  # started long before the period, still running
            assert not running.done() and rig.log() == []
            box.release.set()
            await running
            counts.append(await gateway.count())
            rig.clock.pass_time(PERIOD - 1)
            counts.append(await gateway.count())
            rig.clock.pass_time(2)
            counts.append(await gateway.count())
            return counts

    assert asyncio.run(go()) == [1, 1, 1, 1, 0]


def test_an_open_get_stream_counts_only_when_it_starts(rig):
    """It sits idle on the box for minutes. Counting it would make a quiet box look busy all day."""

    async def go():
        rig.transport = box = _Held(headers_first=True)
        async with rig.running() as gateway:
            rig.clock.pass_time(PERIOD)
            stream = asyncio.create_task(gateway.call(method="GET", body=None))
            await _until(lambda: box.arrived == 1)
            counts = [await gateway.count()]
            rig.clock.pass_time(PERIOD + 1)
            counts.append(await gateway.count())
            box.release.set()
            await stream
            counts.append(await gateway.count())
            return counts

    assert asyncio.run(go()) == [1, 0, 0]


@pytest.mark.parametrize("headers_first", [False, True])
def test_a_cancelled_call_does_not_stay_running_for_ever(rig, headers_first):
    """The fleet server cancels its inner request when its caller leaves or a limit is reached. The
    box had the request, so the flag must be in the access log even when no answer ever came."""
    rig.hold("alpha")

    async def go():
        rig.transport = box = _Held(headers_first=headers_first)
        async with rig.running() as gateway:
            rig.clock.pass_time(PERIOD)
            call = asyncio.create_task(gateway.call())
            await _until(lambda: box.arrived == 1)
            call.cancel()
            await asyncio.gather(call, return_exceptions=True)
            counts = [await gateway.count()]
            rig.clock.pass_time(PERIOD + 1)
            counts.append(await gateway.count())
            return counts

    assert asyncio.run(go()) == [1, 0]
    [record] = rig.log()
    assert (record["measure_window"], record["outcome"]) == ([_flag("foreign", "alpha")], "client_disconnect")


class _Failing(httpx2.AsyncBaseTransport):
    def __init__(self, *errors: Exception) -> None:
        self.errors = list(errors)

    async def handle_async_request(self, request: httpx2.Request) -> httpx2.Response:
        if self.errors:
            raise self.errors.pop(0)
        answered = asyncio.Event()
        answered.set()
        return httpx2.Response(200, stream=_HeldBody(answered))


def test_an_unexpected_error_before_the_headers_is_logged_and_ends_the_call(rig):
    rig.hold("alpha")

    async def go():
        rig.transport = _Failing(RuntimeError("a bug"))
        async with rig.running() as gateway:
            rig.clock.pass_time(PERIOD)
            with pytest.raises(RuntimeError):
                await gateway.call()
            rig.clock.pass_time(PERIOD + 1)
            return await gateway.count()

    assert asyncio.run(go()) == 0
    [record] = rig.log()
    assert (record["measure_window"], record["outcome"]) == ([_flag("foreign", "alpha")], "gateway_error")


@pytest.mark.parametrize(
    ("errors", "status"),
    [
        ([httpx2.ConnectError("refused")], 503),
        ([httpx2.ReadTimeout("slow")], 503),
        ([httpx2.ReadError("stale connection")], 200),  # the one retry
        ([httpx2.ReadError("stale connection"), httpx2.ReadError("again")], 503),
    ],
)
def test_a_retry_or_a_failure_is_one_call_and_does_not_stay_running(rig, caplog, errors, status):
    rig.hold("alpha")

    async def go():
        rig.transport = _Failing(*errors)
        async with rig.running() as gateway:
            rig.clock.pass_time(PERIOD)
            assert (await gateway.call()).status_code == status
            counts = [await gateway.count()]
            rig.clock.pass_time(PERIOD + 1)
            counts.append(await gateway.count())
            return counts

    assert asyncio.run(go()) == [1, 0]
    assert _flags(rig) == [[_flag("foreign", "alpha")]]
    assert len(_window_lines(caplog)) == 1


def test_calls_to_every_address_of_the_box_are_counted_when_the_machine_moves(rig):
    rig.measure.declare("alpha", {BOX: [BOX_IP, "192.0.2.11"]})

    async def go():
        async with rig.running() as gateway:
            rig.clock.pass_time(PERIOD)
            await gateway.call()
            rig.machines({MACHINE: "192.0.2.11", OTHER_MACHINE: OTHER_IP})
            await gateway.call()
            return await gateway.count()

    assert asyncio.run(go()) == 2


def test_a_clock_jump_never_changes_a_count(rig):
    async def go():
        async with rig.running() as gateway:
            rig.clock.pass_time(PERIOD)
            await gateway.call()
            counts = []
            for jump in (+86_400, -172_800, +90_000):
                rig.clock.wall += jump
                counts.append(await gateway.count())
                assert rig.counted()["updated"] == rig.clock.wall
            rig.clock.mono += PERIOD + 1  # the wall clock stands still: the period passes all the same
            counts.append(await gateway.count())
            return counts

    assert asyncio.run(go()) == [1, 1, 1, 0]


def test_a_clock_jump_does_not_bring_the_first_file_forward(rig):
    async def go():
        async with rig.running() as gateway:
            rig.clock.wall += 86_400
            await gateway.write()
            return rig.counter_file.exists()

    assert asyncio.run(go()) is False


def test_the_counter_forgets_old_calls(rig):
    counter = CallCounter(PERIOD, rig.clock.monotonic)
    for i in range(1000):
        counter.touch(f"192.0.2.{i % 200}")
        counter.begin(BOX_IP)()
        rig.clock.pass_time(1)

    assert counter.count([BOX_IP]) <= 2 * (PERIOD + 1)
    assert counter.size() <= 2 * (PERIOD + 1)
    rig.clock.pass_time(PERIOD + 1)
    assert counter.count([BOX_IP]) == 0
    counter.prune()
    assert counter.size() == 0


def test_ending_a_call_twice_ends_it_once(rig):
    counter = CallCounter(PERIOD, rig.clock.monotonic)
    end, _other = counter.begin(BOX_IP), counter.begin(BOX_IP)
    end()
    end()
    rig.clock.pass_time(PERIOD + 1)

    assert counter.count([BOX_IP]) == 1  # the other one is still running


# -- the counter file --------------------------------------------------------------------------


def test_the_file_has_exactly_the_agreed_shape_and_everyone_can_read_it(rig):
    rig.measure.declare("alpha", {BOX: [BOX_IP], "rig-quiet": [OTHER_IP], "rig-unknown": ["192.0.2.99"]})
    old_umask = os.umask(0o077)
    try:

        async def go():
            async with rig.running() as gateway:
                rig.clock.pass_time(PERIOD)
                await gateway.call()
                await gateway.write()
                return rig.counted(), stat.S_IMODE(rig.counter_file.stat().st_mode), sorted(os.listdir(rig.own))

        data, mode, files = asyncio.run(go())
    finally:
        os.umask(old_umask)

    # a box no machine matches is left out: missing = unknown, never 0
    assert data == {"updated": rig.clock.wall, "period_s": PERIOD, "boxes": {BOX: 1, "rig-quiet": 0}}
    assert mode == 0o644
    assert files == [LOCK, "mcp-calls.json"]  # no temp file left
    assert stat.S_IMODE((rig.own / LOCK).stat().st_mode) == 0o600  # no other account can take the lock


def test_the_first_file_waits_for_a_whole_period_and_an_old_one_is_gone_at_the_start(rig):
    """After a restart the old file would still look fresh, and an early one would call a busy box quiet."""
    rig.counter_file.write_text(json.dumps({"updated": rig.clock.wall, "period_s": PERIOD, "boxes": {BOX: 0}}))

    async def go():
        async with rig.running() as gateway:
            seen = [rig.counter_file.exists()]
            rig.clock.pass_time(PERIOD - 1)
            await gateway.write()
            seen.append(rig.counter_file.exists())
            rig.clock.pass_time(1)
            await gateway.write()
            seen.append(rig.counter_file.exists())
            return seen

    assert asyncio.run(go()) == [False, False, True]


def test_an_idle_gateway_keeps_writing(rig):
    async def go():
        async with rig.running(write_s=0.01, refresh_s=0.01) as gateway:
            rig.clock.pass_time(PERIOD)
            await _until(rig.counter_file.exists)
            rig.clock.pass_time(500)
            await _until(lambda: rig.counted()["updated"] == rig.clock.wall)
            assert gateway.measurement is not None
            return rig.counted()["boxes"]

    assert asyncio.run(go()) == {BOX: 0}


def test_a_clean_stop_ends_both_tasks_and_removes_the_file(rig, caplog):
    async def go():
        async with rig.running(write_s=0.01, refresh_s=0.01) as gateway:
            for _ in range(3):  # never over 30 s without a finished read, which would be logged
                rig.clock.pass_time(PERIOD / 3)
                await gateway.measurement.refresh()
            await _until(rig.counter_file.exists)
        left = [task for task in asyncio.all_tasks() if task is not asyncio.current_task()]
        await gateway.measurement.write()  # too late: nothing comes back after the stop
        await asyncio.sleep(0.05)
        return left

    assert asyncio.run(go()) == []
    assert os.listdir(rig.own) == [LOCK]
    assert not [r for r in caplog.records if r.levelno >= logging.WARNING]


class _Stuck:
    """A file call that hangs until ``release``. Then it goes on as if nothing had happened."""

    def __init__(self, real) -> None:
        self.real = real
        self.calls = 0
        self.finished = 0
        self.reached = threading.Event()
        self.release = threading.Event()

    def __call__(self, *args, **kwargs):
        self.calls += 1
        self.reached.set()
        assert self.release.wait(30)
        try:
            return self.real(*args, **kwargs)
        finally:
            self.finished += 1


def test_a_stuck_registry_read_holds_up_neither_the_start_nor_a_call_nor_the_stop(rig, caplog, monkeypatch):
    stuck = _Stuck(measure_module.read_registry)
    monkeypatch.setattr(measure_module, "read_registry", stuck)
    monkeypatch.setattr(measure_module, "STOP_WAIT_S", 0.2)
    rig.hold("alpha")
    started = time.monotonic()

    async def go():
        async with rig.running(ready=False, refresh_s=0.01, write_s=0.01) as gateway:
            await _until(stuck.reached.is_set)
            response = await gateway.call(BETA)
            await gateway.rounds.first_are_over("write")  # the 60 s start with the lock
            rig.clock.pass_time(PERIOD)
            await _until(lambda: "no finished read" in caplog.text)
            await asyncio.sleep(0.1)
            return response.status_code, rig.counter_file.exists(), stuck.calls

    try:
        assert asyncio.run(go()) == (200, False, 1)  # one thread waits: no new one for each round
        assert time.monotonic() - started < 5
    finally:
        stuck.release.set()
    assert caplog.text.count("no finished read") == 1


def test_a_stuck_delete_at_the_start_holds_up_nothing_and_no_counter_is_written(rig, monkeypatch):
    rig.counter_file.write_text("old")
    stuck = _Stuck(CounterFile.take)
    monkeypatch.setattr(CounterFile, "take", lambda self: stuck(self))
    monkeypatch.setattr(measure_module, "STOP_WAIT_S", 0.2)
    started = time.monotonic()

    async def go():
        async with rig.running(ready=False, refresh_s=0.01, write_s=0.01) as gateway:
            await _until(stuck.reached.is_set)
            rig.clock.pass_time(PERIOD)
            status = (await gateway.call(BETA)).status_code
            await asyncio.sleep(0.1)
            return status, rig.counter_file.read_text()

    try:
        assert asyncio.run(go()) == (200, "old")
        assert time.monotonic() - started < 5
    finally:
        stuck.release.set()


def test_no_counter_is_written_before_the_old_one_is_deleted(rig, caplog, monkeypatch):
    rig.counter_file.write_text("old")
    real, broken = os.unlink, [True]

    def unlink(path, *args, **kwargs):  # a disk error on this one file; writing it would work
        if broken and os.fspath(path) == str(rig.counter_file):
            raise OSError(errno.EIO, "Input/output error")
        return real(path, *args, **kwargs)

    monkeypatch.setattr(os, "unlink", unlink)

    async def go():
        async with rig.running() as gateway:
            rig.clock.pass_time(PERIOD)
            for _ in range(3):
                await gateway.write()
            before = rig.counter_file.read_text()
            broken.clear()
            return before, await gateway.count()

    assert asyncio.run(go()) == ("old", 0)
    assert caplog.text.count("the old call counter: cannot be deleted") == 1


@pytest.mark.parametrize("hangs_in", ["the write", "fsync"])
def test_a_write_that_ends_after_the_stop_cannot_bring_the_file_back(rig, monkeypatch, hangs_in):
    target, name = (counter_module, "atomic_write") if hangs_in == "the write" else (os, "fsync")
    stuck = _Stuck(getattr(target, name))
    monkeypatch.setattr(measure_module, "STOP_WAIT_S", 0.2)
    started = time.monotonic()

    async def go():
        async with rig.running(write_s=0.01, refresh_s=0.01):
            rig.clock.pass_time(PERIOD)
            await _until(rig.counter_file.exists)
            monkeypatch.setattr(target, name, stuck)
            await _until(stuck.reached.is_set)

    try:
        asyncio.run(go())
        assert time.monotonic() - started < 5
        assert not rig.counter_file.exists()
        # The thread may still be busy with the file, so the lock stays until this process ends.
        assert CounterFile(rig.counter_file, ProblemLog(logging.getLogger("remoteos.test"))).take() is False
    finally:
        workers = [thread for thread in threading.enumerate() if thread.name == "bounded-file-work"]
        stuck.release.set()
    for worker in workers:  # to its very end: after the hanging call comes the rename that must not happen
        worker.join(10)
        assert not worker.is_alive()
    assert workers and stuck.finished and os.listdir(rig.own) == [LOCK]


def test_a_stuck_final_delete_does_not_hold_up_the_stop(rig, monkeypatch):
    stuck = _Stuck(CounterFile.close)
    monkeypatch.setattr(CounterFile, "close", lambda self, **kwargs: stuck(self, **kwargs))
    monkeypatch.setattr(measure_module, "STOP_WAIT_S", 0.2)
    started = time.monotonic()

    async def go():
        async with rig.running():
            pass

    try:
        asyncio.run(go())
        assert stuck.calls == 1 and time.monotonic() - started < 5
    finally:
        stuck.release.set()


def test_without_the_setting_calls_are_flagged_but_the_counter_is_never_touched(rig, caplog):
    rig.counter_file.write_text("the managed gateway's")
    rig.hold("alpha")

    async def go():
        async with rig.running(write_counter=False, write_s=0.01, refresh_s=0.01) as gateway:
            for _ in range(3):
                rig.clock.pass_time(PERIOD)
                await gateway.write()
            return (await gateway.call(BETA)).status_code

    assert asyncio.run(go()) == 200
    assert _flags(rig) == [[_flag("foreign", "alpha")]]
    assert os.listdir(rig.own) == ["mcp-calls.json"]  # not even a lock file
    assert rig.counter_file.read_text() == "the managed gateway's"
    [line] = [r for r in caplog.records if "no call counter" in r.getMessage()]
    assert line.levelno == logging.WARNING and "--write-counter" in line.getMessage()


def test_the_log_says_at_the_start_that_the_counter_is_on(rig, caplog):
    async def go():
        async with rig.running():
            pass

    asyncio.run(go())
    assert "call counter: on" in caplog.text and "no call counter" not in caplog.text


def test_a_second_process_with_the_setting_never_gets_the_counter_not_even_later(rig, caplog):
    """It would wait for the first one's restart and then write its own zeros."""

    async def go():
        counted, stop = asyncio.Event(), asyncio.Event()

        async def first() -> None:  # a task of its own: it ends while the second one still runs
            async with rig.running() as gateway:
                rig.clock.pass_time(PERIOD)
                await gateway.call(BETA)
                assert await gateway.count() == 1
                counted.set()
                await stop.wait()

        task = asyncio.create_task(first())
        await asyncio.wait_for(counted.wait(), 10)
        content = rig.counter_file.read_text()
        async with rig.running(write_s=0.01, refresh_s=0.01) as second:
            rig.clock.pass_time(PERIOD)
            await second.write()
            kept = rig.counter_file.read_text() == content
            stop.set()
            await task
            for _ in range(3):
                rig.clock.pass_time(PERIOD)
                await second.write()
            later = rig.counter_file.exists()
            managed = CounterFile(rig.counter_file, ProblemLog(logging.getLogger("remoteos.test")))
            assert managed.take() is True  # and it does not hold the lock against the real one
            managed.close(busy=False)
            status = (await second.call(BETA)).status_code
        async with rig.running() as restarted:
            rig.clock.pass_time(PERIOD)
            return kept, later, status, await restarted.count()

    assert asyncio.run(go()) == (True, False, 200, 0)
    [line] = [r for r in caplog.records if "another gateway process" in r.getMessage()]
    assert line.levelno == logging.ERROR


def test_the_sixty_seconds_start_when_the_lock_is_taken(rig):
    """Not at the process's start: until then another process may have handled the calls."""
    away = rig.own.with_name("away")
    rig.own.rename(away)

    async def go():
        async with rig.running() as gateway:
            rig.clock.pass_time(5 * PERIOD)
            await gateway.write()
            away.rename(rig.own)
            seen = []
            for seconds in (0, PERIOD - 1, 1):
                rig.clock.pass_time(seconds)
                await gateway.write()
                seen.append(rig.counter_file.exists())
            return seen

    assert asyncio.run(go()) == [False, False, True]


@pytest.mark.parametrize("change", ["deleted", "replaced"])
def test_a_lock_file_that_is_not_ours_any_more_ends_the_writing(rig, caplog, change):
    """Another process can lock a new file at the same path, and then there would be two writers."""

    async def go():
        async with rig.running() as gateway:
            rig.clock.pass_time(PERIOD)
            assert await gateway.count() == 0
            (rig.own / LOCK).unlink()
            if change == "replaced":
                (rig.own / LOCK).touch()
            rig.counter_file.write_text("the other process's")
            for _ in range(3):
                rig.clock.pass_time(1)
                await gateway.write()
            (rig.own / LOCK).touch()  # whatever appears there later, this process is out
            await gateway.write()

    asyncio.run(go())
    assert rig.counter_file.read_text() == "the other process's"  # also not deleted by the stop
    assert caplog.text.count("its lock file was deleted or replaced") == 1


def test_the_stop_deletes_nothing_when_the_lock_file_was_just_replaced(rig):
    async def go():
        async with rig.running() as gateway:
            rig.clock.pass_time(PERIOD)
            assert await gateway.count() == 0
            (rig.own / LOCK).unlink()
            (rig.own / LOCK).touch()
            rig.counter_file.write_text("the other process's")  # no round of ours has seen this yet

    asyncio.run(go())
    assert rig.counter_file.read_text() == "the other process's"


def test_a_lock_file_replaced_while_it_is_locked_is_not_a_lock(rig, monkeypatch):
    import fcntl

    real = fcntl.flock

    def swapped(fd, how):
        real(fd, how)
        (rig.own / LOCK).unlink()
        (rig.own / LOCK).touch()

    monkeypatch.setattr(fcntl, "flock", swapped)
    rig.counter_file.write_text("the other process's")
    assert CounterFile(rig.counter_file, ProblemLog(logging.getLogger("remoteos.test"))).take() is False
    assert rig.counter_file.read_text() == "the other process's"


def test_a_slow_reads_thirty_seconds_start_when_it_starts(rig, monkeypatch):
    """What it brings is as old as its beginning."""
    real = measure_module.read_registry

    async def go():
        async with rig.running() as gateway:
            rig.clock.pass_time(PERIOD)
            await gateway.write()
            first = rig.counted()["updated"]

            def slow(*args):
                rig.clock.pass_time(31)
                return real(*args)

            monkeypatch.setattr(measure_module, "read_registry", slow)
            await gateway.write()
            return rig.counted()["updated"] - first

    assert asyncio.run(go()) == 0


def test_a_stop_that_cannot_start_its_thread_is_logged_and_ends_cleanly(rig, caplog, monkeypatch):
    async def go():
        async with rig.running() as gateway:
            await gateway.write()

            async def no_thread(*args):
                raise RuntimeError("can't start new thread")

            monkeypatch.setattr(measure_module, "in_daemon_thread", no_thread)

    asyncio.run(go())
    assert "the call counter was not deleted (RuntimeError)" in caplog.text


# -- the cost of a call ------------------------------------------------------------------------


def _lines_run(function) -> int:
    """How many lines of Python *function* runs: the same on every machine, unlike a time."""
    lines = 0

    def trace(frame, event, arg):
        nonlocal lines
        lines += event == "line"
        return trace

    sys.settrace(trace)
    try:
        function()
    finally:
        sys.settrace(None)
    return lines


def test_a_call_costs_the_same_however_many_boxes_are_declared(rig):
    costs = []
    for count in (1, 1000):
        names = [f"rig-{i}" for i in range(count)]
        rig.measure.declare("alpha", {name: [BOX_IP] for name in names})
        for name in (names[0], names[-1]):
            rig.hold("alpha", name)

        async def go():
            async with rig.running() as gateway:
                registry = load_registry(rig.registry)
                measurement = gateway.measurement
                flags, _end = measurement.contact(BETA, registry, f"http://{BOX_IP}:8092/mcp", running=True)
                assert len(flags) == 1
                return _lines_run(
                    lambda: measurement.contact(BETA, registry, f"http://{BOX_IP}:8092/mcp", running=True)
                )

        costs.append(asyncio.run(go()))
    assert costs[0] == costs[1]


def test_a_count_looks_only_at_addresses_with_recorded_calls(rig):
    class Addresses:
        """20,000 addresses would be looked up one by one if they were iterated over."""

        asked = 0

        def __contains__(self, host) -> bool:
            self.asked += 1
            return host == BOX_IP

    addresses, counter = Addresses(), CallCounter(PERIOD, rig.clock.monotonic)
    counter.touch(BOX_IP)
    counter.begin(BOX_IP)
    counter.begin(OTHER_IP)

    assert counter.count(addresses) == 2
    assert addresses.asked == 2


def test_the_counter_stops_after_thirty_seconds_without_a_finished_read(rig, caplog, monkeypatch):
    real = measure_module.read_registry

    async def go():
        async with rig.running(refresh_s=0.01) as gateway:
            rig.clock.pass_time(PERIOD)
            await gateway.write()
            first = rig.counted()["updated"]

            def broken(*args):
                raise RuntimeError("a bug")

            monkeypatch.setattr(measure_module, "read_registry", broken)
            await _until(lambda: "RuntimeError" in caplog.text)
            rig.clock.pass_time(30)
            await gateway.measurement.write()
            at_the_limit = rig.counted()["updated"]
            for _ in range(3):
                rig.clock.pass_time(1)
                await gateway.measurement.write()
            stopped = rig.counted()["updated"]
            monkeypatch.setattr(measure_module, "read_registry", real)
            await gateway.write()
            return [t - first for t in (at_the_limit, stopped, rig.counted()["updated"])]

    assert asyncio.run(go()) == [30, 30, 33]
    assert caplog.text.count("no finished read") == 1


def test_a_missing_registry_is_a_finished_read(rig):
    async def go():
        async with rig.running() as gateway:
            rig.clock.pass_time(PERIOD)
            await gateway.write()
            for path in (rig.measure.root / "alpha").iterdir():
                path.unlink()
            (rig.measure.root / "alpha").rmdir()
            rig.clock.pass_time(PERIOD)
            await gateway.write()
            return rig.counted()

    assert asyncio.run(go()) == {"updated": rig.clock.wall, "period_s": PERIOD, "boxes": {}}


# -- real processes ------------------------------------------------------------------------------


class Served:
    """A real ``remoteos-gateway serve``. *managed* = with the setting of the systemd unit. *patch* is
    code that runs before it starts."""

    def __init__(self, rig: Rig, port: int, patch: str = "", *, managed: bool = True) -> None:
        self.url = f"http://127.0.0.1:{port}/healthz"
        self.log = rig.tmp / f"serve-{time.monotonic_ns()}.log"
        paths = ["--registry", rig.registry, "--machines", rig.keystore, "--manifest", rig.manifest,
                 "--access-log", rig.access_log, "--measure-root", rig.measure.root]
        script = f"import threading\nfrom remoteos.gateway import cli, measure\n{patch}\ncli.main()"
        setting = {"REMOTEOS_GATEWAY_WRITE_COUNTER": "1"} if managed else {}
        with self.log.open("wb") as log:
            self.process = subprocess.Popen(
                [sys.executable, "-c", script, *map(str, paths), "serve", "--host", "127.0.0.1", "--port", str(port)],
                env={**hermetic_child_env(rig.tmp), **setting}, stdout=log, stderr=log,
            )

    def wait_until_it_answers(self) -> None:
        def answers() -> bool:
            assert self.process.poll() is None, self.log.read_text()
            try:
                with urllib.request.urlopen(self.url, timeout=2):
                    return True
            except (urllib.error.URLError, ConnectionError, TimeoutError):
                return False

        _wait(answers, 30)

    def stop(self, how: int = signal.SIGTERM) -> float:
        started = time.monotonic()
        self.process.send_signal(how)
        self.process.wait(timeout=30)
        return time.monotonic() - started


def _wait(condition, seconds: float) -> None:
    deadline = time.monotonic() + seconds
    while not condition():
        assert time.monotonic() < deadline, f"not true within {seconds} s"
        time.sleep(0.05)


@pytest.fixture
def serve(rig):
    started: list[Served] = []

    def start(port: int, patch: str = "", **options) -> Served:
        started.append(Served(rig, port, patch, **options))
        return started[-1]

    yield start
    for served in started:
        if served.process.poll() is None:
            served.process.kill()
        served.process.wait(timeout=10)


def test_only_the_managed_process_ever_touches_the_counter(rig, serve):
    quick = "measure.Measurement.__init__.__kwdefaults__['write_s'] = 0.2"
    rig.counter_file.write_text("old")
    before = serve(free_port(), quick, managed=False)
    before.wait_until_it_answers()
    time.sleep(1)  # five rounds
    assert os.listdir(rig.own) == ["mcp-calls.json"] and "no call counter" in before.log.read_text()

    port = free_port()
    managed = serve(port, quick)
    managed.wait_until_it_answers()
    _wait(lambda: not rig.counter_file.exists(), 10)
    rig.counter_file.write_text("the managed one's")
    failed = serve(port, quick)  # uvicorn runs the start-up before it finds the port taken
    assert failed.process.wait(timeout=30) != 0
    assert "address already in use" in failed.log.read_text()
    after = serve(free_port(), quick, managed=False)
    after.wait_until_it_answers()

    managed.stop(signal.SIGKILL)  # no clean-up at all: the system releases the lock
    time.sleep(1)
    after.stop()
    assert rig.counter_file.read_text() == "the managed one's"  # neither manual one took it

    restarted = serve(port, quick)  # the managed one needs only its first try
    restarted.wait_until_it_answers()
    _wait(lambda: not rig.counter_file.exists(), 10)
    assert "another gateway process" not in restarted.log.read_text()


def test_the_unit_turns_the_counter_on():
    unit = (Path(__file__).parents[1] / "deploy" / "remoteos-gateway.service").read_text(encoding="utf-8")
    assert "\nEnvironment=REMOTEOS_GATEWAY_WRITE_COUNTER=1\n" in unit


@pytest.mark.parametrize("how", [signal.SIGTERM, signal.SIGINT])
@pytest.mark.parametrize("stuck", ["read_registry", "CounterFile.take"])
def test_a_real_process_starts_and_ends_although_file_work_never_returns(rig, serve, stuck, how):
    """Python waits at exit for threads that are no daemons, so this needs a real process. uvicorn ends
    on SIGTERM by the signal itself, which skips that wait. After SIGINT, Python ends normally."""
    gateway = serve(free_port(), f"measure.{stuck} = lambda *args: threading.Event().wait()")
    gateway.wait_until_it_answers()

    assert gateway.stop(how) < 15
    assert "Traceback" not in gateway.log.read_text()


def test_a_caller_that_gives_up_leaves_no_error_in_its_thread(monkeypatch):
    errors: list = []
    monkeypatch.setattr(threading, "excepthook", errors.append)
    stuck = _Stuck(lambda: None)

    async def go():
        task = asyncio.create_task(in_daemon_thread(stuck))
        await _until(stuck.reached.is_set)
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        with pytest.raises(TimeoutError):
            call_within(0.05, stuck)

    asyncio.run(go())
    workers = [thread for thread in threading.enumerate() if thread.name == "bounded-file-work"]
    stuck.release.set()
    for worker in workers:
        worker.join(10)
    assert len(workers) >= 2 and stuck.finished == 2 and errors == []


# -- failures of the counter ---------------------------------------------------------------------


def test_a_failed_write_is_logged_once_never_hurts_a_call_and_recovers(rig, caplog):
    async def go():
        async with rig.running() as gateway:
            rig.clock.pass_time(PERIOD)
            rig.own.chmod(0o500)
            try:
                for _ in range(3):
                    await gateway.write()
                    assert (await gateway.call()).status_code == 200
            finally:
                rig.own.chmod(0o755)
            assert not rig.counter_file.exists()
            return await gateway.count()

    assert asyncio.run(go()) == 3
    assert caplog.text.count("the call counter: cannot be written") == 1


def test_a_counter_task_that_fails_unexpectedly_keeps_going(rig, caplog, monkeypatch):
    real = measure_module.match_boxes
    failures = [RuntimeError("first"), RuntimeError("second")]

    def sometimes(*args):
        if failures:
            raise failures.pop()
        return real(*args)

    monkeypatch.setattr(measure_module, "match_boxes", sometimes)

    async def go():
        async with rig.running(write_s=0.01, refresh_s=0.01):
            rig.clock.pass_time(PERIOD)
            await _until(rig.counter_file.exists)

    asyncio.run(go())
    assert caplog.text.count("RuntimeError") == 1


def test_a_registry_that_vanishes_means_unknown_not_quiet(rig):
    async def go():
        async with rig.running() as gateway:
            rig.clock.pass_time(PERIOD)
            assert await gateway.count() == 0
            (rig.measure.root / "alpha" / "boxes.json").unlink()
            await gateway.measurement.refresh()
            await gateway.measurement.write()
            return rig.counted()

    assert asyncio.run(go())["boxes"] == {}


def test_a_fifo_in_the_registry_does_not_hold_up_the_start_or_a_call(rig):
    os.mkfifo(rig.measure.account("evil") / "boxes.json")
    rig.hold("alpha")

    async def go():
        async with rig.running() as gateway:
            return await gateway.call(BETA)

    assert asyncio.run(asyncio.wait_for(go(), 10)).status_code == 200
    assert _flags(rig) == [[_flag("foreign", "alpha")]]


def test_no_account_of_our_own_writes_no_file(rig, caplog, monkeypatch):
    monkeypatch.setattr(measure_module, "current_account", lambda: None)

    async def go():
        async with rig.running() as gateway:
            rig.clock.pass_time(PERIOD)
            await gateway.write()
            return await gateway.call(BETA)

    assert asyncio.run(go()).status_code == 200
    assert caplog.text.count("the call counter: cannot be written") == 1


# -- the fleet server --------------------------------------------------------------------------


@pytest.mark.parametrize("asked", [MACHINE, "box-hostname"], ids=["name", "alias"])
def test_the_fleet_path_is_flagged_and_counted_once_per_request_the_box_gets(rig, caplog, asked):
    """By an alias (#162) exactly as by the name: it hides nothing from the window or the counter."""
    with RealMachine(MACHINE_KEY_VALUE) as box:
        write_private_json(
            rig.keystore,
            {
                MACHINE: {"url": box.url, "key": MACHINE_KEY_VALUE, "aliases": ["box-hostname"]},
                OTHER_MACHINE: {"url": closed_port_url().replace("127.0.0.1", "localhost"), "key": MACHINE_KEY_VALUE},
            },
        )
        rig.measure.declare("alpha", {BOX: ["127.0.0.1"], "rig-b": ["localhost"]})
        rig.hold("alpha")
        config = LiveConfig(rig.registry, rig.keystore)
        measurement = Measurement(
            config, rig.measure.root, manifest_path=rig.manifest, local_host=HOST, clock=rig.clock,
            refresh_s=3600, write_s=3600, write_counter=True,
        )
        rounds = Rounds(measurement)
        app = create_app(config, AccessLog(rig.access_log), measurement=measurement)

        async def counts():
            await measurement.refresh()
            await measurement.write()
            return rig.counted()["boxes"]

        with LoopbackServer(app) as server:

            async def go():
                await rounds.first_are_over()
                auth = BearerAuth(rig.tokens[BETA])
                async with Client(f"{server.base_url}/fleet/mcp", auth=auth, mode="legacy") as client:
                    rig.clock.pass_time(PERIOD)
                    result = await client.call_tool(
                        "Call", {"machine": asked, "tool": "Echo", "arguments": {"text": SECRET_ARGUMENT}}
                    )
                    after_call, before_list = await counts(), len(rig.log())
                    await client.call_tool("ListMachines")
                    return result.content[0].text, after_call, before_list, await counts()

            text, after_call, before_list, after_list = asyncio.run(go())

    assert text == f"echo: {SECRET_ARGUMENT}"
    records = rig.log()
    to_box = [record for record in records if record["machine"] == MACHINE]
    assert [record["tool"] for record in to_box].count("Echo") == 1
    assert all(record["measure_window"] == [_flag("foreign", "alpha")] for record in to_box)
    # one per request the box got: never one more for the outer /fleet/mcp request
    assert after_call == {BOX: len(to_box), "rig-b": 0}
    outer = [record for record in records if record["machine"] == "fleet"]
    assert all("measure_window" not in r for r in records[:before_list] if r["machine"] == "fleet")
    # ListMachines asks every box's /health itself: one request each, flagged on its own record
    assert after_list == {BOX: len(to_box) + 1, "rig-b": 1}
    flagged = [record for record in outer if record.get("measure_window")]
    assert [(r["tool"], r["measure_window"]) for r in flagged] == [("ListMachines", [_flag("foreign", "alpha")])]
    assert len(_window_lines(caplog)) == len(to_box) + 1
    assert {record["machine"] for record in records} == {MACHINE, "fleet"}
    assert SECRET_ARGUMENT not in caplog.text + rig.access_log.read_text()


# -- the command line --------------------------------------------------------------------------


def _cli(rig, *args):
    paths = ["--registry", rig.registry, "--machines", rig.keystore, "--manifest", rig.manifest,
             "--access-log", rig.access_log, "--measure-root", rig.measure.root]
    return CliRunner().invoke(gateway_cli.main, [*map(str, paths), *args])


def test_the_log_command_shows_the_flag_and_still_reads_old_and_odd_records(rig):
    AccessLog(rig.access_log)  # makes the folder
    old = {"ts": "2026-11-01T00:00:00", "consumer": BETA, "machine": MACHINE, "http_method": "POST",
           "rpc_method": "tools/call", "tool": "Shell", "status": 200, "outcome": "ok", "duration_ms": 1.0}
    records = [
        old,
        {**old, "measure_window": [_flag("foreign", "alpha"), _flag("unmapped", "gamma\x1b[2J")]},
        *({**old, "measure_window": odd} for odd in (None, "x", 5, {}, [], ["x"], [{}], [{"box": ["y"]}])),
    ]
    rig.access_log.write_text("".join(json.dumps(record) + "\n" for record in records))

    result = _cli(rig, "log")

    assert result.exit_code == 0, result.output
    lines = result.output.splitlines()
    assert len(lines) == len(records) and "window" not in lines[0]
    assert "window: foreign rig-a (alpha), unmapped rig-a (gamma" in lines[1]
    assert "\x1b" not in result.output
    assert [r.get("measure_window") for r in rig.log()[:2]] == [None, records[1]["measure_window"]]


def test_serve_uses_the_registry_the_manifest_and_its_own_folder(rig, monkeypatch):
    import uvicorn

    monkeypatch.setenv("REMOTEOS_GATEWAY_LOCAL_HOST", HOST)
    monkeypatch.setenv("REMOTEOS_GATEWAY_WRITE_COUNTER", "1")  # as the systemd unit does
    rig.counter_file.write_text("{}")  # left by an earlier run: gone at the start
    rig.hold("alpha")
    seen = {}

    def run(app, **kwargs):
        async def go():
            measurement = app.state.gateway.measurement
            rounds = Rounds(measurement)
            async with app.router.lifespan_context(app):
                await rounds.first_are_over()
                seen["old file"] = rig.counter_file.exists()
                seen["windows"] = [(w.account, w.box) for w in measurement.registry.windows]
                registry = load_registry(rig.registry)
                seen["accounts"] = {name: measurement.account_of(name, registry) for name in rig.tokens}

        asyncio.run(go())

    monkeypatch.setattr(uvicorn, "run", run)
    result = _cli(rig, "serve", "--host", "127.0.0.1")

    assert result.exit_code == 0, result.output
    assert seen == {
        "old file": False,
        "windows": [("alpha", BOX)],
        "accounts": {ALPHA: "alpha", BETA: "beta", AWAY: None, HAND: None},
    }


def test_sync_and_a_manifest_edit_keep_the_mapping(rig):
    """It is the manifest's own ``account`` and ``host``: nothing new that an edit could drop."""
    from remoteos.gateway.manifest import add_machine, remove_machines, rename_machine

    add_machine(rig.manifest, "proj-alpha", "win-new")
    rename_machine(rig.manifest, "win-new", "win-newer")
    remove_machines(rig.manifest, ["win-newer"])

    projects = load_manifest(rig.manifest).projects
    assert {p.consumer: (p.host, p.account) for p in projects.values()} == {
        ALPHA: (HOST, "alpha"), BETA: (HOST, "beta"), AWAY: ("other-host", "alpha"),
    }


def test_a_gateway_without_the_feature_is_unchanged(gw):
    """``create_app`` without a Measurement (every older test): no flag, no file, no error."""
    response = gw.call("POST", f"/{MACHINE}/mcp", token=TOKEN, json_body=TOOL_CALL)

    assert (response.status_code, response.content) == (200, SSE_BODY)
    assert "measure_window" not in read_access_log(gw.access_log_path)[0]
