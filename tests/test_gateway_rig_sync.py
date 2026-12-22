"""``sync-configs`` with a ``[rig_lease]`` table (#165): a direct project reaches the rig boxes through
the gateway, where the lease is enforced, and every other machine directly as before."""

from __future__ import annotations

import json

import pytest
from fleet_harness import write_private_json
from test_gateway_sync import FLEET, ME, Fleet, _assert_no_secret, _gateway_entry

from remoteos.gateway.registry import Consumer, edit_registry, load_registry, token_sha256

RIG, OTHER = "win-stream-snv", "linux-cam1"
CONSUMER = "remoteos-mcp@dev1"
TABLE = f'[rig_lease]\nurl = "http://lease.test:8890/rig-lease.json"\n\n[rig_lease.machines]\nstream-snv = "{RIG}"\n'


class DirectFleet(Fleet):
    """One direct project that lists a rig box, and a hand-made entry in its config."""

    def __init__(self, tmp_path) -> None:
        super().__init__(tmp_path)
        self.path = self.write_config("remoteos-mcp", '{\n  "mcpServers": {\n    "n8n": {"command": "npx"}\n  }\n}\n')
        self.table(TABLE)

    def table(self, text: str, machines=(OTHER, RIG, "linux-cam2")) -> None:
        project = {"host": "dev1", "account": ME, "config": str(self.path), "mode": "direct"}
        self.write_manifest({"remoteos-mcp": {**project, "machines": list(machines)}})
        self.manifest.write_text(self.manifest.read_text(encoding="utf-8") + "\n" + text, encoding="utf-8")

    def direct(self, name: str) -> dict:
        return {"type": "http", "url": self.urls[name], "headers": {"Authorization": f"Bearer {self.keys[name]}"}}

    def ok(self, *args: str) -> str:
        result = self.run(*args)
        assert result.exit_code == 0, result.output
        _assert_no_secret(result.output, self.secrets())
        return result.output

    def consumer(self) -> Consumer | None:
        return load_registry(self.registry).consumers.get(CONSUMER)

    def recorded(self) -> dict:
        return json.loads((self.cfg / "sync-direct.json").read_text(encoding="utf-8"))["remoteos-mcp"]


@pytest.fixture
def fleet(tmp_path) -> DirectFleet:
    return DirectFleet(tmp_path)


def test_a_direct_project_gets_a_gateway_entry_for_the_rig_box_and_direct_ones_for_the_rest(fleet):
    output = fleet.ok()

    token = fleet.token_of(fleet.path, RIG)
    assert fleet.servers(fleet.path) == {
        "n8n": {"command": "npx"},
        OTHER: fleet.direct(OTHER),
        RIG: _gateway_entry(RIG, token),
        "linux-cam2": fleet.direct("linux-cam2"),
    }
    assert token not in output and token != fleet.keys[RIG]
    assert fleet.consumer() == Consumer(
        sha256=[token_sha256(token)], machines=[RIG], added=fleet.consumer().added, managed_by="sync-configs"
    )
    assert fleet.recorded() == {name: fleet.urls[name] for name in (OTHER, "linux-cam2")}


def test_a_second_run_changes_nothing(fleet):
    fleet.ok()
    before = fleet.path.read_bytes(), fleet.registry.read_bytes(), fleet.path.stat().st_mtime_ns

    output = fleet.ok()

    assert "remoteos-mcp: unchanged" in output and "consumer" not in output
    assert (fleet.path.read_bytes(), fleet.registry.read_bytes(), fleet.path.stat().st_mtime_ns) == before


def test_an_existing_direct_config_changes_only_the_rig_entry(fleet):
    fleet.table("")
    fleet.ok()
    assert fleet.consumer() is None
    old = fleet.path.read_text(encoding="utf-8")

    fleet.table(TABLE)
    dry = fleet.ok("--dry-run")
    assert fleet.path.read_text(encoding="utf-8") == old and fleet.consumer() is None
    assert f"~ {RIG}" in dry and f"consumer {CONSUMER}: new" in dry
    fleet.ok()

    assert fleet.keys[RIG] not in fleet.path.read_text(encoding="utf-8")
    assert fleet.servers(fleet.path)[OTHER] == fleet.direct(OTHER)


