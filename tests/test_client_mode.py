"""Client mode (#226): a machine that dev1 cannot dial is reached through its own outgoing link.

Everything is real: the agent's link, the ``enroll-listen`` app under uvicorn, the unix sockets, the
gateway's transport and a FastMCP machine. No test uses the machine's address for a call.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import shutil
import socket
import stat
import subprocess
import sys
import tempfile
import threading
import time

import httpx2
import pytest
from fleet_harness import LoopbackServer, RealMachine, free_port, fresh_secret, hermetic_child_env, write_private_json
from test_gateway_enroll import Fleet
from test_gateway_enroll_accept import _accept, _queue
from websockets.exceptions import ConnectionClosedOK, InvalidStatus
from websockets.sync.client import connect

from remoteos import client_link
from remoteos.client_link import ClientLink, configured_url, local_target, url_ok
from remoteos.client_proof import CONTROL_PATH, DATA_PATH, OPEN_HEADER, PROOF_HEADER, client_proof
from remoteos.gateway import client_listen
from remoteos.gateway.accesslog import AccessLog
from remoteos.gateway.app import create_app as create_gateway
from remoteos.gateway.cli_enroll_queue import _not_a_refused_link
from remoteos.gateway.client_transport import (
    clear_dead_sockets,
    client_dir,
    client_mounts,
    client_url,
    link_id_of,
    socket_path,
)
from remoteos.gateway.enroll import parse_registration
from remoteos.gateway.enroll_listen import RATE_LINKS, WEBSOCKET_OPTIONS, RateLimiter, create_app
from remoteos.gateway.enroll_queue import EnrollQueue
from remoteos.gateway.registry import LiveConfig, token_sha256
from remoteos.gateway.unreachable import describe

LINK_ID = "0a1b2c3d"


def wait_for(condition, what: str, seconds: float = 15.0) -> None:
    deadline = time.monotonic() + seconds
    while not condition():
        assert time.monotonic() < deadline, f"timed out: {what}"
        time.sleep(0.02)


@pytest.fixture(autouse=True)
def _short_socket_folder(monkeypatch):
    """A unix socket's path has at most 107 characters, and pytest's own folders can be longer."""
    folder = tempfile.mkdtemp(prefix="cl-", dir="/tmp")
    monkeypatch.setenv("REMOTEOS_GATEWAY_CLIENT_DIR", folder)
    yield
    shutil.rmtree(folder)


class Agent:
    """The agent's link in its own thread, as the server runs it; ``stop`` is a machine switched off."""

    def __init__(self, url: str, key: str, port: int) -> None:
        self._loop = asyncio.new_event_loop()
        self._link = ClientLink(url, key, ("127.0.0.1", port), first_delay=0.05)
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()

    def _run(self) -> None:
        self._task = self._loop.create_task(self._link.run())
        try:
            self._loop.run_until_complete(self._task)
        except asyncio.CancelledError:
            pass

    def stop(self) -> None:
        self._loop.call_soon_threadsafe(self._task.cancel)
        self._thread.join(timeout=10)


def _listener(app) -> LoopbackServer:
    """The app under uvicorn with the WebSocket options of ``enroll-listen``."""
    server = LoopbackServer(app)
    for name, value in WEBSOCKET_OPTIONS.items():
        setattr(server._server.config, name, value)
    return server


