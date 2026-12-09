"""Further names (aliases) for a machine (#162, owner 2026-12-09: no rename, both names work).

An alias is resolved to the machine's name before the access check and the access log, so it grants
and hides nothing; every name means one machine, whatever command or hand edit comes later. The CLI
is the real one on files under tmp_path; the fleet calls run on the real stack of
``test_gateway_fleet`` (loopback only). The measurement windows and the call counter by alias are in
``test_gateway_measure``, ``remoteos-call`` by alias in ``test_cli_call``.
"""

from __future__ import annotations

import asyncio
import json

import pytest
from click.testing import CliRunner
from fleet_harness import FakeFleetMachine, closed_port_url, fresh_secret
from test_gateway_enroll import Fleet as EnrollFleet
from test_gateway_fleet import BOX, CONSUMER, FORBIDDEN_BOX, Stack, _list
from test_gateway_sync import ME
from test_gateway_sync import Fleet as SyncFleet

from remoteos.gateway import cli as gateway_cli
from remoteos.gateway.fleet import FleetEndpoint
from remoteos.gateway.keystore import KeystoreError, add_alias, load_keystore, remove_alias, set_key
from remoteos.gateway.registry import (
    LiveConfig,
    MachineSourceError,
    edit_registry,
    load_registry,
    parse_keystore,
)

URL = "http://a.lan:8092/mcp"
CAM1, CAM2 = "linux-cam1", "linux-cam2"


@pytest.fixture
def fleet(tmp_path) -> SyncFleet:
    world = SyncFleet(tmp_path)
    path = world.write_config("camera-box", '{\n  "mcpServers": {}\n}\n')
    world.write_manifest(
        {"camera-box": {"host": "dev1", "account": ME, "config": str(path), "machines": [CAM1, CAM2]}}
    )
    return world


@pytest.fixture
def enroll_fleet(tmp_path, monkeypatch):
    world = EnrollFleet(tmp_path, monkeypatch)
    yield world
    world.close()


@pytest.fixture
def stack(tmp_path):
    s = Stack(tmp_path)
    add_alias(s.keystore, BOX, "box-hostname")
    add_alias(s.keystore, FORBIDDEN_BOX, "secret-hostname")
    yield s
    s.stop()


def cli(fleet, *args, input=None):
    paths = ["--registry", fleet.registry, "--machines", fleet.keystore, "--manifest", fleet.manifest]
    return CliRunner().invoke(gateway_cli.main, [*map(str, paths), *map(str, args)], input=input)


def stored(fleet) -> dict:
    return json.loads(fleet.keystore.read_text(encoding="utf-8"))


def refused(fleet, *args, input=None) -> str:
    """The command's output; asserts that it failed cleanly and that no file changed."""
    files = (fleet.keystore, fleet.registry, fleet.manifest)
    before = [path.read_bytes() for path in files]
    result = cli(fleet, *args, input=input)
    assert result.exit_code == 1 and isinstance(result.exception, SystemExit), result.output
    assert [path.read_bytes() for path in files] == before
    return result.output


# -- the key-store field --------------------------------------------------------------------------


def test_a_key_store_without_aliases_loads_and_is_written_as_before():
    entry = {"url": URL, "key": "k1", "org": "nlmedia"}
    entries = parse_keystore({"linux-a": entry})
    assert entries["linux-a"].aliases == ()
    assert entries["linux-a"].to_json() == entry


@pytest.mark.parametrize("bad", ["name", {"a": 1}, None, [1], [["a"]], ["bad name"], ["a\n"], ["fleet"], [""]])
def test_bad_aliases_are_refused_without_repeating_the_value(bad):
    with pytest.raises(MachineSourceError) as caught:
        parse_keystore({"linux-a": {"url": URL, "key": "k1", "aliases": bad}})
    assert str(caught.value) == "key store: machine 'linux-a' 'aliases' must be a list of valid machine names"


@pytest.mark.parametrize(
    "first, second",
    [(["linux-b"], []), (["linux-a"], []), (["x", "x"], []), (["x"], ["x"])],
    ids=["another machine's name", "its own name", "twice", "another machine's alias"],
)
def test_a_hand_edit_that_gives_one_name_two_meanings_is_refused(first, second):
    with pytest.raises(MachineSourceError, match="alias"):
        parse_keystore(
            {
                "linux-a": {"url": URL, "key": "k1", "aliases": first},
                "linux-b": {"url": URL, "key": "k2", "aliases": second},
            }
        )


