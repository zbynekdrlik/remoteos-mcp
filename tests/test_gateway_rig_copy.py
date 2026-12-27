"""A gentle file copy passes while another project holds the box's rig lease (#212): only small ranged
reads, one at a time per box, paced, unless the holder forbids it. The harness is
``test_gateway_rig_lease``'s; the box of the end-to-end tests is a real FastMCP server with the agent's
own FileHash and FileDownload.
"""

from __future__ import annotations

import asyncio
import json
import logging
import secrets
import time

import httpx2
import pytest
import test_gateway_rig_lease
from fastmcp import Client
from fastmcp.client.auth import BearerAuth
from rig_lease_harness import answer, held, holder
from test_gateway_rig_lease import (
    CAMERA,
    REASON,
    RESTREAMER,
    STREAM,
    STRIH,
    logged,
    override,
    rpc,
    shown,
    text_of,
)

from remoteos import cli_call
from remoteos.gateway import rig_lease
from remoteos.gateway.app import summarize_rpc

rig = test_gateway_rig_lease.rig
stack = test_gateway_rig_lease.stack

SECRET_PATH = "/home/a-private-path/recording.mkv"
MIB_16 = 16 * 1024 * 1024
FAST = 1000  # MB/s: no test waits for the pace unless it is about it


def copy(tool: str = "FileDownload", **arguments) -> dict:
    given = {"path": SECRET_PATH, "offset": 0, "length": 1000, **arguments}
    return {**rpc(), "params": {"name": tool, "arguments": given}}


def set_pace(rig, pace: float | None) -> None:
    rig.write_manifest()
    if pace is not None:
        text = rig.manifest.read_text(encoding="utf-8")
        rig.manifest.write_text(text.replace("[rig_lease]\n", f"[rig_lease]\ncopy_mb_per_s = {pace}\n"), "utf-8")


@pytest.fixture
def held_rig(rig):
    set_pace(rig, FAST)
    rig.read(answer(strih_snv=held(holder())))
    return rig


# -- what passes -----------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "tool, length", [("FileDownload", 1), ("FileDownload", 1_000_000), ("FileHash", 1), ("FileHash", MIB_16)]
)
def test_a_small_ranged_read_passes_and_the_log_says_so(held_rig, caplog, tool, length):
    caplog.set_level(logging.DEBUG)
    assert held_rig.passes(body=copy(tool, length=length))
    record = held_rig.log()[-1]
    assert (record["tool"], record["outcome"]) == (tool, "ok")
    assert record["rig_lease"] == {
        "resource": "strih-snv",
        "holder": "zbynekdrlik/camera-box",
        "overridden": False,
        "copy": True,
    }
    assert "a-private-path" not in held_rig.access_log.read_text(encoding="utf-8") + caplog.text


@pytest.mark.parametrize(
    "body",
    [
        copy(length=1_000_001),
        copy("FileHash", length=MIB_16 + 1),
        copy(length=0),
        copy(length=-1),
        copy(length=True),
        copy(length="1000"),
        copy(length=1000.0),
        copy(length=None),
        copy("FileRead"),
        copy("FileUpload"),
        copy("Shell"),
        copy("filedownload"),
        {**rpc(), "params": {"name": "FileHash", "arguments": {"path": SECRET_PATH}}},
        {**rpc(), "params": {"name": "FileHash", "arguments": [1000]}},
        {**rpc(), "params": {"name": "FileHash"}},
        [copy()],
        [copy(), copy()],
    ],
    ids=lambda body: json.dumps(body)[-70:],
)
def test_everything_else_stays_refused(held_rig, body):
    assert not held_rig.passes(body=body)
    assert held_rig.log()[-1]["outcome"] == "refused_rig_lease" and "copy" not in held_rig.log()[-1]["rig_lease"]


def test_a_batch_is_never_a_copy():
    assert summarize_rpc(json.dumps([copy()]).encode()).copy_bytes is None
    assert summarize_rpc(json.dumps(copy()).encode()).copy_bytes == 1000


def test_the_sizes_are_those_of_the_get_and_of_the_agent():
    from remoteos.tools import files

    assert rig_lease.COPY_CALLS == {"FileDownload": cli_call.GET_CHUNK_BYTES, "FileHash": cli_call.GET_BLOCK_BYTES}
    assert files.HASH_RANGE_MAX_BYTES == cli_call.GET_BLOCK_BYTES