class World:
    def __init__(self, tmp_path) -> None:
        self.key = fresh_secret("client")
        self.store = tmp_path / "machines.json"
        self.save(client_url(LINK_ID))
        self.queue = EnrollQueue(tmp_path / "enroll")
        self.app = create_app(self.queue, machines=self.store, link_limiter=RateLimiter(per_ip=2))
        self.listener = _listener(self.app)
        self.listener.start()
        self.machine = RealMachine(self.key)
        self.machine.start()
        self.agents: list[Agent] = []
        self.folder = client_dir()

    @property
    def link_url(self) -> str:
        return self.listener.base_url.replace("http", "ws")

    def save(self, url: str | None) -> None:
        write_private_json(self.store, {"win-nb": {"url": url, "key": self.key, "org": "nlmedia"}} if url else {})

    def wait_in_queue(self) -> str:
        raw = {"hostname": "fakebox", "ips": [], "port": 8092, "version": "0.7.0.dev61", "os": "windows",
               "account": "user", "auth_key": self.key}
        return self.queue.add(parse_registration(json.dumps(raw).encode()), "203.0.113.7")[0].id

    def agent(self) -> Agent:
        agent = Agent(self.link_url, self.key, self.machine.port)
        self.agents.append(agent)
        return agent

    def linked(self) -> Agent:
        agent = self.agent()
        wait_for(socket_path(LINK_ID).exists, "the link")
        return agent

    def close(self) -> None:
        for agent in self.agents:
            agent.stop()
        self.listener.stop(force=True)
        self.machine.stop(force=True)


@pytest.fixture
def world(tmp_path):
    w = World(tmp_path)
    yield w
    w.close()