def test_the_running_gateway_keeps_its_last_good_copy_of_such_a_hand_edit(fleet):
    add_alias(fleet.keystore, CAM1, "cam-hostname")
    config = LiveConfig(fleet.registry, fleet.keystore)
    data = stored(fleet)
    data[CAM1]["aliases"] = [CAM2]
    fleet.keystore.write_text(json.dumps(data), encoding="utf-8")
    assert config.canonical_name(CAM2) == CAM2
    assert config.canonical_name("cam-hostname") == CAM1


# -- machine add-alias / remove-alias / list --------------------------------------------------------


def test_add_list_and_remove_an_alias(fleet):
    before = stored(fleet)
    added = cli(fleet, "machine", "add-alias", CAM1, "cam-hostname")
    assert added.exit_code == 0 and f"{CAM1}: alias cam-hostname added" in added.output
    assert stored(fleet) == {**before, CAM1: {**before[CAM1], "aliases": ["cam-hostname"]}}
    signature = fleet.keystore.stat().st_mtime_ns, fleet.keystore.stat().st_ino
    again = cli(fleet, "machine", "add-alias", CAM1, "cam-hostname")
    assert again.exit_code == 0 and "already has the alias" in again.output
    assert (fleet.keystore.stat().st_mtime_ns, fleet.keystore.stat().st_ino) == signature  # no reload for a no-op

    listed = cli(fleet, "machine", "list", "--status-file", fleet.tmp / "none.json").output
    lines = {line.split()[0]: line for line in listed.splitlines() if line.startswith("  ")}
    assert lines[CAM1].endswith("  aliases: cam-hostname") and "aliases" not in lines[CAM2]

    removed = cli(fleet, "machine", "remove-alias", CAM1, "cam-hostname")
    assert removed.exit_code == 0 and f"{CAM1}: alias cam-hostname removed" in removed.output
    assert stored(fleet) == before
    for secret in fleet.secrets():
        assert secret not in added.output + again.output + listed + removed.output


def test_add_and_remove_refuse_what_is_not_a_free_name(fleet):
    add_alias(fleet.keystore, CAM1, "cam-hostname")
    for name, alias, reason in (
        (CAM1, "bad name", "invalid alias"),
        (CAM1, "fleet", "invalid alias"),
        (CAM1, CAM2, "is a machine's name"),
        (CAM1, CAM1, "is a machine's name"),
        (CAM2, "cam-hostname", f"is an alias of machine '{CAM1}'"),
        ("linux-nope", "free-name", "not in the key store"),
        ("cam-hostname", "free-name", f"is an alias of machine '{CAM1}'"),
    ):
        assert reason in refused(fleet, "machine", "add-alias", name, alias)
    assert "is not an alias of" in refused(fleet, "machine", "remove-alias", CAM2, "cam-hostname")
    assert "not in the key store" in refused(fleet, "machine", "remove-alias", "linux-nope", "cam-hostname")


def test_an_alias_is_no_name_for_an_allow_list_or_the_exposure(fleet):
    add_alias(fleet.keystore, CAM1, "cam-hostname")
    assert "not in the machine source" in refused(fleet, "allow", "david3@subdev", "cam-hostname")
    assert "not in the machine source" in refused(fleet, "expose", "cam-hostname")


def test_deny_and_unexpose_by_alias_fail_and_name_the_machine(fleet):
    """They would leave the machine reachable while exit 0 says that it is cut off."""
    add_alias(fleet.keystore, "win-stream-snv", "stream-hostname")
    for command in (("deny", "david3@subdev"), ("unexpose",)):
        output = refused(fleet, *command, "stream-hostname")
        assert "still reachable" in output and f"`remoteos-gateway {' '.join(command)} win-stream-snv`" in output