def test_any_other_refusal_names_the_copy(held_rig):
    text = text_of(held_rig.call())
    assert "remoteos-call <machine> get" in text and "0.7.0.dev98" in text


# -- who can switch it off --------------------------------------------------------------------------


def test_the_holder_can_forbid_copies(rig, caplog):
    caplog.set_level(logging.INFO)
    rig.read(answer(strih_snv={**held(holder()), "no_copies": True}))
    response = rig.call(body=copy())
    assert rig.box.received == []
    assert "holder also forbids copying" in text_of(response) and "remoteos-call <machine> get" not in text_of(response)
    assert rig.passes(CAMERA, body=copy())  # its own copies go on
    assert "is held by zbynekdrlik/camera-box, no copies" in caplog.text


@pytest.mark.parametrize("value", [False, None, 1, "true", {}])
def test_anything_but_true_forbids_nothing(rig, value):
    rig.read(answer(strih_snv={**held(holder()), "no_copies": value}))
    assert rig.passes(body=copy())


def test_another_boxes_entry_forbids_nothing_here(rig):
    rig.read(answer(strih_snv=held(holder()), stream_snv={**held(holder()), "no_copies": True}))
    assert rig.passes(body=copy()) and not rig.passes(machine=STREAM, body=copy())


def test_a_pace_of_0_lets_no_copy_through(rig):
    set_pace(rig, 0)
    rig.read(answer(strih_snv=held(holder())))
    text = text_of(rig.call(body=copy()))
    assert "switched off" in text and rig.box.received == []


# -- the pace ---------------------------------------------------------------------------------------


def took(rig, *calls: dict) -> float:
    begun = time.monotonic()
    for call in calls:
        assert rig.passes(**call)
    return time.monotonic() - begun


def test_hashed_and_downloaded_bytes_are_paced(rig):
    set_pace(rig, 5)
    rig.read(answer(strih_snv=held(holder())))
    # the pause comes before the NEXT call, so the last one costs nothing: 0.2 + 0.4 s
    calls = [copy(length=1_000_000), copy("FileHash", length=2_000_000), copy(length=1)]
    assert took(rig, *({"body": body} for body in calls)) >= 0.59


def test_nothing_is_paced_without_a_foreign_hold_or_with_a_reason(rig):
    set_pace(rig, 0.1)  # a second call would wait 10 s
    body = copy(length=1_000_000)
    rig.read(answer(strih_snv=held(holder())))
    assert took(rig, *[{"consumer": CAMERA, "body": body}] * 3) < 8
    assert took(rig, *[{"body": body, "headers": override(REASON)}] * 3) < 8
    assert rig.log()[-1]["rig_lease"]["overridden"] is True and "copy" not in rig.log()[-1]["rig_lease"]
    rig.read(answer())
    assert took(rig, *[{"body": body}] * 3) < 8


def test_the_default_pace_is_5(rig):
    rig.read(answer(strih_snv=held(holder())))
    assert took(rig, {"body": copy(length=1_000_000)}, {"body": copy(length=1)}) >= 0.19


def test_a_cancelled_wait_gives_the_turn_on(held_rig):
    async def go():
        end = await held_rig.reader.copy_turn(STRIH, 1)
        waits = [asyncio.create_task(held_rig.reader.copy_turn(STRIH, 1)) for _ in range(2)]
        await asyncio.sleep(0.01)
        waits[0].cancel()
        end()
        end()  # twice does not open the lane for two
        second = await asyncio.wait_for(waits[1], 5)
        third = asyncio.create_task(held_rig.reader.copy_turn(STRIH, 1))
        await asyncio.sleep(0.05)
        assert not third.done()
        second()
        (await asyncio.wait_for(third, 5))()

    asyncio.run(go())


def test_a_wait_cancelled_in_the_pause_gives_the_turn_on(rig):
    set_pace(rig, 1)
    rig.read(answer(strih_snv=held(holder())))

    async def go():
        (await rig.reader.copy_turn(STRIH, 500_000))()
        pausing = asyncio.create_task(rig.reader.copy_turn(STRIH, 1))
        await asyncio.sleep(0.01)  # the lane is free: this one has it and waits for the pace
        assert not pausing.done() and rig.reader._copies[STRIH].lock.locked()
        pausing.cancel()
        (await asyncio.wait_for(rig.reader.copy_turn(STRIH, 1), 5))()

    asyncio.run(go())


