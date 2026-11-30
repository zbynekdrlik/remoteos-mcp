"""``remoteos-gateway check`` leaves a box alone while another account holds it (#151).

``check`` contacts every box directly every 10 minutes, so it would disturb a measurement. A held box
gets no ``initialize``, no ``/health`` and no SSH repair. Its record stays as it was and nothing is
announced. Real CLI, real loopback machines, a real registry under ``tmp_path``, the fake
``airuleset.py``. The held machine's url says ``127.0.0.1`` and the free one's says ``localhost``.
"""

from __future__ import annotations

import datetime as dt
import json
import os
import time

import pytest
from click.testing import CliRunner
from fleet_harness import (
    FakeFleetMachine,
    closed_port_url,
    fresh_secret,
    install_fake_remote_tools,
    remote_calls,
    write_private_json,
)
from measure_harness import DECISION, MeasureDir
from test_gateway_check import Check
from test_gateway_drift import OLD_VERSION, soaked
from test_gateway_enroll_accept import _accept, _queue, fleet  # noqa: F401 (fixture)
from test_gateway_owner_notice import NoticeCheck

from remoteos.gateway import check as check_module
from remoteos.gateway import cli as gateway_cli
from remoteos.gateway.check import run_check
from remoteos.gateway.measure_registry import current_account

HELD, FREE = "win-held", "win-free"
BOX = "rig-a"


class World:
    """A held and a free machine, the gateway, a fake GitHub, and the registry."""

    def __init__(self, check: Check, tmp_path, monkeypatch) -> None:
        self.check = check
        self.measure = MeasureDir(tmp_path / "measure")
        monkeypatch.setenv("REMOTEOS_GATEWAY_MEASURE_ROOT", str(self.measure.root))
        self.measure.declare("alpha", {BOX: ["127.0.0.1"], "rig-b": ["localhost"]})
        self.key = fresh_secret("machinekey")
        self.held = FakeFleetMachine(accept_keys=(self.key,), version="1.0.0", admin=True)
        self.free = FakeFleetMachine(accept_keys=(self.key,), version="1.0.0", admin=True)
        self.gateway = FakeFleetMachine(healthz=True)
        self.github = FakeFleetMachine(releases=[])

    def __enter__(self) -> World:
        for server in (self.held, self.free, self.gateway, self.github):
            server.__enter__()
        self.check.releases_url = f"{self.github.base_url}/releases"
        self.store()
        return self

    def __exit__(self, *exc) -> None:
        for server in (self.held, self.free, self.gateway, self.github):
            server.__exit__(*exc)

    def store(self, **fields) -> None:
        self.check.store(
            {
                HELD: {"url": self.held.url, "key": self.key, **fields},
                FREE: {"url": self.free.url.replace("127.0.0.1", "localhost"), "key": self.key},
            }
        )

    def hold(self, account: str = "alpha", seconds: float = 600, **fields) -> None:
        self.measure.window(account, BOX, time.time() + seconds, **fields)

    def release(self, account: str = "alpha") -> None:
        self.hold(account, state="closed")

    def run(self, *, contacted: bool):
        """One run. *contacted* says whether the held machine must have been reached at all."""
        before = (len(self.held.seen_methods), len(self.held.seen_health_authorization), len(self.free.seen_methods))
        result = self.check.run(self.gateway.base_url)
        assert result.exit_code == 0, result.output
        probes = len(self.held.seen_methods) - before[0]
        healths = len(self.held.seen_health_authorization) - before[1]
        assert (probes >= 1, healths == 1) == (contacted, contacted), (probes, healths)
        assert len(self.free.seen_methods) == before[2] + 1  # the other box is always checked
        return result

    def record(self, name: str = HELD) -> dict:
        return self.check.state()["machines"][name]


@pytest.fixture
def world(tmp_path, monkeypatch, caplog):
    caplog.set_level("DEBUG", logger="remoteos")
    with World(Check(tmp_path, monkeypatch), tmp_path, monkeypatch) as made:
        yield made