def test_deny_and_unexpose_still_remove_a_leftover_of_that_name_and_need_no_key_store(fleet):
    add_alias(fleet.keystore, CAM1, "old-name")
    with edit_registry(fleet.registry) as registry:
        registry.exposed.append("old-name")
        registry.consumers["david3@subdev"].machines.append("old-name")
    for command in (("deny", "david3@subdev"), ("unexpose",)):
        result = cli(fleet, *command, "old-name")
        assert result.exit_code == 0 and "still reachable" in result.output
    assert "old-name" not in fleet.registry.read_text(encoding="utf-8")

    fleet.keystore.write_text("{broken", encoding="utf-8")
    assert cli(fleet, "deny", "david3@subdev", "win-stream-snv").exit_code == 0
    assert cli(fleet, "unexpose", "win-stream-snv").exit_code == 0
    registry = load_registry(fleet.registry)
    assert "win-stream-snv" not in registry.exposed + registry.consumers["david3@subdev"].machines


# -- every other command keeps the aliases, and none takes an alias as a machine's name --------------


def test_every_command_that_rewrites_an_entry_keeps_its_aliases(fleet):
    add_alias(fleet.keystore, CAM1, "cam-hostname")
    new_key, imported = fresh_secret("k"), fresh_secret("k")
    with FakeFleetMachine(accept_keys=(new_key, imported)) as box:
        source = fleet.tmp / "old.mcp.json"
        entry = {"type": "http", "url": box.url, "headers": {"Authorization": f"Bearer {imported}"}}
        source.write_text(json.dumps({"mcpServers": {CAM1: entry}}), encoding="utf-8")
        for command, stdin in (
            (("set-key", CAM1, "--url", box.url), new_key),
            (("set-org", "slovnormal", CAM1), None),
            (("set-sleep", CAM1, "on"), None),
            (("repair-recipe", CAM1, "--ssh", "root@cam1.lan"), None),
        ):
            result = cli(fleet, "machine", *command, input=stdin)
            assert result.exit_code == 0, result.output
            assert stored(fleet)[CAM1]["aliases"] == ["cam-hostname"], command
        box.accept_keys = {imported}
        result = cli(fleet, "machine", "import", "--from", source)
        assert result.exit_code == 0, result.output
    assert stored(fleet)[CAM1]["key"] == imported
    assert stored(fleet)[CAM1]["aliases"] == ["cam-hostname"]


def test_set_key_refuses_an_alias_before_the_key_is_sent_anywhere(fleet):
    add_alias(fleet.keystore, CAM1, "linux-cam-x")
    key = fresh_secret("k")
    with FakeFleetMachine(accept_keys=(key,)) as box:
        args = ("machine", "set-key", "linux-cam-x", "--url", box.url, "--org", "nlmedia")
        output = refused(fleet, *args, input=key)
        assert box.seen_authorization == []
    assert f"is an alias of machine '{CAM1}'" in output and key not in output


def test_an_alias_added_while_set_key_probes_still_wins(fleet):
    """The last guard, under the key store's lock: the early check saw a free name."""

    def probe(url, authorization):
        add_alias(fleet.keystore, CAM1, "linux-new")
        return gateway_probe_result()

    with pytest.raises(MachineSourceError, match="nothing changed"):
        set_key(fleet.keystore, "linux-new", "k1", url=URL, org="nlmedia", probe=probe)
    entries = load_keystore(fleet.keystore)
    assert "linux-new" not in entries and entries[CAM1].aliases == ("linux-new",)


def gateway_probe_result():
    from remoteos.gateway.probe import STATE_OK, ProbeResult

    return ProbeResult(STATE_OK, 200, "HTTP 200")


def test_import_skips_a_name_that_is_an_alias_and_never_probes_it(fleet):
    add_alias(fleet.keystore, CAM1, "linux-cam-x")
    key = fresh_secret("k")
    with FakeFleetMachine(accept_keys=(key,)) as box:
        entry = {"type": "http", "url": box.url, "headers": {"Authorization": f"Bearer {key}"}}
        source = fleet.tmp / "old.mcp.json"
        source.write_text(json.dumps({"mcpServers": {"linux-cam-x": entry}}), encoding="utf-8")
        output = refused(fleet, "machine", "import", "--from", source)  # nothing else to import
        assert f"linux-cam-x is an alias of {CAM1} in the key store — skipped" in output
        source.write_text(json.dumps({"mcpServers": {"linux-cam-x": entry, "linux-new": entry}}), encoding="utf-8")
        result = cli(fleet, "machine", "import", "--from", source)
        assert result.exit_code == 0, result.output
        assert len(box.seen_authorization) == 1  # linux-new only
    assert "linux-cam-x" not in stored(fleet) and "linux-new" in stored(fleet)