def call(tool: str, key: str, **arguments) -> httpx2.Response:
    async def go() -> httpx2.Response:
        async with httpx2.AsyncClient(timeout=30, trust_env=False, mounts=client_mounts()) as client:
            return await client.post(
                client_url(LINK_ID),
                headers={"authorization": f"Bearer {key}", "accept": "application/json, text/event-stream"},
                json={"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                      "params": {"name": tool, "arguments": arguments}},
            )

    return asyncio.run(go())


def refused_status(url: str, headers: dict[str, str]) -> int:
    with pytest.raises(InvalidStatus) as caught:
        connect(url, additional_headers=headers, proxy=None).close()
    return caught.value.response.status_code


# -- the road ------------------------------------------------------------------------------------


def test_a_tool_call_runs_through_the_machines_own_link(world):
    world.linked()
    reply = call("Echo", world.key, text="ahoj")
    assert reply.status_code == 200 and "echo: ahoj" in reply.text
    assert world.machine.received == [{"text": "ahoj"}]


def test_the_link_alone_gives_no_access(world):
    world.linked()
    assert call("Echo", fresh_secret("other"), text="x").status_code == 401
    assert world.machine.received == []


def test_a_large_reply_arrives_whole(world):
    world.linked()
    assert call("Blob", world.key, size=3_000_000).text.count("x") >= 3_000_000


def test_parallel_calls_do_not_mix(world):
    world.linked()
    replies: dict[int, str] = {}
    threads = [
        threading.Thread(target=lambda n=n: replies.update({n: call("Echo", world.key, text=f"n{n}-").text}))
        for n in range(12)
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert len(replies) == 12 and all(f"echo: n{n}-" in text for n, text in replies.items())


def test_the_gateway_never_runs_a_call_twice(world, tmp_path, monkeypatch):
    """The machine ran the call and the way back broke: on a reused connection the gateway would repeat it."""
    cut = threading.Event()
    real_join = client_link._join

    class Cut:
        def __init__(self, reader):
            self._reader = reader

        async def read(self, size: int) -> bytes:
            chunk = await self._reader.read(size)
            if cut.is_set():  # the reply is lost, but only after the tool ran
                while len(world.machine.received) < 2:
                    await asyncio.sleep(0.01)
                return b""
            return chunk

    monkeypatch.setattr(client_link, "_join", lambda data, reader, writer: real_join(data, Cut(reader), writer))
    world.linked()
    token = fresh_secret("consumer")
    registry = tmp_path / "registry.json"
    write_private_json(registry, {"exposed": ["win-nb"], "consumers": {
        "tester": {"sha256": [token_sha256(token)], "machines": ["win-nb"], "added": "2026-12-29"}}})
    gateway = create_gateway(LiveConfig(registry, world.store), AccessLog(tmp_path / "access.log"))

    async def go() -> list[int]:
        async with httpx2.AsyncClient(transport=httpx2.ASGITransport(app=gateway), base_url="http://gateway") as client:
            async def echo(text: str) -> int:
                return (await client.post("/win-nb/mcp", headers={
                    "authorization": f"Bearer {token}", "accept": "application/json, text/event-stream"}, json={
                    "jsonrpc": "2.0", "id": 1, "method": "tools/call",
                    "params": {"name": "Echo", "arguments": {"text": text}}})).status_code

            first = await echo("first")
            cut.set()
            return [first, await echo("second")]

    first, second = asyncio.run(go())
    assert first == 200 and second >= 500
    assert world.machine.received == [{"text": "first"}, {"text": "second"}]


def test_a_slow_consumer_does_not_break_a_transfer(world, monkeypatch):
    """Far longer without a pong than the agent's ping interval: the data itself holds the pong back."""
    monkeypatch.setattr(client_link, "_PING_S", 0.2)
    world.linked()

    async def go() -> int:
        async with httpx2.AsyncClient(timeout=30, trust_env=False, mounts=client_mounts()) as client:
            async with client.stream("POST", client_url(LINK_ID), headers={
                "authorization": f"Bearer {world.key}", "accept": "application/json, text/event-stream"}, json={
                "jsonrpc": "2.0", "id": 1, "method": "tools/call",
                "params": {"name": "Blob", "arguments": {"size": 24_000_000}}}) as reply:
                size = 0
                async for chunk in reply.aiter_bytes():
                    if not size:
                        await asyncio.sleep(3)
                    size += len(chunk)
                return size

    assert asyncio.run(go()) >= 24_000_000
    assert WEBSOCKET_OPTIONS["ws_ping_interval"] is None  # uvicorn's deadline would do the same after 40 s


def test_only_the_gateways_account_can_open_the_socket(world):
    world.linked()
    path = socket_path(LINK_ID)
    assert stat.S_IMODE(path.parent.stat().st_mode) == 0o700
    wait_for(lambda: stat.S_IMODE(path.stat().st_mode) == 0o600, "the socket's mode")


# -- coming and going ----------------------------------------------------------------------------


def _offline_text() -> str:
    async def go() -> str:
        async with httpx2.AsyncClient(trust_env=False, mounts=client_mounts()) as client:
            with pytest.raises(httpx2.ConnectError) as caught:
                await client.get(client_url(LINK_ID))
            return describe("win-nb", client_url(LINK_ID), caught.value, None)

    return asyncio.run(go())


def test_a_machine_that_is_not_linked_is_offline(world):
    assert "[offline]" in _offline_text()


def test_a_socket_left_by_a_dead_listener_is_offline_too(world):
    world.linked()
    path = socket_path(LINK_ID)
    kept = path.with_suffix(".kept")
    os.link(path, kept)
    world.agents.pop().stop()
    wait_for(lambda: not path.exists(), "the socket is gone")
    kept.rename(path)
    assert "[offline]" in _offline_text()


def test_the_link_comes_back_after_the_listener_restarts(world):
    world.linked()
    port = world.listener.port
    world.listener.stop(force=True)
    world.listener = _listener(create_app(world.queue, machines=world.store))
    world.listener.port = world.listener._server.config.port = port
    world.listener.start()
    wait_for(socket_path(LINK_ID).exists, "the link again")
    assert "echo: znova" in call("Echo", world.key, text="znova").text


def test_the_newest_link_of_a_machine_wins(world):
    with connect(world.link_url + CONTROL_PATH, additional_headers={PROOF_HEADER: client_proof(world.key)},
                 proxy=None) as old:  # an old link that would never answer
        wait_for(socket_path(LINK_ID).exists, "the old link")
        world.agent()
        with pytest.raises(ConnectionClosedOK):
            old.recv(timeout=10)
        wait_for(socket_path(LINK_ID).exists, "the new link")
        assert "echo: novy" in call("Echo", world.key, text="novy").text


def test_a_machine_whose_own_server_is_gone_fails_at_once(world):
    world.linked()
    world.machine.stop(force=True)
    started = time.monotonic()
    with pytest.raises(httpx2.RequestError):
        call("Echo", world.key, text="x")
    assert time.monotonic() - started < 5


def test_one_failed_connection_keeps_the_link(world, monkeypatch):
    world.linked()
    monkeypatch.setattr(client_link, "DATA_PATH", "/nowhere")
    started = time.monotonic()
    with pytest.raises(httpx2.RequestError):
        call("Echo", world.key, text="x")
    assert time.monotonic() - started < 5  # the agent said so, nobody waited for ANSWER_S
    monkeypatch.undo()
    monkeypatch.setenv("REMOTEOS_GATEWAY_CLIENT_DIR", str(world.folder))
    assert "echo: y" in call("Echo", world.key, text="y").text


def test_a_silent_machine_loses_its_link_and_a_quiet_one_does_not(world, monkeypatch):
    monkeypatch.setattr(client_listen, "SILENT_S", 1.0)
    monkeypatch.setattr(client_link, "ALIVE_S", 0.2)
    world.linked()
    first = socket_path(LINK_ID).stat().st_ino
    time.sleep(2)
    assert socket_path(LINK_ID).stat().st_ino == first
    world.agents.pop().stop()
    with connect(world.link_url + CONTROL_PATH, additional_headers={PROOF_HEADER: client_proof(world.key)},
                 proxy=None) as dead:
        wait_for(socket_path(LINK_ID).exists, "the link of a machine that then says nothing")
        with pytest.raises(ConnectionClosedOK):
            dead.recv(timeout=10)
    assert not socket_path(LINK_ID).exists()


def test_a_call_whose_connection_died_silently_ends(world, monkeypatch):
    """A notebook that changed its network: the link is new, and nobody ever closes the old connection."""
    monkeypatch.setattr(client_listen, "SILENT_S", 1.0)
    monkeypatch.setattr(client_link, "ALIVE_S", 0.2)

    async def dead(data, reader, writer):
        await asyncio.sleep(60)

    monkeypatch.setattr(client_link, "_join", dead)
    world.linked()
    started = time.monotonic()
    with pytest.raises(httpx2.RequestError):
        call("Echo", world.key, text="x")
    assert time.monotonic() - started < 10
    assert socket_path(LINK_ID).exists()


def test_a_long_silent_tool_is_not_cut(world, monkeypatch):
    monkeypatch.setattr(client_listen, "SILENT_S", 1.0)
    monkeypatch.setattr(client_link, "ALIVE_S", 0.2)

    @world.machine.server.tool(name="Slow")
    async def slow() -> str:
        """Says nothing for three times the limit."""
        await asyncio.sleep(3)
        return "slow done"

    world.linked()
    assert "slow done" in call("Slow", world.key).text


def test_an_unreadable_key_store_is_read_once(world, monkeypatch):
    world.store.write_text("{broken")
    reads = []
    real = client_listen.load_keystore
    monkeypatch.setattr(client_listen, "load_keystore", lambda *a, **k: reads.append(1) or real(*a, **k))
    for _ in range(10):
        assert refused_status(world.link_url + CONTROL_PATH, {PROOF_HEADER: client_proof(world.key)}) == 503
    assert len(reads) <= 2


def test_uvicorns_lines_about_a_refused_link_are_dropped():
    def kept(message: str) -> bool:
        return _not_a_refused_link(logging.LogRecord("uvicorn.error", logging.INFO, "", 0, message, (), None))

    assert not kept("connection rejected (%d %s)")
    assert not kept("ASGI callable returned without completing handshake.")
    assert kept("Application startup complete.")


def test_a_rejected_registration_loses_its_link(world, monkeypatch):
    monkeypatch.setattr(client_link, "ALIVE_S", 0.1)
    world.save(None)
    entry = world.wait_in_queue()
    world.agent()
    wait_for(socket_path(entry).exists, "the waiting box's link")
    world.queue.remove(entry)
    wait_for(lambda: not socket_path(entry).exists(), "the rejected box is unlinked")


def test_a_killed_listeners_socket_is_cleared_and_a_live_one_stays(world):
    world.linked()
    dead = socket_path("deadbeef")
    with socket.socket(socket.AF_UNIX) as server:
        server.bind(str(dead))
    clear_dead_sockets()
    assert not dead.exists() and socket_path(LINK_ID).exists()


def test_a_machine_removed_from_the_key_store_is_cut_off(world):
    world.linked()
    world.save(None)
    with pytest.raises(httpx2.RequestError):
        call("Echo", world.key, text="x")
    wait_for(lambda: not socket_path(LINK_ID).exists(), "the link is ended")
    assert world.machine.received == []


# -- who may link --------------------------------------------------------------------------------


def test_an_unknown_key_is_refused_and_then_limited(world):
    headers = {PROOF_HEADER: client_proof(fresh_secret("stranger"))}
    assert [refused_status(world.link_url + CONTROL_PATH, headers) for _ in range(3)] == [401, 401, 429]
    world.linked()  # the limit is for strangers: a real machine at the same address still gets in


def test_strangers_do_not_make_dev1_read_its_files_again(world, monkeypatch):
    reads = []
    real = client_listen.load_keystore
    monkeypatch.setattr(client_listen, "load_keystore", lambda *a, **k: reads.append(1) or real(*a, **k))
    for _ in range(20):
        refused_status(world.link_url + CONTROL_PATH, {PROOF_HEADER: client_proof(fresh_secret("stranger"))})
    assert len(reads) <= 2  # two only when a minute began in between


def test_one_machine_cannot_link_without_end(tmp_path):
    seen = RateLimiter(per_ip=RATE_LINKS)
    assert [seen.allow(LINK_ID) for _ in range(RATE_LINKS + 1)].count(False) == 1


def test_the_key_itself_is_no_proof(world):
    assert refused_status(world.link_url + CONTROL_PATH, {PROOF_HEADER: world.key}) == 401


def test_a_machine_with_an_ordinary_address_is_not_needed(world):
    world.save("http://10.77.8.31:8092/mcp")
    assert refused_status(world.link_url + CONTROL_PATH, {PROOF_HEADER: client_proof(world.key)}) == 409


def test_a_data_connection_nobody_asked_for_is_refused(world):
    world.linked()
    headers = {PROOF_HEADER: client_proof(world.key), OPEN_HEADER: "0" * 32}
    assert refused_status(world.link_url + DATA_PATH, headers) == 404


def test_an_unreadable_key_store_refuses_without_ending_the_listener(world):
    world.store.write_text("{broken")
    headers = {PROOF_HEADER: client_proof(world.key)}
    assert refused_status(world.link_url + CONTROL_PATH, headers) == 503
    world.save(client_url(LINK_ID))
    world.linked()


# -- the agent's side ----------------------------------------------------------------------------


@pytest.mark.parametrize("url", ["wss://enroll.example", "wss://enroll.example:8443/", "ws://127.0.0.1:1"])
def test_good_client_urls(url):
    assert url_ok(url)


@pytest.mark.parametrize("url", ["ws://enroll.example", "https://enroll.example", "wss://", "wss://a@enroll.example",
                                 "wss://enroll.example/x", "wss://enroll.example?x=1", "wss://enroll.example:x"])
def test_bad_client_urls(url):
    assert not url_ok(url)


def test_client_mode_is_on_only_when_it_is_configured(tmp_path, monkeypatch):
    monkeypatch.delenv(client_link.ENV_URL, raising=False)
    assert configured_url([tmp_path]) is None
    (tmp_path / "client-url").write_text("\ufeffwss://enroll.example/\r\n", encoding="utf-8")
    assert configured_url([tmp_path / "missing", tmp_path]) == "wss://enroll.example"
    (tmp_path / "client-url").write_text("http://enroll.example")
    assert configured_url([tmp_path]) is None


def test_only_linux_reads_the_etc_folder(tmp_path, monkeypatch):
    monkeypatch.delenv(client_link.ENV_URL, raising=False)
    monkeypatch.setattr(client_link.Path, "home", lambda: tmp_path)
    monkeypatch.setattr(client_link.sys, "platform", "win32")
    read = []
    real = client_link.Path.read_text
    monkeypatch.setattr(client_link.Path, "read_text", lambda self, **k: read.append(self) or real(self, **k))
    assert configured_url() is None
    assert read == [tmp_path / ".remoteos-mcp" / "client-url"]


def test_a_fault_at_the_start_never_reaches_the_server(monkeypatch):
    def broken(*args):
        raise RuntimeError("no certificate store")

    monkeypatch.setenv(client_link.ENV_URL, "wss://enroll.example")
    monkeypatch.setattr(client_link.truststore, "SSLContext", broken)
    assert client_link.start(fresh_secret("k"), "0.0.0.0", 8092, tls=False) is None


def test_a_dead_ipv6_route_does_not_hold_ipv4_back():
    link = ClientLink("wss://enroll.example", fresh_secret("k"), ("127.0.0.1", 1))
    assert link._connect(CONTROL_PATH, {}, ping_timeout=None).create_connection_kwargs["happy_eyeballs_delay"] == 0.25


def test_the_agent_joins_only_its_own_server():
    assert local_target("0.0.0.0", 8092) == ("127.0.0.1", 8092)
    assert local_target("::", 8092) == ("::1", 8092)
    assert local_target("10.0.0.5", 8092) == ("10.0.0.5", 8092)


@pytest.mark.parametrize("url", ["http://10.77.8.31:8092/mcp", "http://nothex!!.client.invalid/mcp",
                                 "http://0a1b2c3d.client.invalid.example/mcp"])
def test_other_addresses_have_no_link(url):
    assert link_id_of(url) is None


def test_the_real_agent_links_itself(world, tmp_path):
    port = free_port()
    env = hermetic_child_env(tmp_path / "home")
    env.update(REMOTEOS_CLIENT_URL=world.link_url, REMOTEOS_AUTH_KEY=world.key)
    child = subprocess.Popen(
        [sys.executable, "-m", "remoteos", "--port", str(port), "--tools", "Ping"], env=env,
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )
    try:
        wait_for(socket_path(LINK_ID).exists, "the real agent's link", 60)
        assert '"id":1' in call("Ping", world.key, host="127.0.0.1").text.replace(" ", "")
    finally:
        child.terminate()
        child.wait(timeout=15)


# -- enroll and sync -----------------------------------------------------------------------------


def test_a_box_that_dev1_cannot_reach_is_accepted_through_its_link(tmp_path, monkeypatch):
    fleet = Fleet(tmp_path, monkeypatch)
    fleet.queue = EnrollQueue(tmp_path / "enroll")
    entry_id = _queue(fleet, hostname="fakebox", ips=[])
    listener, machine = _listener(create_app(fleet.queue, machines=fleet.machines)), RealMachine(fleet.key)
    with listener, machine:
        agent = Agent(listener.base_url.replace("http", "ws"), fleet.key, machine.port)
        try:
            wait_for(socket_path(entry_id).exists, "the waiting box's link")
            by_name = _accept(fleet, "fakebox", "--projects", "camera-box")  # anyone can post a hostname
            assert by_name.exit_code == 1 and entry_id in by_name.output
            assert not json.loads(fleet.machines.read_text()).get("win-predaj3")
            result = _accept(fleet, entry_id, "--projects", "camera-box")
            assert result.exit_code == 0, result.output
            # The README line once more on this machine: a new registration, the same key and link
            again = _queue(fleet, hostname="fakebox", ips=[])
            repeated = _accept(fleet, again, "--projects", "camera-box", "--replace")
            assert repeated.exit_code == 0, repeated.output
        finally:
            agent.stop()
            fleet.close()
    assert json.loads(fleet.machines.read_text())["win-predaj3"]["url"] == client_url(entry_id)
    assert fleet.key not in result.output