@pytest.fixture
def notices(tmp_path, monkeypatch):
    """With airuleset's owner notices (one footer item per kind), as on dev1."""
    monkeypatch.setenv("FAKE_NOTIFY_OWNER_NOTICE", "1")
    monkeypatch.setenv("FAKE_NOTIFY_STATUS", "suppressed")
    project = tmp_path / "devel" / "remoteos-mcp"
    (project / ".git").mkdir(parents=True)
    with World(NoticeCheck(tmp_path, monkeypatch, project), tmp_path, monkeypatch) as made:
        yield made


def _without(record: dict, *keys: str) -> dict:
    return {key: value for key, value in record.items() if key not in keys}


def test_a_held_box_is_not_contacted_and_its_record_stays_as_it_was(world, caplog):
    world.run(contacted=True)
    before = world.record()
    world.hold()
    world.held.accept_keys = []  # it would be a 401 now, if anything asked

    for _ in range(2):
        result = world.run(contacted=False)
        assert _without(world.record(), "skipped") == before
        assert world.record()["skipped"] == [{"box": BOX, "account": "alpha"}]

    assert f"skipped (measurement window: {BOX} held by alpha)" in result.output
    assert world.check.state()["checked_at"] > before["last_ok"]  # skipped is not "seen ok"
    assert "skipped" not in world.record(FREE)
    assert world.check.notifications() == []
    assert any(HELD in r.getMessage() and "alpha" in r.getMessage() for r in caplog.records)
    assert DECISION not in caplog.text + result.output + world.check.status.read_text()

    world.release()
    world.run(contacted=True)  # the change is found and announced once the window has ended
    assert world.record()["state"] == "401" and "skipped" not in world.record()
    [body] = world.check.notifications()
    assert HELD in body


def test_a_held_box_is_not_repaired_over_ssh(world, tmp_path, monkeypatch):
    ssh_log = install_fake_remote_tools(tmp_path / "bin", monkeypatch)
    key_file = write_private_json(tmp_path / "box" / "config.json", {"auth_key": world.key})
    recipe = {"ssh": "root@held.example", "key_file": str(key_file)}
    world.store(key=fresh_secret("stalekey"), repair=recipe)
    stored = world.check.keystore.read_text()
    world.hold()

    world.run(contacted=False)
    assert remote_calls(ssh_log) == []
    assert world.check.keystore.read_text() == stored

    world.release()
    world.run(contacted=True)  # the same recipe works once the box is free
    assert len(remote_calls(ssh_log)) == 1
    assert world.record()["state"] == "ok"


@pytest.mark.parametrize("window", ["own", "closed", "expired", "another box"])
def test_the_box_is_checked_when_no_other_account_holds_it(world, window):
    if window == "own":
        world.hold(current_account())
    elif window == "closed":
        world.release()
    elif window == "expired":
        world.hold(seconds=-1)
    else:
        world.measure.window("alpha", "rig-elsewhere", time.time() + 600)

    result = world.run(contacted=True)
    assert "skipped" not in world.record() and "skipped" not in result.output


def test_a_second_accounts_window_counts_even_when_one_is_our_own(world):
    world.hold(current_account())
    world.hold("beta")

    world.run(contacted=False)


def test_without_an_account_name_no_window_is_our_own(world, monkeypatch):
    monkeypatch.setattr(check_module, "current_account", lambda: None)
    world.hold(current_account())

    world.run(contacted=False)


def test_a_never_checked_box_gets_no_invented_state_but_is_named(world):
    world.hold()
    result = world.run(contacted=False)

    assert HELD not in world.check.state()["machines"]
    [line] = [line for line in result.output.splitlines() if line.startswith(f"  {HELD}")]
    assert "never checked" in line and f"{BOX} held by alpha" in line
    assert "1 ok, 0 not ok" in result.output
    listed = CliRunner().invoke(gateway_cli.main, ["--machines", str(world.check.keystore), "machine", "list",
                                                   "--status-file", str(world.check.status)])
    assert listed.exit_code == 0 and HELD in listed.output

    world.release()
    world.run(contacted=True)
    assert world.record()["state"] == "ok" and world.check.notifications() == []


