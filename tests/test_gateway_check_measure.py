"""``remoteos-gateway check`` leaves a box alone in ANY open measurement window (#151).

``check`` is a standing job that contacts every box directly every 10 minutes, so it would disturb
any measurement, also one of its own account. A held box gets no ``initialize``, no ``/health`` and no
SSH repair. Its record stays as it was, and a skip announces nothing. The one exception: after 24 hours
without a real check the owner is told once, still without contacting the box.

Real CLI, real loopback machines, a real registry under ``tmp_path``, the fake ``airuleset.py``. The
held machine's url says ``127.0.0.1`` and the free one's says ``localhost``.
"""

from __future__ import annotations

import datetime as dt
import json
import os
import re
import subprocess
import sys
import threading
import time

import pytest
from click.testing import CliRunner
from fleet_harness import (
    FakeFleetMachine,
    closed_port_url,
    fresh_secret,
    hermetic_child_env,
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
OWN = current_account()
ANY_ACCOUNT = pytest.mark.parametrize("account", ["alpha", OWN])
LONGEST = 12 * 3600 + 300  # airuleset's own limit plus a few minutes


class World:
    """A held and a free machine, the gateway, a fake GitHub, and the registry. ``now`` is the time
    for ``check`` and for the windows. Every run moves it on by a minute."""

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
        self.now = dt.datetime.now(dt.timezone.utc)
        monkeypatch.setattr(check_module, "utc_now", lambda: self.now)

    def __enter__(self) -> World:
        for server in (self.held, self.free, self.gateway, self.github):
            server.__enter__()
        self.check.releases_url = f"{self.github.base_url}/releases"
        self.store()
        return self

    def __exit__(self, *exc) -> None:
        for server in (self.held, self.free, self.gateway, self.github):
            server.__exit__(*exc)

    def store(self, *, free: dict | None = None, **fields) -> None:
        self.check.store(
            {
                HELD: {"url": self.held.url, "key": self.key, **fields},
                FREE: {"url": self.free.url.replace("127.0.0.1", "localhost"), "key": self.key, **(free or {})},
            }
        )

    def hold(self, account: str = "alpha", seconds: float = 3600, **fields) -> None:
        self.measure.window(account, BOX, self.now.timestamp() + seconds, **fields)

    def pass_hours(self, hours: float) -> None:
        self.now += dt.timedelta(hours=hours)

    def release(self, account: str = "alpha") -> None:
        self.hold(account, state="closed")

    def run(self, *, contacted: bool):
        """One run. *contacted* says whether the held machine must have been reached at all."""
        self.now += dt.timedelta(minutes=1)
        before = (len(self.held.seen_methods), len(self.held.seen_health_authorization), len(self.free.seen_methods))
        result = self.check.run(self.gateway.base_url)
        assert result.exit_code == 0, result.output
        probes = len(self.held.seen_methods) - before[0]
        healths = len(self.held.seen_health_authorization) - before[1]
        assert (probes >= 1, healths == 1) == (contacted, contacted), (probes, healths)
        assert len(self.free.seen_methods) > before[2]  # the other box is always checked
        return result

    def run_until_reported(self) -> None:
        """A box that is not ok is worth a report after 30 minutes (#189)."""
        self.run(contacted=True)
        self.pass_hours(0.5)
        self.run(contacted=True)

    def record(self, name: str = HELD) -> dict:
        return self.check.state()["machines"][name]

    def skipped_since(self) -> dict:
        return self.check.state()["skipped_since"]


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


@ANY_ACCOUNT
def test_a_held_box_is_not_contacted_and_its_record_stays_as_it_was(world, caplog, account):
    world.run(contacted=True)
    before = world.record()
    world.hold(account)
    world.held.accept_keys = []  # it would be a 401 now, if anything asked

    for _ in range(2):
        result = world.run(contacted=False)
        assert _without(world.record(), "skipped") == before
        assert world.record()["skipped"] == [{"box": BOX, "account": account}]

    assert f"skipped (measurement window: {BOX} held by {account})" in result.output
    assert "1 ok, 0 not ok, 1 skipped" in result.output  # an old "ok" is not counted as ok
    assert world.check.state()["checked_at"] > before["last_ok"]  # skipped is not "seen ok"
    assert "skipped" not in world.record(FREE)
    assert world.check.notifications() == []
    assert any(HELD in r.getMessage() and account in r.getMessage() for r in caplog.records)
    assert DECISION not in caplog.text + result.output + world.check.status.read_text()

    world.release(account)
    world.run(contacted=True)  # the change is found and announced once the window has ended
    assert world.record()["state"] == "401" and "skipped" not in world.record()
    [body] = world.check.notifications()
    assert HELD in body


@ANY_ACCOUNT
def test_a_held_box_is_not_repaired_over_ssh(world, tmp_path, monkeypatch, account):
    ssh_log = install_fake_remote_tools(tmp_path / "bin", monkeypatch)
    key_file = write_private_json(tmp_path / "box" / "config.json", {"auth_key": world.key})
    recipe = {"ssh": "root@held.example", "key_file": str(key_file)}
    world.store(key=fresh_secret("stalekey"), repair=recipe)
    stored = world.check.keystore.read_text()
    world.hold(account)

    world.run(contacted=False)
    assert remote_calls(ssh_log) == []
    assert world.check.keystore.read_text() == stored

    world.release(account)
    world.run(contacted=True)  # the same recipe works once the box is free
    assert len(remote_calls(ssh_log)) == 1
    assert world.record()["state"] == "ok"


@pytest.mark.parametrize(
    ("ssh_host", "window", "repaired"),
    [
        ("127.0.0.1", True, False),  # the held box's address
        (BOX.upper(), True, False),  # its name
        ("some-alias", True, False),  # no declared box: it may be another name of the held one
        ("localhost", True, True),  # the machine's own address, which nobody holds
        ("rig-b", True, True),  # a declared box that nobody holds
        ("some-alias", False, True),
        ("127.0.0.1", False, True),
    ],
)
def test_a_repair_never_goes_to_a_held_box(world, tmp_path, monkeypatch, ssh_host, window, repaired):
    """Nobody holds the machine, but its recipe logs in to another host (a jump box, an alias)."""
    ssh_log = install_fake_remote_tools(tmp_path / "bin", monkeypatch)
    key_file = write_private_json(tmp_path / "box" / "config.json", {"auth_key": world.key})
    recipe = {"ssh": f"root@{ssh_host}", "key_file": str(key_file)}
    world.store(free={"key": fresh_secret("stalekey"), "repair": recipe})
    if window:
        world.hold()

    world.run(contacted=not window)

    assert len(remote_calls(ssh_log)) == (1 if repaired else 0)
    assert world.record(FREE)["state"] == ("ok" if repaired else "401")
    assert ("repair skipped: measurement window" in world.record(FREE)["detail"]) is not repaired


def test_a_repair_at_the_machines_own_address_needs_no_declared_box(world, tmp_path, monkeypatch):
    ssh_log = install_fake_remote_tools(tmp_path / "bin", monkeypatch)
    key_file = write_private_json(tmp_path / "box" / "config.json", {"auth_key": world.key})
    world.store(free={"key": fresh_secret("stalekey"),
                      "repair": {"ssh": "root@localhost", "key_file": str(key_file)}})
    world.measure.declare("alpha", {BOX: ["127.0.0.1"]})  # nobody declares localhost
    world.hold()

    world.run(contacted=False)
    assert len(remote_calls(ssh_log)) == 1 and world.record(FREE)["state"] == "ok"


@pytest.mark.parametrize("window", ["closed", "expired", "another box"])
def test_the_box_is_checked_when_nobody_holds_it(world, window):
    if window == "closed":
        world.release()
    elif window == "expired":
        world.hold(seconds=-1)
    else:
        world.measure.window("alpha", "rig-elsewhere", world.now.timestamp() + 600)

    result = world.run(contacted=True)
    assert "skipped" not in world.record() and "skipped" not in result.output
    assert "skipped_since" not in world.check.state()


def test_every_account_that_holds_the_box_is_named(world):
    world.run(contacted=True)
    world.hold("beta")
    world.hold(OWN)

    world.run(contacted=False)
    assert [hold["account"] for hold in world.record()["skipped"]] == sorted(["beta", OWN])


def test_the_company_of_a_skipped_machine_is_todays(world):
    world.store(org="nlmedia")
    world.run(contacted=True)
    world.hold()
    for org in ("slovnormal", None):
        world.store(**({"org": org} if org else {}))
        world.run(contacted=False)
        assert world.record().get("org") == org


def test_a_never_checked_box_gets_no_invented_state_but_is_named(world):
    world.hold()
    result = world.run(contacted=False)

    assert HELD not in world.check.state()["machines"]
    [line] = [line for line in result.output.splitlines() if line.startswith(f"  {HELD}")]
    assert "never checked" in line and f"{BOX} held by alpha" in line
    assert "1 ok, 0 not ok, 1 skipped" in result.output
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
        world.measure.window("alpha", "rig-b", world.now.timestamp() + 600)
        result = check.run(world.gateway.base_url)

    assert result.exit_code == 0, result.output
    assert (check.state()["gateway"]["state"], check.state()["machines"]) == ("ok", {})
    assert world.held.seen_methods == world.free.seen_methods == []


def test_a_reported_box_stays_reported_while_it_is_skipped(notices):
    notices.held.accept_keys = []
    notices.run_until_reported()
    assert notices.check.told_boxes() == [HELD] and len(notices.check.told()) == 1
    before = notices.record()
    notices.hold()
    notices.held.accept_keys = [notices.key]  # back, but nobody asks

    for _ in range(2):
        notices.run(contacted=False)

    assert notices.check.told_boxes() == [HELD]  # neither told again nor forgotten
    assert _without(notices.record(), "skipped") == before

    notices.release()
    notices.run(contacted=True)
    assert notices.check.told_boxes() == [] and notices.check.tries() == 1 and notices.check.calls() == []


def test_an_owed_alert_waits_until_the_box_is_checked_again(notices, monkeypatch):
    monkeypatch.setenv("FAKE_PEER_EXIT", "1")  # no live session takes the report
    notices.held.accept_keys = []
    notices.run_until_reported()
    assert notices.record()["notified"] is False and notices.check.tries() == 1
    monkeypatch.setenv("FAKE_PEER_EXIT", "0")
    notices.hold()

    notices.run(contacted=False)
    assert notices.check.tries() == 1 and notices.check.told_boxes() == []
    assert notices.record()["notified"] is False

    notices.release()
    notices.run(contacted=True)
    [body] = notices.check.told()
    assert HELD in body and notices.record()["notified"] is True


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
    monkeypatch.setenv("FAKE_PEER_EXIT", "0" if delivered else "1")
    notices.held.version, notices.held.admin = OLD_VERSION, False
    notices.github.releases = soaked()
    notices.run(contacted=True)
    monkeypatch.setenv("FAKE_PEER_EXIT", "0")
    before = notices.record()
    assert (before["drift"]["notified"], before["no_admin"]["notified"]) == (True, delivered)  # drift is only logged
    boxes = {kind: notices.check.told_boxes(kind) for kind in ("fleet-stale", "fleet-no-admin")}
    assert boxes == {"fleet-stale": [HELD], "fleet-no-admin": [HELD] if delivered else []}
    notices.hold()
    notices.held.version, notices.held.admin = "99.0.0", True

    notices.run(contacted=False)

    assert _without(notices.record(), "skipped") == before
    assert notices.check.tries() == 1
    assert {kind: notices.check.told_boxes(kind) for kind in boxes} == boxes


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


@pytest.mark.parametrize(("seconds", "held"), [(LONGEST, True), (LONGEST + 1, False), (10 * 365 * 86_400, False)])
def test_one_window_holds_a_box_for_at_most_twelve_hours_and_a_few_minutes(world, caplog, seconds, held):
    """One file only. Windows can be renewed for ever, which the 24-hour alert is for."""
    world.hold(seconds=seconds + 60)  # the run is a minute later

    world.run(contacted=not held)
    assert ("does not stop the check" in caplog.text) is not held


def test_a_window_that_ends_too_late_does_not_hide_a_valid_one_of_the_same_account(world):
    world.measure.declare("alpha", {BOX: ["127.0.0.1"], "rig-z": ["127.0.0.1"]})
    world.hold(seconds=10 * 365 * 86_400)
    world.measure.window("alpha", "rig-z", world.now.timestamp() + 3600)
    world.run(contacted=False)


# -- 24 hours without a real check -------------------------------------------------------------


UNCHECKED = "fleet-unchecked"


def _unchecked_texts(check) -> list[str]:
    return [text for text in check.told() if "bez kontroly" in text]


def test_renewed_windows_of_changing_accounts_cannot_silence_the_watchdog(notices):
    notices.run(contacted=True)
    notices.held.accept_keys = []  # broken, and nobody may ask
    start = notices.now
    for hour in range(0, 7 * 24, 8):
        notices.now = start + dt.timedelta(hours=hour)
        notices.hold(("alpha", "beta", OWN)[hour // 8 % 3], seconds=12 * 3600)
        notices.run(contacted=False)
        assert notices.check.told_boxes(UNCHECKED) == ([HELD] if hour >= 24 else [])

    [text] = notices.check.told()  # told once, for the whole week
    assert HELD in text and FREE not in text
    assert "T" not in re.findall(r"od (\S+)", text)[0] and "+00:00" not in text  # local time, no raw UTC
    assert (notices.record()["state"], notices.skipped_since()[HELD]["notified"]) == ("ok", True)

    for account in ("alpha", "beta", OWN):
        notices.release(account)
    notices.run_until_reported()
    assert notices.check.told_boxes() == [HELD] and "401" in notices.check.told()[1]  # the real state
    assert notices.check.told_boxes(UNCHECKED) == [] and "skipped_since" not in notices.check.state()
    assert notices.check.u() == {} and notices.check.calls() == []


def test_the_alert_comes_at_exactly_24_hours_also_for_a_never_checked_box(notices):
    notices.hold()
    notices.run(contacted=False)
    since = notices.now
    assert notices.skipped_since() == {HELD: {"since": since.isoformat(timespec="milliseconds"), "notified": False}}
    assert HELD not in notices.check.state()["machines"]

    for minutes, told in ((24 * 60 - 1, False), (24 * 60, True)):
        notices.now = since + dt.timedelta(minutes=minutes - 1)  # the run itself is a minute later
        notices.hold()
        notices.run(contacted=False)
        assert notices.check.told_boxes(UNCHECKED) == ([HELD] if told else [])
    [text] = notices.check.told()
    assert HELD in text
    assert HELD not in notices.check.state()["machines"]


def test_only_a_real_check_starts_the_24_hours_again(notices, monkeypatch):
    notices.hold()
    notices.run(contacted=False)
    since = notices.skipped_since()
    notices.release()
    notices.pass_hours(20)  # no window for 20 hours, but no run either
    keystore = notices.check.keystore.read_text()
    notices.check.keystore.write_text("{")  # and one run that could not check anything
    assert notices.check.run(notices.gateway.base_url).exit_code == 1
    notices.check.keystore.write_text(keystore)
    notices.hold("beta")
    notices.run(contacted=False)
    assert notices.skipped_since() == since

    notices.release("beta")
    notices.run(contacted=True)
    assert "skipped_since" not in notices.check.state()
    notices.pass_hours(10)
    notices.hold()
    notices.run(contacted=False)
    assert notices.skipped_since()[HELD]["since"] == notices.now.isoformat(timespec="milliseconds")
    assert notices.check.told_boxes(UNCHECKED) == [] and notices.check.tries() == 0


def test_an_alert_that_was_not_delivered_is_sent_again(notices, monkeypatch):
    notices.hold()
    notices.run(contacted=False)
    notices.pass_hours(24)
    for exit_code, told in (("1", False), ("1", False), ("0", True), ("0", True)):
        monkeypatch.setenv("FAKE_PEER_EXIT", exit_code)
        notices.hold()
        notices.run(contacted=False)
        assert notices.check.told_boxes(UNCHECKED) == ([HELD] if told else [])
        assert notices.skipped_since()[HELD]["notified"] is told
    assert notices.check.tries() == 3 and notices.check.calls() == []


def test_the_plain_alert_is_sent_once_and_again_only_when_it_failed(world, monkeypatch):
    """An airuleset without owner notices."""
    world.hold()
    world.run(contacted=False)
    world.pass_hours(24)
    assert world.check.notifications() == []
    for exit_code in ("1", "0", "0"):
        monkeypatch.setenv("FAKE_NOTIFY_EXIT", exit_code)
        world.hold()
        world.run(contacted=False)
    failed, sent = world.check.notifications()
    assert failed == sent and HELD in sent

    world.release()
    world.run(contacted=True)
    assert len(world.check.notifications()) == 2


def test_one_window_over_many_machines_is_one_alert_that_names_them_all(tmp_path, monkeypatch, notices):
    """One wrong ``boxes.json`` can give one box the address of many machines."""
    names = [f"win-{i}" for i in range(5)]
    notices.check.store({name: {"url": closed_port_url(), "key": fresh_secret("k")} for name in names})
    notices.hold()
    assert notices.check.run(notices.gateway.base_url).exit_code == 0
    notices.pass_hours(24)
    notices.hold()
    for _ in range(2):
        assert notices.check.run(notices.gateway.base_url).exit_code == 0

    assert set(notices.skipped_since()) == set(names)
    [text] = _unchecked_texts(notices.check)
    assert all(name in text for name in names)


def test_hand_edited_or_future_start_times_never_break_the_run_or_stop_the_alert(notices):
    notices.hold()
    notices.run(contacted=False)
    status = notices.check.state()
    future = (notices.now + dt.timedelta(days=900)).isoformat()
    for odd in ("x", [], {HELD: "x"}, {HELD: {}}, {HELD: {"since": 5}}, {HELD: {"since": "x", "notified": "x"}},
                {HELD: {"since": "2026-01-01T00:00:00"}}, {HELD: {"since": future, "notified": False}},
                {HELD: {"since": notices.now.isoformat()}, "win-gone": {"since": notices.now.isoformat()}}):
        write_private_json(notices.check.status, {**status, "skipped_since": odd})
        notices.run(contacted=False)
        assert set(notices.skipped_since()) == {HELD}
        assert dt.datetime.fromisoformat(notices.skipped_since()[HELD]["since"]) <= notices.now
    notices.pass_hours(24)
    notices.hold()
    notices.run(contacted=False)
    assert notices.check.told_boxes(UNCHECKED) == [HELD]


# -- a skip never changes a delivered alert ----------------------------------------------------


@pytest.mark.parametrize("other_box_recovers", [True, False])
def test_a_skip_never_drops_a_told_box(notices, monkeypatch, other_box_recovers):
    notices.held.accept_keys = []
    notices.run_until_reported()
    assert notices.check.told_boxes() == [HELD]

    notices.free.accept_keys = []
    monkeypatch.setenv("FAKE_PEER_EXIT", "1")
    notices.run_until_reported()
    assert notices.record(FREE)["notified"] is False  # its report is owed
    monkeypatch.setenv("FAKE_PEER_EXIT", "0")
    before = notices.record()

    notices.hold()
    if other_box_recovers:
        notices.free.accept_keys = [notices.key]
    for _ in range(2):
        notices.run(contacted=False)
        assert notices.check.told_boxes() == sorted([HELD] if other_box_recovers else [HELD, FREE])
        assert _without(notices.record(), "skipped") == before  # the skipped record stays as it was
    assert len(notices.check.told()) == (1 if other_box_recovers else 2)


def test_a_box_really_seen_ok_is_forgotten_even_when_it_is_skipped_next(notices):
    notices.held.accept_keys = notices.free.accept_keys = []
    notices.run_until_reported()
    assert notices.check.told_boxes() == sorted([HELD, FREE])
    notices.held.accept_keys = [notices.key]
    notices.run(contacted=True)
    assert notices.check.told_boxes() == [FREE]

    notices.hold()
    notices.run(contacted=False)
    assert notices.check.told_boxes() == [FREE] and len(notices.check.told()) == 1


# -- a registry that hangs ---------------------------------------------------------------------


def test_a_registry_that_hangs_checks_every_box_as_before_and_is_logged(world, caplog, monkeypatch):
    stuck = threading.Event()
    monkeypatch.setattr(check_module, "read_registry", lambda *args: stuck.wait())
    monkeypatch.setattr(check_module, "REGISTRY_LIMIT_S", 0.2)
    world.hold()
    try:
        world.run(contacted=True)
    finally:
        stuck.set()
    assert "every box is checked" in caplog.text


def test_a_check_process_ends_although_its_registry_read_never_does(world, tmp_path):
    """Python waits at exit for an executor's threads, so this needs a real process."""
    script = (
        "import threading\n"
        "from remoteos.gateway import check, cli\n"
        "check.read_registry = lambda *args: threading.Event().wait()\n"
        "check.REGISTRY_LIMIT_S = 0.5\n"
        "cli.main()\n"
    )
    argv = [sys.executable, "-c", script, "--machines", str(world.check.keystore), "check", "--status-file",
            str(world.check.status), "--gateway-url", world.gateway.base_url, "--airuleset", str(tmp_path / "none"),
            "--releases-url", world.check.releases_url, "--enroll-dir", str(tmp_path / "enroll")]
    done = subprocess.run(argv, env=hermetic_child_env(tmp_path), capture_output=True, text=True, timeout=30)

    assert done.returncode == 0, done.stderr
    assert "every box is checked" in done.stderr and "2 ok, 0 not ok" in done.stdout


@ANY_ACCOUNT
def test_enrolling_a_held_box_does_not_fail_because_check_skipped_it(
    fleet, tmp_path, monkeypatch, account  # noqa: F811
):
    measure = MeasureDir(tmp_path / "measure")
    monkeypatch.setenv("REMOTEOS_GATEWAY_MEASURE_ROOT", str(measure.root))
    measure.declare("alpha", {BOX: ["127.0.0.1"]})
    measure.window(account, BOX, time.time() + 600)
    _queue(fleet)
    with FakeFleetMachine(accept_keys=(fleet.key,), version="0.7.0.dev61", hostname="predaj3") as machine:
        result = _accept(fleet, "predaj3", "--projects", "camera-box", "--url", machine.url)

    assert result.exit_code == 0, result.output
    assert "win-predaj3: check skipped it" in result.output and account in result.output
    assert "win-predaj3" in json.loads(fleet.machines.read_text())
