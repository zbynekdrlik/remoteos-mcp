"""Client mode (#226): a machine that dev1 cannot dial is reached through its own outgoing link.

Everything is real: the agent's link, the ``enroll-listen`` app under uvicorn, the unix sockets, the
gateway's transport and a FastMCP machine. No test uses the machine's address for a call.
"""

from __future__ import annotations

import asyncio
import json
import os
import shutil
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
from remoteos.gateway.client_transport import client_mounts, client_url, link_id_of, socket_path
from remoteos.gateway.enroll_listen import RateLimiter, create_app
from remoteos.gateway.enroll_queue import EnrollQueue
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


class World:
    def __init__(self, tmp_path) -> None:
        self.key = fresh_secret("client")
        self.store = tmp_path / "machines.json"
        self.save(client_url(LINK_ID))
        self.queue = EnrollQueue(tmp_path / "enroll")
        self.app = create_app(self.queue, machines=self.store, link_limiter=RateLimiter(per_ip=2))
        self.listener = LoopbackServer(self.app)
        self.listener.start()
        self.machine = RealMachine(self.key)
        self.machine.start()
        self.agents: list[Agent] = []

    @property
    def link_url(self) -> str:
        return self.listener.base_url.replace("http", "ws")

    def save(self, url: str | None) -> None:
        write_private_json(self.store, {"win-nb": {"url": url, "key": self.key, "org": "nlmedia"}} if url else {})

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
    world.listener = LoopbackServer(create_app(world.queue, machines=world.store))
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
    listener, machine = LoopbackServer(create_app(fleet.queue, machines=fleet.machines)), RealMachine(fleet.key)
    with listener, machine:
        agent = Agent(listener.base_url.replace("http", "ws"), fleet.key, machine.port)
        try:
            wait_for(socket_path(entry_id).exists, "the waiting box's link")
            result = _accept(fleet, entry_id, "--projects", "camera-box")
            assert result.exit_code == 0, result.output
        finally:
            agent.stop()
            fleet.close()
    assert json.loads(fleet.machines.read_text())["win-predaj3"]["url"] == client_url(entry_id)
    assert fleet.key not in result.output