def test_every_box_held_still_checks_the_gateway(tmp_path, monkeypatch):
    check = Check(tmp_path, monkeypatch)
    with World(check, tmp_path, monkeypatch) as world:
        world.hold()
        world.measure.window("alpha", "rig-b", time.time() + 600)
        result = check.run(world.gateway.base_url)

    assert result.exit_code == 0, result.output
    assert (check.state()["gateway"]["state"], check.state()["machines"]) == ("ok", {})
    assert world.held.seen_methods == world.free.seen_methods == []


def test_a_reported_box_stays_reported_while_it_is_skipped(notices):
    notices.held.accept_keys = []
    notices.run(contacted=True)
    assert "fleet-down" in notices.check.u()
    calls, item, before = len(notices.check.calls()), notices.check.u()["fleet-down"], notices.record()
    notices.hold()
    notices.held.accept_keys = [notices.key]  # back, but nobody asks

    for _ in range(2):
        notices.run(contacted=False)

    assert len(notices.check.calls()) == calls  # neither sent again nor cleared
    assert notices.check.u() == {"fleet-down": item}
    assert _without(notices.record(), "skipped") == before

    notices.release()
    notices.run(contacted=True)
    assert notices.check.u() == {}


def test_an_owed_alert_waits_until_the_box_is_checked_again(notices, monkeypatch):
    monkeypatch.setenv("FAKE_RECORD_EXIT", "1")  # airuleset does not take the notice
    notices.held.accept_keys = []
    notices.run(contacted=True)
    assert notices.record()["notified"] is False
    monkeypatch.setenv("FAKE_RECORD_EXIT", "0")
    calls = len(notices.check.calls())
    notices.hold()

    notices.run(contacted=False)
    assert len(notices.check.calls()) == calls and notices.check.u() == {}
    assert notices.record()["notified"] is False

    notices.release()
    notices.run(contacted=True)
    assert HELD in notices.check.u()["fleet-down"] and notices.record()["notified"] is True


def test_an_owed_plain_alert_waits_too(world, monkeypatch):
    monkeypatch.setenv("FAKE_NOTIFY_EXIT", "1")
    world.held.accept_keys = []
    world.held.version, world.held.admin = OLD_VERSION, False
    world.github.releases = soaked()
    world.run(contacted=True)
    monkeypatch.setenv("FAKE_NOTIFY_EXIT", "0")
    before, sent = world.record(), len(world.check.notifications())
    assert (before["notified"], before["drift"]["notified"], before["no_admin"]["notified"]) == (False,) * 3
    world.hold()

    world.run(contacted=False)
    assert len(world.check.notifications()) == sent
    assert _without(world.record(), "skipped") == before

    world.release()
    world.run(contacted=True)
    assert len(world.check.notifications()) == sent + 3


@pytest.mark.parametrize("delivered", [True, False])
def test_version_drift_and_no_admin_stay_as_they_were(notices, monkeypatch, delivered):
    monkeypatch.setenv("FAKE_RECORD_EXIT", "0" if delivered else "1")
    notices.held.version, notices.held.admin = OLD_VERSION, False
    notices.github.releases = soaked()
    notices.run(contacted=True)
    monkeypatch.setenv("FAKE_RECORD_EXIT", "0")
    before, calls, items = notices.record(), len(notices.check.calls()), notices.check.u()
    assert (before["drift"]["notified"], before["no_admin"]["notified"]) == (delivered, delivered)
    assert set(items) == ({"fleet-stale", "fleet-no-admin"} if delivered else set())
    notices.hold()
    notices.held.version, notices.held.admin = "99.0.0", True

    notices.run(contacted=False)

    assert _without(notices.record(), "skipped") == before
    assert len(notices.check.calls()) == calls and notices.check.u() == items