def test_a_call_that_never_ends_loses_its_turn(held_rig, monkeypatch, caplog):
    monkeypatch.setattr(rig_lease, "COPY_TURN_S", 0.05)

    async def go():
        late = await held_rig.reader.copy_turn(STRIH, 1)
        next_one = await asyncio.wait_for(held_rig.reader.copy_turn(STRIH, 1), 5)
        late()  # its own late end takes nothing from the next one
        third = asyncio.create_task(held_rig.reader.copy_turn(STRIH, 1))
        await asyncio.sleep(0)
        await asyncio.sleep(0)
        assert not third.done()
        next_one()
        (await asyncio.wait_for(third, 5))()

    asyncio.run(go())
    assert "the next may start" in caplog.text


# -- on real sockets, on both paths -----------------------------------------------------------------


@pytest.fixture
def box(stack, tmp_path):
    """The stack with a machine that has the agent's own two tools. A read at an offset in ``blocked``
    does not end while it is there."""
    from remoteos.tools import files

    stack.running = stack.most = 0
    stack.asked = []
    stack.slow_s = 0.0
    stack.blocked = set()

    async def slowly(tool, *arguments):
        stack.asked.append((tool.__name__, *arguments[1:]))
        stack.running += 1
        stack.most = max(stack.most, stack.running)
        try:
            await asyncio.sleep(stack.slow_s)
            while arguments[1] in stack.blocked:
                await asyncio.sleep(0.01)
            return tool(*arguments)
        finally:
            stack.running -= 1

    @stack.machine.server.tool(name="FileDownload")
    async def download(path: str, offset: int = 0, length: int = 0) -> str:
        return await slowly(files.FileDownload, path, offset, length)

    @stack.machine.server.tool(name="FileHash")
    async def file_hash(path: str, offset: int = 0, length: int = 0) -> str:
        return await slowly(files.FileHash, path, offset, length)

    set_pace(stack, FAST)
    shown(stack, answer(strih_snv=held(holder()), stream_snv=held(holder())))
    stack.file = tmp_path / "recording.bin"
    stack.file.write_bytes(secrets.token_bytes(2_300_000))
    return stack


def client_of(stack, via_fleet: bool, consumer: str = RESTREAMER, machine: str = STRIH) -> cli_call.Machine:
    path = "fleet" if via_fleet else machine
    return cli_call.Machine(
        machine, f"{stack.gateway.base_url}/{path}/mcp", f"Bearer {stack.tokens[consumer]}", via_fleet=via_fleet
    )


@pytest.fixture(params=[False, True], ids=["machine-url", "fleet"])
def via_fleet(request):
    return request.param


@pytest.fixture
def large_replies():
    from remoteos.mcp_sse import allow_large_replies

    allow_large_replies()


def test_a_get_works_while_another_project_holds_the_box(box, tmp_path, via_fleet, large_replies, monkeypatch):
    monkeypatch.setattr(cli_call, "GET_BLOCK_BYTES", 1_500_000)
    back = tmp_path / "back.bin"
    machine = client_of(box, via_fleet)

    assert cli_call.run_get(machine, str(box.file), back, 60.0) == 0

    assert back.read_bytes() == box.file.read_bytes()
    assert logged(box, "FileHash")["rig_lease"]["copy"] is True
    with pytest.raises(cli_call.CallFailed) as refused:
        cli_call.run_tool(machine, "Echo", {"text": "x"}, 60.0)
    assert refused.value.code == 125 and "reserved by" in refused.value.message
    assert box.machine.received == []


def test_a_get_from_an_older_agent_says_what_it_needs(box, tmp_path, via_fleet):
    box.machine.server.local_provider.remove_tool("FileHash")

    @box.machine.server.tool(name="FileHash")
    def old_hash(path: str) -> str:
        raise AssertionError("the whole file must not be read")

    with pytest.raises(cli_call.CallFailed) as refused:
        cli_call.run_get(client_of(box, via_fleet), str(box.file), tmp_path / "back.bin", 60.0)
    assert refused.value.code == 125
    assert "reserved by" in refused.value.message and "0.7.0.dev98" in refused.value.message


async def one_copy(stack, via_fleet: bool, machine: str = STRIH, offset: int = 0):
    url = f"{stack.gateway.base_url}/{'fleet' if via_fleet else machine}/mcp"
    arguments = {"path": str(stack.file), "offset": offset, "length": 10}
    async with Client(url, auth=BearerAuth(stack.tokens[RESTREAMER]), mode="legacy") as client:
        if via_fleet:
            return await client.call_tool_mcp(
                "Call", {"machine": machine, "tool": "FileDownload", "arguments": arguments}
            )
        return await client.call_tool_mcp("FileDownload", arguments)