def test_rename_keeps_the_aliases_and_refuses_a_new_name_that_is_an_alias(fleet):
    add_alias(fleet.keystore, CAM1, "linux-own")
    add_alias(fleet.keystore, CAM2, "linux-other")
    for taken in ("linux-own", "linux-other"):
        for dry in ((), ("--dry-run",)):
            output = refused(fleet, "machine", "rename", CAM1, taken, "--local-host", "dev1", *dry)
            assert "is an alias of machine" in output
    result = cli(fleet, "machine", "rename", CAM1, "linux-fresh", "--local-host", "dev1")
    assert result.exit_code == 0, result.output
    assert CAM1 not in stored(fleet) and stored(fleet)["linux-fresh"]["aliases"] == ["linux-own"]


def test_remove_frees_the_aliases(fleet):
    add_alias(fleet.keystore, CAM1, "cam-hostname")
    result = cli(fleet, "machine", "remove", CAM1, "--local-host", "dev1")
    assert result.exit_code == 0, result.output
    assert "cam-hostname" not in fleet.keystore.read_text(encoding="utf-8")
    assert add_alias(fleet.keystore, CAM2, "cam-hostname")


def test_enroll_refuses_an_alias_before_any_box_is_touched_and_replace_keeps_the_aliases(enroll_fleet):
    world = enroll_fleet
    add_alias(world.machines, "linux-cam2", "win-new-pc")
    with FakeFleetMachine(accept_keys=(world.key,), version="0.7.0.dev50") as machine:
        world.post(machine.url)
        result = world.enroll("--projects", "camera-box", "--url", machine.url)
        assert result.exit_code == 1 and "is an alias of machine 'linux-cam2'" in result.output
        assert world.calls() == [] and machine.seen_authorization == []

        remove_alias(world.machines, "linux-cam2", "win-new-pc")
        assert world.enroll("--projects", "camera-box", "--url", machine.url).exit_code == 0
        add_alias(world.machines, "win-new-pc", "shop-hostname")
        world.post(machine.url)
        result = world.enroll("--projects", "camera-box", "--url", machine.url, "--replace")
        assert result.exit_code == 0, result.output
    assert load_keystore(world.machines)["win-new-pc"].aliases == ("shop-hostname",)


def test_add_alias_needs_a_valid_name_also_as_a_function(fleet):
    with pytest.raises(KeystoreError, match="invalid alias"):
        add_alias(fleet.keystore, CAM1, "../evil\nname")


# -- the fleet server -------------------------------------------------------------------------------


def ask(stack, *calls: tuple[str, dict]) -> list:
    async def go():
        async with stack.client() as client:
            return [await client.call_tool_mcp(tool, arguments) for tool, arguments in calls]

    return asyncio.run(go())


def echo(machine: str) -> tuple[str, dict]:
    return "Call", {"machine": machine, "tool": "Echo", "arguments": {"text": "ahoj"}}


def test_call_and_machine_tools_take_an_alias_and_the_log_holds_the_machine_s_name(stack):
    called, tools = ask(stack, echo("box-hostname"), ("MachineTools", {"machine": "box-hostname"}))
    assert called.content[0].text == "echo: ahoj"
    assert {t["name"] for t in tools.structured_content["result"]} == {"Echo", "Snap", "Blob", "Boom"}
    assert {record["machine"] for record in stack.log()} == {BOX, "fleet"}
    assert "box-hostname" not in stack.access_log.read_text(encoding="utf-8")


def test_list_machines_shows_the_aliases_of_the_allowed_machines_only(stack):
    async def go():
        async with stack.client() as client:
            return await _list(client)

    listed = asyncio.run(go())
    assert {name: row["aliases"] for name, row in listed.items()} == {BOX: ["box-hostname"]}