def test_a_sleeping_box_is_not_reported_at_ten_because_it_was_skipped(tmp_path, monkeypatch):
    """``asleep`` is judged by the hour. A skip must not turn "excused at 09:50" into an alert at 10:10."""
    check = Check(tmp_path, monkeypatch)
    measure = MeasureDir(tmp_path / "measure")
    measure.declare("alpha", {BOX: ["127.0.0.1"]})
    check.store({HELD: {"url": closed_port_url(), "key": fresh_secret("k"), "may_sleep": True}})
    sent: list[str] = []

    def run(moment: str):
        at = dt.datetime.fromisoformat(moment)
        measure.window("alpha", BOX, at.timestamp() + 60, state="open" if at.hour == 9 else "closed")
        with FakeFleetMachine(healthz=True) as gateway:
            return run_check(check.keystore, check.status, gateway_url=gateway.base_url, now=lambda: at,
                             notifier=lambda body, *rest: bool(sent.append(body)) or True,
                             measure_root=measure.root).status["machines"][HELD]

    before = run("2026-11-30T08:50:00+00:00")  # 09:50 in Bratislava
    skipped = run("2026-11-30T09:10:00+00:00")  # 10:10
    assert before["asleep"] is True and _without(skipped, "skipped") == before and sent == []
    after = run("2026-11-30T10:10:00+00:00")
    assert "asleep" not in after and len(sent) == 1


def test_a_hand_edited_record_of_a_skipped_box_never_breaks_the_run(world):
    world.run(contacted=True)
    world.hold()
    good = world.check.state()
    for odd in ("x", None, [], {}, {"state": 5}, {"state": "ok", "since": None, "detail": 7, "previous": [],
                                                  "drift": "x", "no_admin": [], "asleep": "x", "last_ok": 3}):
        good["machines"][HELD] = odd
        write_private_json(world.check.status, good)
        world.run(contacted=False)


@pytest.mark.parametrize("registry", ["missing", "unreadable", "a file", "bad files", "a FIFO"])
def test_an_unusable_registry_checks_every_box_as_before_and_logs_it(world, caplog, registry):
    world.hold()
    root = world.measure.root
    if registry == "missing":
        root.rename(root.with_name("elsewhere"))
    elif registry == "unreadable":
        root.chmod(0)
    elif registry == "a file":
        root.rename(root.with_name("elsewhere"))
        root.write_text("x")
    elif registry == "bad files":
        (root / "alpha" / "windows" / f"{BOX}.json").write_text("{")
    else:
        (root / "alpha" / "windows" / f"{BOX}.json").unlink()
        os.mkfifo(root / "alpha" / "windows" / f"{BOX}.json")
    try:
        world.run(contacted=True)
    finally:
        if registry == "unreadable":
            root.chmod(0o755)

    assert "measurement registry" in caplog.text
    assert world.record()["state"] == "ok"


def test_a_fault_while_reading_the_registry_checks_every_box_as_before(world, caplog, monkeypatch):
    def broken(*args):
        raise RuntimeError("boom")

    monkeypatch.setattr(check_module, "read_registry", broken)
    world.hold()

    world.run(contacted=True)
    assert "every box is checked" in caplog.text


def test_a_window_without_a_near_end_cannot_silence_the_watchdog(world, caplog):
    """airuleset opens at most 12 h: a bad file must not switch a box's check off for good."""
    world.hold(seconds=10 * 365 * 86_400)
    world.run(contacted=True)
    assert "alpha" in caplog.text and "24 h" in caplog.text

    world.hold("beta", seconds=12 * 3600)  # airuleset's own longest one
    world.run(contacted=False)
    assert world.record()["skipped"] == [{"box": BOX, "account": "beta"}]


def test_enrolling_a_held_box_does_not_fail_because_check_skipped_it(fleet, tmp_path, monkeypatch):  # noqa: F811
    measure = MeasureDir(tmp_path / "measure")
    monkeypatch.setenv("REMOTEOS_GATEWAY_MEASURE_ROOT", str(measure.root))
    measure.declare("alpha", {BOX: ["127.0.0.1"]})
    measure.window("alpha", BOX, time.time() + 600)
    _queue(fleet)
    with FakeFleetMachine(accept_keys=(fleet.key,), version="0.7.0.dev61", hostname="predaj3") as machine:
        result = _accept(fleet, "predaj3", "--projects", "camera-box", "--url", machine.url)

    assert result.exit_code == 0, result.output
    assert "win-predaj3: check skipped it" in result.output and "alpha" in result.output
    assert "win-predaj3" in json.loads(fleet.machines.read_text())