def test_the_copies_from_one_box_run_one_at_a_time(box):
    box.slow_s = 0.1

    async def go():
        return await asyncio.gather(*(one_copy(box, via_fleet) for via_fleet in (False, True, False, True)))

    assert not any(result.is_error for result in asyncio.run(go()))
    assert len(box.asked) == 4 and box.most == 1


def test_two_boxes_do_not_wait_for_each_other(box):
    box.slow_s = 1.0

    async def go():
        await asyncio.gather(one_copy(box, False, STRIH), one_copy(box, False, STREAM))

    asyncio.run(go())
    assert box.most == 2


async def until_read(stack, offset: int) -> None:
    async with asyncio.timeout(20):
        while offset not in [asked[1] for asked in stack.asked]:
            await asyncio.sleep(0.01)


def raw_copy(stack, via_fleet: bool, offset: int) -> asyncio.Task:
    """One copy call as a single request: cancelling the task closes its connection."""
    body = copy(path=str(stack.file), offset=offset, length=10)
    if via_fleet:
        arguments = {"machine": STRIH, "tool": "FileDownload", "arguments": body["params"]["arguments"]}
        body["params"] = {"name": "Call", "arguments": arguments}
    headers = {
        "Authorization": f"Bearer {stack.tokens[RESTREAMER]}",
        "Accept": "application/json, text/event-stream",
        "MCP-Protocol-Version": "2025-06-18",
    }

    async def go():
        url = f"{stack.gateway.base_url}/{'fleet' if via_fleet else STRIH}/mcp"
        async with httpx2.AsyncClient(trust_env=False, timeout=60) as client:
            await client.post(url, json=body, headers=headers)

    return asyncio.create_task(go())


def test_a_client_that_leaves_while_it_waits_takes_no_turn(box, via_fleet):
    box.blocked.add(1)

    async def go():
        first = asyncio.create_task(one_copy(box, False, offset=1))
        await until_read(box, 1)
        leaving = raw_copy(box, via_fleet, offset=2)
        await asyncio.sleep(1)
        leaving.cancel()
        left = await asyncio.to_thread(logged, box, "FileDownload", outcome="client_disconnect")
        assert left["status"] is None and left["rig_lease"]["copy"] is True
        assert not first.done()
        box.blocked.clear()
        await first
        await one_copy(box, False, offset=3)

    asyncio.run(go())
    assert [asked[1] for asked in box.asked] == [1, 3]  # nothing was read for the one that left


def test_a_client_that_leaves_during_its_call_frees_the_box(box, via_fleet):
    box.blocked.add(1)

    async def go():
        leaving = raw_copy(box, via_fleet, offset=1)
        await until_read(box, 1)
        leaving.cancel()
        try:  # the box itself may still be at the first read
            return await asyncio.wait_for(one_copy(box, False, offset=2), 20)
        finally:
            box.blocked.clear()

    assert not asyncio.run(go()).is_error


def test_a_lease_that_forbids_copies_meanwhile_refuses_the_waiting_one(box):
    box.blocked.add(1)

    async def go():
        first = asyncio.create_task(one_copy(box, False, offset=1))
        await until_read(box, 1)
        second = asyncio.create_task(one_copy(box, False, offset=2))
        await asyncio.sleep(1)
        await asyncio.to_thread(shown, box, answer(strih_snv={**held(holder()), "no_copies": True}))
        box.blocked.clear()
        assert not (await first).is_error  # it was running already
        refused = await second
        assert refused.is_error and "forbids copying" in refused.content[0].text
        await asyncio.to_thread(shown, box, answer(strih_snv=held(holder())))
        assert not (await asyncio.wait_for(one_copy(box, False, offset=3), 20)).is_error  # the turn was given back

    asyncio.run(go())
    assert [asked[1] for asked in box.asked] == [1, 3]


def test_the_log_command_names_a_copy(held_rig):
    from click.testing import CliRunner

    from remoteos.gateway import cli as gateway_cli

    held_rig.call(body=copy())
    result = CliRunner().invoke(gateway_cli.main, ["--access-log", str(held_rig.access_log), "log"])
    assert result.exit_code == 0, result.output
    assert result.output.rstrip().endswith("rig lease: copy, strih-snv held by zbynekdrlik/camera-box")