def test_without_the_table_the_entries_are_direct_again_and_the_access_is_withdrawn(fleet):
    """Also the way out when the gateway is down: it needs no running gateway."""
    fleet.ok()
    token = fleet.token_of(fleet.path, RIG)
    fleet.table("")
    output = fleet.ok()
    assert fleet.servers(fleet.path)[RIG] == fleet.direct(RIG)
    assert fleet.consumer().machines == []
    # the token left the file, so the way back does need a restart
    assert "left the manifest" not in output and "needs no restart" not in output
    assert "remoteos-mcp reaches no machine through the gateway now" in output

    fleet.table(TABLE)
    fleet.ok()
    assert fleet.consumer().machines == [RIG] and fleet.token_of(fleet.path, RIG) != token


def test_the_token_survives_a_new_rig_box(fleet):
    fleet.ok()
    token = fleet.token_of(fleet.path, RIG)
    fleet.table(TABLE + 'strih-snv = "linux-cam2"\n')
    fleet.ok()
    assert fleet.token_of(fleet.path, RIG) == fleet.token_of(fleet.path, "linux-cam2") == token
    assert fleet.consumer().machines == [RIG, "linux-cam2"]


def test_a_rig_box_that_leaves_the_project_leaves_the_config_and_the_allow_list(fleet):
    fleet.table(TABLE + 'strih-snv = "linux-cam2"\n')
    fleet.ok()
    fleet.table(TABLE + 'strih-snv = "linux-cam2"\n', machines=(OTHER, RIG))
    fleet.ok()
    assert set(fleet.servers(fleet.path)) == {"n8n", OTHER, RIG}
    assert fleet.consumer().machines == [RIG]


def test_a_config_that_fails_never_keeps_more_access_than_the_table_gives(fleet):
    fleet.table(TABLE + 'strih-snv = "linux-cam2"\n')
    fleet.ok()
    fleet.path.write_text("not json", encoding="utf-8")
    fleet.table(TABLE)
    assert fleet.run().exit_code == 1
    assert fleet.consumer().machines == [RIG]


def test_a_hand_made_consumer_of_that_name_is_not_taken_over(fleet):
    digest = token_sha256("somebody-elses")
    with edit_registry(fleet.registry) as registry:
        registry.add_consumer(CONSUMER, digest)
    result = fleet.run()
    assert result.exit_code == 1 and "not managed by sync-configs" in result.output
    assert fleet.consumer().sha256 == [digest]


def test_an_unexposed_rig_box_is_named(fleet):
    with edit_registry(fleet.registry) as registry:
        registry.unexpose(RIG)
        registry.unexpose(OTHER)
    output = fleet.ok()
    assert f"{RIG} is not exposed" in output and f"{OTHER} is not exposed" not in output


def test_a_box_of_the_table_that_no_machine_has_refuses_the_run(fleet):
    """A typing error would leave the box without its protection, silently."""
    before = fleet.path.read_bytes()
    fleet.table(TABLE + 'strih-snv = "linux-typo"\n')
    result = fleet.run()
    assert result.exit_code != 0 and "linux-typo" in result.output and "rig_lease" in result.output
    assert fleet.path.read_bytes() == before


def test_a_second_name_for_a_rig_box_refuses_the_run(fleet):
    """The lease protects the name in the table; the same box under another name would be open."""
    before = fleet.path.read_bytes()
    entries = json.loads(fleet.keystore.read_text(encoding="utf-8"))
    entries["win-old-name"] = {**entries[RIG], "url": entries[RIG]["url"].replace(":8092", ":8093").upper()}
    write_private_json(fleet.keystore, entries)
    result = fleet.run()
    assert result.exit_code != 0 and "win-old-name" in result.output and RIG in result.output
    assert fleet.path.read_bytes() == before
    fleet.table("")
    fleet.ok()  # without the table, two names are nobody's business


def test_a_gateway_project_is_written_as_before(fleet):
    path = fleet.write_config("camera-box", '{\n  "mcpServers": {}\n}\n')
    fleet.write_manifest({"camera-box": fleet.camera_box_project()})
    fleet.ok()
    before = path.read_bytes()
    fleet.manifest.write_text(fleet.manifest.read_text(encoding="utf-8") + TABLE, encoding="utf-8")
    fleet.ok()
    assert path.read_bytes() == before and set(FLEET) > set(fleet.servers(path)) - {"fleet"}