@pytest.mark.parametrize("tool", ["Call", "MachineTools"])
def test_a_forbidden_machine_s_alias_answers_exactly_like_an_unknown_name(stack, tool):
    extra = {"tool": "Echo"} if tool == "Call" else {}
    alias, unknown = ask(
        stack, (tool, {"machine": "secret-hostname", **extra}), (tool, {"machine": "no-such-name", **extra})
    )
    as_text = [json.dumps(reply.model_dump(mode="json")) for reply in (alias, unknown)]
    assert alias.is_error and FORBIDDEN_BOX not in as_text[0]
    assert as_text[0].replace("secret-hostname", "X") == as_text[1].replace("no-such-name", "X")
    assert stack.machine.received == []
    denied = [(r["machine"], r["status"], r["tool"]) for r in stack.log() if r["outcome"] == "denied_not_allowed"]
    assert denied == [(FORBIDDEN_BOX, 403, tool), ("no-such-name", 403, tool)]


def test_a_leftover_allow_list_entry_with_the_alias_s_name_grants_nothing(stack):
    """A name left in the registry after a hand removal, later given to another machine as an alias."""
    with edit_registry(stack.registry) as registry:
        registry.exposed.append("secret-hostname")
        registry.consumers[CONSUMER].machines.append("secret-hostname")
    (reply,) = ask(stack, echo("secret-hostname"))
    assert reply.is_error and "not allowed" in reply.content[0].text
    assert stack.machine.received == []

    async def go():
        async with stack.client() as client:
            return await _list(client)

    assert set(asyncio.run(go())) == {BOX}


def test_the_kill_switch_and_a_lost_permission_stop_the_alias_too(stack):
    async def go():
        async with stack.client() as client:
            async def call():
                return await client.call_tool_mcp(*echo("box-hostname"))

            first = await call()
            with edit_registry(stack.registry) as registry:
                registry.unexpose(BOX)
            unexposed = await call()
            with edit_registry(stack.registry) as registry:
                registry.expose(BOX)
                registry.deny(CONSUMER, BOX)
            return first, unexposed, await call()

    first, unexposed, denied = asyncio.run(go())
    assert not first.is_error
    assert unexposed.content[0].text == "Machine 'box-hostname' is not available"
    assert denied.content[0].text == "Machine 'box-hostname' is not allowed for this token"
    assert len(stack.machine.received) == 1
    assert load_registry(stack.registry).consumers[CONSUMER].machines == []


def test_access_lost_after_the_admission_is_refused_by_the_name_the_caller_gave(stack, monkeypatch):
    admit = FleetEndpoint._admit

    def admit_then_deny(self, machine, tool):
        admitted = admit(self, machine, tool)
        with edit_registry(stack.registry) as registry:
            registry.deny(CONSUMER, BOX)
        return admitted

    monkeypatch.setattr(FleetEndpoint, "_admit", admit_then_deny)
    (reply,) = ask(stack, echo("box-hostname"))
    assert reply.is_error and reply.content[0].text == "Machine 'box-hostname' is not allowed for this token"
    assert stack.machine.received == []


def test_an_alias_added_moved_and_removed_is_live_in_a_running_session(stack):
    async def go():
        async with stack.client() as client:
            async def call():
                return (await client.call_tool_mcp(*echo("late-name"))).is_error

            states = [await call()]
            add_alias(stack.keystore, BOX, "late-name")
            states.append(await call())
            remove_alias(stack.keystore, BOX, "late-name")
            add_alias(stack.keystore, FORBIDDEN_BOX, "late-name")
            return [*states, await call()]

    assert asyncio.run(go()) == [True, False, True]


def test_an_unreachable_machine_s_error_starts_with_the_name_the_caller_gave(stack):
    """``remoteos-call`` tells a gateway refusal (126) from a tool error (125) by that start."""
    stack.add_machine("linux-down", closed_port_url(), "k1")
    add_alias(stack.keystore, "linux-down", "down-hostname")
    (reply,) = ask(stack, echo("down-hostname"))
    assert reply.is_error and reply.content[0].text.startswith("Machine 'down-hostname'")


def test_the_machine_path_takes_no_alias(stack):
    import httpx2

    body = {"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}}
    reply = httpx2.post(
        f"{stack.gateway.base_url}/box-hostname/mcp", json=body, headers={"Authorization": f"Bearer {stack.token}"}
    )
    assert reply.status_code == 403
