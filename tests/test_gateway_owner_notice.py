"""Owner notices reach the footer U, one per condition, and are cleared when it is gone (#102).

What belongs there is what the owner must act on (#189): ``gateway-health``, ``check-failed`` and
``enroll-pending``. A change in the set of waiting registrations re-sends the same slug (it replaces
the item), an empty set clears it, and the old per-box slugs a book still holds are cleared once and
forgotten. The machine conditions are never in U; 17 unreachable boxes are ONE report to the
project's session (owner ruling 2026-11-16: per kind, never per box; ``test_gateway_session_notice``).

airuleset #1300 added ``notify --owner-notice <slug> --cwd <project>`` (a suppressed send becomes one
U item, the same slug replaces it, exit 1 = not recorded) and ``--clear-owner-notice``. The fake
``airuleset.py`` (``fleet_harness``) is a real script run as a real subprocess: with
``FAKE_NOTIFY_OWNER_NOTICE=1`` its ``notify --help`` lists the flags and it keeps a fake U; without
it the flags are an argparse error, like the airuleset installed before #1300.
"""

from __future__ import annotations

import datetime as dt
import json
import logging

import pytest
from fleet_harness import (
    FakeFleetMachine,
    closed_port_url,
    footer_u,
    fresh_secret,
    install_fake_airuleset,
    install_fake_remote_tools,
    notify_calls,
    peer_calls,
    remote_calls,
    session_texts,
)
from test_gateway_check import Check
from test_gateway_live_sessions import LiveSession

from remoteos.gateway import check as check_module
from remoteos.gateway.check import run_check
from remoteos.gateway.owner_notice import SLUG_RE, airuleset_notifier, slug

OK_STATUS = {"gateway": {"state": "ok"}, "machines": {}}


@pytest.fixture
def project(tmp_path):
    directory = tmp_path / "devel" / "remoteos-mcp"
    (directory / ".git").mkdir(parents=True)
    return directory


@pytest.fixture
def with_flag(monkeypatch, tmp_path):
    monkeypatch.setenv("FAKE_NOTIFY_OWNER_NOTICE", "1")
    monkeypatch.setenv("FAKE_NOTIFY_STATUS", "suppressed")  # owner zbynek: the policy posts nothing


class NoticeCheck(Check):
    def __init__(self, tmp_path, monkeypatch, project) -> None:
        super().__init__(tmp_path, monkeypatch)
        self.project = project
        self.notices = tmp_path / "state" / "owner-notices.json"

    def run(self, gateway_url: str, *extra: str):
        flags = ("--notify-project-dir", str(self.project), "--notices-file", str(self.notices))
        return super().run(gateway_url, *flags, *extra)

    def u(self) -> dict[str, str]:
        return {key.split("|", 1)[1]: body for key, body in footer_u(self.airuleset.parent).items()}

    def book(self) -> dict:
        return json.loads(self.notices.read_text(encoding="utf-8"))["notices"] if self.notices.exists() else {}

    def calls(self) -> list[list[str]]:
        return notify_calls(self.notify_log)

    def run_waiting(self, gateway_url: str, *waiting: str) -> None:
        """A run while the registrations *waiting* (host names) wait for the owner's answer."""
        notifier = airuleset_notifier(self.airuleset, "zbynek", project_dir=self.project, notices=self.notices)
        pending = [[f"{index:08x}", name] for index, name in enumerate(waiting)]
        run_check(self.keystore, self.status, gateway_url=gateway_url, notifier=notifier, enroll_pending=pending)

    def told(self) -> list[str]:
        """The reports the project's live session took (#189)."""
        return session_texts(self.airuleset.parent)

    def told_boxes(self, kind: str = "fleet-down") -> list[str]:
        """The boxes of *kind* that were told and still are in it."""
        return self.state()["fleet_told"][kind]

    def tries(self) -> int:
        """How often a report to the session was tried."""
        return len(peer_calls(self.airuleset.parent))


def _in_30_minutes(monkeypatch) -> None:
    """The next runs stand 30 minutes later: a box down since now is worth a report then (#189)."""
    moment = dt.datetime.now(dt.timezone.utc) + dt.timedelta(minutes=30)
    monkeypatch.setattr(check_module, "utc_now", lambda: moment)


def _option(argv: list[str], name: str) -> str | None:
    return argv[argv.index(name) + 1] if name in argv else None


def test_a_down_gateway_is_an_item_and_its_recovery_clears_it(tmp_path, monkeypatch, project, with_flag):
    check = NoticeCheck(tmp_path, monkeypatch, project)
    check.store({})
    with FakeFleetMachine(healthz=True) as gateway:
        assert check.run(gateway.base_url).exit_code == 0
        assert check.calls() == []  # first seen ok: not news, nothing in U

        result = check.run(closed_port_url())
        assert result.exit_code == 0, result.output
        [argv] = check.calls()
        assert _option(argv, "--owner-notice") == "gateway-health"
        assert _option(argv, "--cwd") == str(project)  # explicit: the unit runs in $HOME
        assert set(check.u()) == {"gateway-health"} and "nedostupný" in check.u()["gateway-health"]
        assert set(check.book()) == {"gateway-health"}
        assert check.state()["gateway"]["notified"] is True

        assert check.run(closed_port_url()).exit_code == 0  # still down: nothing new, nothing cleared
        assert len(check.calls()) == 1 and set(check.u()) == {"gateway-health"}

        assert check.run(gateway.base_url).exit_code == 0  # back

    recovery, clear = check.calls()[1:]
    assert _option(recovery, "--owner-notice") is None  # "it works again" is news, not an open condition
    assert "brána" in _option(recovery, "--body")
    assert _option(clear, "--clear-owner-notice") == "gateway-health" and _option(clear, "--cwd") == str(project)
    assert check.u() == {} and check.book() == {}


DOWN_17 = [f"win-pokladna-{index:02d}" for index in range(16)] + ["linux-cam4"]


def test_17_down_boxes_are_one_report_and_the_flag_is_probed_once_per_run(tmp_path, monkeypatch, project, with_flag):
    help_log = tmp_path / "help.log"
    monkeypatch.setenv("FAKE_HELP_LOG", str(help_log))
    check = NoticeCheck(tmp_path, monkeypatch, project)
    keys = {name: fresh_secret("k") for name in DOWN_17}
    check.store({name: {"url": closed_port_url(), "key": keys[name]} for name in DOWN_17})
    with FakeFleetMachine(healthz=True) as gateway:
        result = check.run(gateway.base_url)
        assert result.exit_code == 0, result.output
        _in_30_minutes(monkeypatch)
        assert check.run(gateway.base_url).exit_code == 0
        assert check.run(gateway.base_url).exit_code == 0  # the same set: nothing re-sent

    [body] = check.told()
    assert "(17)" in body
    for name in DOWN_17:
        assert f"• {name}: nedostupný" in body
        assert keys[name] not in body
    assert check.calls() == [] and check.u() == {} and check.book() == {}
    assert all(record["notified"] for record in check.state()["machines"].values())
    assert help_log.read_text(encoding="utf-8").count("help") == 3  # once per run, three runs


def test_a_change_in_the_waiting_set_replaces_the_one_item_and_an_empty_set_clears_it(
    tmp_path, monkeypatch, project, with_flag
):
    check = NoticeCheck(tmp_path, monkeypatch, project)
    check.store({})
    with FakeFleetMachine(healthz=True) as gateway:
        check.run_waiting(gateway.base_url, "predaj-a", "predaj-b")
        assert "predaj-c" not in check.u()["enroll-pending"]
        check.run_waiting(gateway.base_url, "predaj-a", "predaj-b")  # the same set: not sent again

        check.run_waiting(gateway.base_url, "predaj-a", "predaj-b", "predaj-c")
        assert set(check.u()) == {"enroll-pending"}  # still ONE item, replaced
        body = check.u()["enroll-pending"]
        assert "): 3" in body and "predaj-c" in body and "predaj-a" in body

        check.run_waiting(gateway.base_url, "predaj-a")
        body = check.u()["enroll-pending"]
        assert "): 1" in body and "predaj-b" not in body

        check.run_waiting(gateway.base_url)  # the last one is accepted: the set is empty

    sends = [_option(argv, "--owner-notice") for argv in check.calls() if "--owner-notice" in argv]
    assert sends == ["enroll-pending"] * 3
    assert [_option(argv, "--clear-owner-notice") for argv in check.calls() if "--clear-owner-notice" in argv] == [
        "enroll-pending"
    ]
    assert check.u() == {} and check.book() == {} and check.state()["fleet_notices"] == {}
    assert check.tries() == 0  # the owner's, never the session's


def test_old_per_box_slugs_are_cleared_once_and_forgotten(tmp_path, monkeypatch, project, with_flag):
    check = NoticeCheck(tmp_path, monkeypatch, project)
    old = ["state-linux-cam1", "state-win-shop2-pokladna", "stale-win-foh", "no-admin-win-foh"]
    check.notices.parent.mkdir(parents=True, exist_ok=True)
    check.notices.write_text(
        json.dumps({"notices": {name: {"since": "2026-11-16T08:00:00.000+00:00"} for name in old}}), encoding="utf-8"
    )
    key = fresh_secret("k")
    with FakeFleetMachine(accept_keys=(key,)) as box, FakeFleetMachine(healthz=True) as gateway:
        check.store({"linux-a": {"url": box.url, "key": key}, "linux-b": {"url": closed_port_url(), "key": key}})
        assert check.run(gateway.base_url).exit_code == 0
        assert check.run(gateway.base_url).exit_code == 0

    clears = [_option(argv, "--clear-owner-notice") for argv in check.calls() if "--clear-owner-notice" in argv]
    assert sorted(clears) == sorted(old)  # each once (clearing a slug U no longer has is harmless)
    assert check.book() == {} and check.u() == {}


def test_a_notice_airuleset_did_not_record_is_not_delivered_and_is_retried(tmp_path, monkeypatch, project, with_flag):
    check = NoticeCheck(tmp_path, monkeypatch, project)
    check.store({})
    monkeypatch.setenv("FAKE_RECORD_EXIT", "1")
    first = check.run(closed_port_url())
    assert "did NOT go out" in first.output
    assert check.state()["gateway"]["notified"] is False
    assert check.u() == {} and check.book() == {}

    monkeypatch.delenv("FAKE_RECORD_EXIT")
    assert check.run(closed_port_url()).exit_code == 0

    assert check.state()["gateway"]["notified"] is True
    assert set(check.u()) == {"gateway-health"} and set(check.book()) == {"gateway-health"}


def test_a_clear_that_failed_stays_recorded_and_is_retried(tmp_path, monkeypatch, project, with_flag):
    check = NoticeCheck(tmp_path, monkeypatch, project)
    check.store({})
    assert check.run(closed_port_url()).exit_code == 0
    assert set(check.u()) == {"gateway-health"}

    with FakeFleetMachine(healthz=True) as gateway:
        monkeypatch.setenv("FAKE_CLEAR_EXIT", "1")
        assert check.run(gateway.base_url).exit_code == 0  # a failed clear never fails the run
        assert set(check.u()) == {"gateway-health"} and set(check.book()) == {"gateway-health"}

        monkeypatch.delenv("FAKE_CLEAR_EXIT")
        assert check.run(gateway.base_url).exit_code == 0

    clears = [argv for argv in check.calls() if "--clear-owner-notice" in argv]
    assert len(clears) == 2
    assert check.u() == {} and check.book() == {}


def test_without_the_flag_the_notices_are_today_s_grouped_ones(tmp_path, monkeypatch, project):
    monkeypatch.setenv("FAKE_NOTIFY_STATUS", "suppressed")
    check = NoticeCheck(tmp_path, monkeypatch, project)
    check.store({name: {"url": closed_port_url(), "key": fresh_secret("k")} for name in ("linux-a", "linux-b")})
    with FakeFleetMachine(healthz=True) as gateway:
        result = check.run(gateway.base_url)

    assert result.exit_code == 0, result.output
    [argv] = check.calls()  # ONE message for both, as before #102
    assert "--owner-notice" not in argv and "--cwd" not in argv
    assert "linux-a" in argv[2] and "linux-b" in argv[2]
    assert check.state()["machines"]["linux-a"]["notified"] is True  # suppressed still counts
    assert not check.notices.exists()


@pytest.mark.parametrize("where", ["no-git", "home"])
def test_an_unusable_project_dir_falls_back_to_plain_notices(tmp_path, monkeypatch, with_flag, caplog, where):
    caplog.set_level(logging.ERROR, logger="remoteos.gateway.owner_notice")
    directory = tmp_path / "plain-dir"
    directory.mkdir()
    if where == "home":
        (directory / ".git").mkdir()
        monkeypatch.setenv("HOME", str(directory))
    check = NoticeCheck(tmp_path, monkeypatch, directory)
    check.store({"linux-a": {"url": closed_port_url(), "key": fresh_secret("k")}})
    with FakeFleetMachine(healthz=True) as gateway:
        assert check.run(gateway.base_url).exit_code == 0

    [argv] = check.calls()
    assert "--owner-notice" not in argv  # never an exit-1 send that could never be delivered
    assert "--notify-project-dir unusable" in caplog.text


def test_no_admin_boxes_are_one_report_and_a_down_gateway_an_item(tmp_path, monkeypatch, project, with_flag):
    check = NoticeCheck(tmp_path, monkeypatch, project)
    key = fresh_secret("k")
    with (
        FakeFleetMachine(accept_keys=(key,), version="0.7.0.dev56", admin=False) as box,
        FakeFleetMachine(accept_keys=(key,), version="0.7.0.dev56", admin=False) as other,
    ):
        check.store({"win-foh": {"url": box.url, "key": key}, "win-dsg": {"url": other.url, "key": key}})
        assert check.run(closed_port_url()).exit_code == 0  # the gateway does not answer
        assert set(check.u()) == {"gateway-health"}
        [body] = check.told()
        assert "(2)" in body and "• win-foh: server nemá admin práva" in body and "• win-dsg:" in body

        box.admin = other.admin = True
        with FakeFleetMachine(healthz=True) as gateway:
            assert check.run(gateway.base_url).exit_code == 0

    assert check.u() == {} and check.book() == {} and check.tries() == 1


def test_stale_boxes_are_one_log_line_for_the_new_ones_only(tmp_path, monkeypatch, project, with_flag, caplog):
    from test_gateway_drift import OLD_VERSION, STABLE_VERSION, soaked

    caplog.set_level(logging.WARNING, logger="remoteos.gateway.fleet_notice")

    def logged() -> list[str]:
        return [r.getMessage() for r in caplog.records if "pozadu za stable" in r.getMessage()]

    check = NoticeCheck(tmp_path, monkeypatch, project)
    key = fresh_secret("k")
    with (
        FakeFleetMachine(accept_keys=(key,), version=OLD_VERSION) as a,
        FakeFleetMachine(accept_keys=(key,), version=OLD_VERSION) as b,
        FakeFleetMachine(healthz=True) as gateway,
        FakeFleetMachine(releases=soaked()) as github,
    ):
        check.releases_url = f"{github.base_url}/releases"
        check.store({"win-a": {"url": a.url, "key": key}, "win-b": {"url": b.url, "key": key}})
        assert check.run(gateway.base_url).exit_code == 0
        [body] = logged()
        assert "(2)" in body and f"v{STABLE_VERSION}" in body
        assert f"• win-a: verzia {OLD_VERSION}, pozadu od " in body and f"• win-b: verzia {OLD_VERSION}" in body
        assert "dní" not in body
        assert check.run(gateway.base_url).exit_code == 0  # nothing changed: nothing logged

        a.version = STABLE_VERSION
        b.version = "0.7.0.dev30"  # upgraded, still behind: not news
        assert check.run(gateway.base_url).exit_code == 0
        assert len(logged()) == 1 and check.told_boxes("fleet-stale") == ["win-b"]

        a.version = OLD_VERSION  # behind again: news, and the only one named
        assert check.run(gateway.base_url).exit_code == 0
        assert "win-a" in logged()[1] and "win-b" not in logged()[1]

        a.version = b.version = STABLE_VERSION
        assert check.run(gateway.base_url).exit_code == 0

    assert check.told_boxes("fleet-stale") == []
    assert check.tries() == 0 and check.calls() == [] and check.u() == {} and check.book() == {}


def test_a_check_that_cannot_run_is_an_item_until_it_runs_again(tmp_path, monkeypatch, project, with_flag):
    check = NoticeCheck(tmp_path, monkeypatch, project)
    check.keystore.parent.mkdir(parents=True)
    check.keystore.write_text("{not json", encoding="utf-8")
    with FakeFleetMachine(healthz=True) as gateway:
        assert check.run(gateway.base_url).exit_code != 0
        assert set(check.u()) == {"check-failed"} and "NEBEŽÍ" in check.u()["check-failed"]

        check.store({})
        result = check.run(gateway.base_url)

    assert result.exit_code == 0, result.output
    recovery = [argv for argv in check.calls() if "opäť beží" in (_option(argv, "--body") or "")]
    assert recovery and _option(recovery[0], "--owner-notice") is None
    assert check.u() == {} and check.book() == {}


@pytest.mark.parametrize("name", ["linux-cam2", "Win-PZ", "linux-" + "x" * 80, "a_b"])
def test_every_slug_fits_airuleset_and_two_names_never_share_one(name):
    made = slug("state", name)
    assert SLUG_RE.fullmatch(made)
    assert made != slug("state", name.swapcase())
    if name == "linux-cam2":
        assert made == "state-linux-cam2"


# -- restart notices: gone (#109, owner ROZHODNUTÉ 2026-11-17), the old ones are cleared once -------


@pytest.mark.parametrize("host", ["dev1", "dev2"])
def test_check_clears_every_old_restart_notice_once_even_while_its_session_runs(
    tmp_path, monkeypatch, project, with_flag, host
):
    """The live book held 7 ``restart-<project>`` slugs. They are never judged by their sessions any
    more: the next check clears each one and forgets it, with no ssh to the session's host."""
    remote_log = install_fake_remote_tools(tmp_path / "bin", monkeypatch)
    check = NoticeCheck(tmp_path, monkeypatch, project)
    check.store({})
    notifier = airuleset_notifier(check.airuleset, "zbynek", project_dir=project, notices=check.notices)
    cwd = tmp_path / "session-cwd"
    cwd.mkdir()
    with LiveSession(tmp_path, cwd, "%7") as session:
        record = {"restart": {"project": "camera-box", "host": host, "account": "newlevel",
                              "sessions": [{"pid": session.process.pid, "start": None}]}}
        for name in ("restart-camera-box", "restart-dsync"):
            assert notifier("MCP konfigurácia sa zmenila", name, record)
        assert set(check.u()) == {"restart-camera-box", "restart-dsync"}

        with FakeFleetMachine(healthz=True) as gateway:
            assert check.run(gateway.base_url).exit_code == 0
            assert check.u() == {} and check.book() == {}
            clears = [argv for argv in check.calls() if "--clear-owner-notice" in argv]
            assert sorted(_option(argv, "--clear-owner-notice") for argv in clears) == [
                "restart-camera-box", "restart-dsync"]
            assert check.run(gateway.base_url).exit_code == 0  # forgotten: never cleared again
    assert len([argv for argv in check.calls() if "--clear-owner-notice" in argv]) == 2
    assert remote_calls(remote_log) == []


def test_conditions_announced_before_the_flag_existed_are_told_to_the_session_once(tmp_path, monkeypatch, project):
    monkeypatch.setenv("FAKE_NOTIFY_STATUS", "suppressed")
    check = NoticeCheck(tmp_path, monkeypatch, project)
    key = fresh_secret("k")
    with FakeFleetMachine(accept_keys=("other",), version="0.7.0.dev56", admin=False) as box:
        check.store({"win-foh": {"url": box.url, "key": key}})
        with FakeFleetMachine(healthz=True) as gateway:
            assert check.run(gateway.base_url).exit_code == 0  # the old airuleset: plain, nothing in U
            assert len(check.calls()) == 2 and check.u() == {} and check.tries() == 0

            monkeypatch.setenv("FAKE_NOTIFY_OWNER_NOTICE", "1")  # airuleset upgraded
            _in_30_minutes(monkeypatch)
            for _ in range(2):
                assert check.run(gateway.base_url).exit_code == 0
    down, no_admin = check.told()
    assert "nefunkčné stroje" in down and "bez admin práv" in no_admin
    assert len(check.calls()) == 2 and check.u() == {}


def test_a_notices_file_that_cannot_be_locked_sends_plain_and_never_fails_the_run(
    tmp_path, monkeypatch, project, with_flag
):
    check = NoticeCheck(tmp_path, monkeypatch, project)
    locked_out = tmp_path / "read-only"
    locked_out.mkdir(mode=0o500)
    check.notices = locked_out / "owner-notices.json"
    check.store({})
    result = check.run(closed_port_url())

    assert result.exit_code == 0, result.output
    [argv] = check.calls()
    assert "--owner-notice" not in argv  # in U it could never be cleared
    assert check.state()["gateway"]["notified"] is True


def test_a_book_that_cannot_be_written_never_makes_a_notice_go_out_every_run(
    tmp_path, monkeypatch, project, with_flag
):
    check = NoticeCheck(tmp_path, monkeypatch, project)
    full = tmp_path / "full-disk"
    full.mkdir()
    check.notices = full / "owner-notices.json"
    (full / "owner-notices.json.lock").write_text("", encoding="utf-8")  # the lock opens, the write cannot
    full.chmod(0o500)
    check.store({})
    with FakeFleetMachine(healthz=True) as gateway:
        for _ in range(3):
            check.run_waiting(gateway.base_url, "predaj-a")

    [argv] = check.calls()  # recorded in U once: the delivered fingerprint is in the status file
    assert _option(argv, "--owner-notice") == "enroll-pending"


def test_settle_never_clears_a_notice_re_sent_while_it_was_judged(tmp_path, monkeypatch, project, with_flag):
    script, log = install_fake_airuleset(tmp_path / "airuleset", monkeypatch)
    notifier = airuleset_notifier(script, "zbynek", project_dir=project, notices=tmp_path / "owner-notices.json")
    assert notifier("old text", "state-linux-a")

    def re_sent_meanwhile(name: str, entry: dict) -> bool:
        assert notifier("new text", name)  # sync/check re-recorded it after settle read the book
        return False

    notifier.settle(re_sent_meanwhile)
    assert "--clear-owner-notice" not in json.dumps(notify_calls(log))
    assert set(notifier.book.read()) == {"state-linux-a"}


def test_settle_waits_for_a_send_that_holds_the_book(tmp_path, monkeypatch, project, with_flag):
    import threading

    script, log = install_fake_airuleset(tmp_path / "airuleset", monkeypatch)
    notifier = airuleset_notifier(script, "zbynek", project_dir=project, notices=tmp_path / "owner-notices.json")
    assert notifier("text", "state-linux-a")
    holder = airuleset_notifier(script, "zbynek", project_dir=project, notices=tmp_path / "owner-notices.json")
    with holder.book.locked():  # another process mid-send
        settling = threading.Thread(target=notifier.settle, args=(lambda name, entry: False,))
        settling.start()
        settling.join(timeout=2)
        assert settling.is_alive()  # blocked on the lock
        assert "--clear-owner-notice" not in json.dumps(notify_calls(log))
    settling.join(timeout=30)
    assert not settling.is_alive()
    assert notifier.book.read() == {}


def test_the_one_time_reannounce_survives_a_run_that_had_to_send_plain(tmp_path, monkeypatch, project, with_flag):
    check = NoticeCheck(tmp_path, monkeypatch, project)
    full = tmp_path / "full-disk"
    full.mkdir()
    check.notices = full / "owner-notices.json"
    (full / "owner-notices.json.lock").write_text("", encoding="utf-8")
    full.chmod(0o500)  # the book can never be written
    check.store({})
    with FakeFleetMachine(healthz=True) as gateway:
        check.run_waiting(gateway.base_url, "predaj-a")
        monkeypatch.delenv("FAKE_NOTIFY_OWNER_NOTICE")  # one run where `notify --help` lacks the flag
        check.run_waiting(gateway.base_url, "predaj-a")
        monkeypatch.setenv("FAKE_NOTIFY_OWNER_NOTICE", "1")
        check.run_waiting(gateway.base_url, "predaj-a")

    assert len(check.calls()) == 1
    assert check.state()["fleet_notices"] == {"enroll-pending": [["00000000", "predaj-a"]]}
    assert check.state()["owner_notices"] is True  # the one-time gateway re-announce is not repeated


def test_a_lookalike_flag_in_the_help_is_not_support(tmp_path, monkeypatch, project, with_flag):
    monkeypatch.setenv("FAKE_HELP_TEXT", "usage: notify [--owner-notice-v2 X] [--clear-owner-notice-v2 X]")
    script, _log = install_fake_airuleset(tmp_path / "airuleset", monkeypatch)
    notifier = airuleset_notifier(script, "zbynek", project_dir=project, notices=tmp_path / "owner-notices.json")
    assert notifier.per_condition is False
    monkeypatch.setenv("FAKE_HELP_TEXT", "  --owner-notice SLUG\n  --clear-owner-notice SLUG\n")
    fresh = airuleset_notifier(script, "zbynek", project_dir=project, notices=tmp_path / "owner-notices.json")
    assert fresh.per_condition is True


def test_a_down_gateway_announced_before_the_flag_existed_is_put_into_u_once(tmp_path, monkeypatch, project):
    monkeypatch.setenv("FAKE_NOTIFY_STATUS", "suppressed")
    check = NoticeCheck(tmp_path, monkeypatch, project)
    check.store({})
    assert check.run(closed_port_url()).exit_code == 0  # the old airuleset: plain, nothing in U
    assert len(check.calls()) == 1 and check.u() == {}

    monkeypatch.setenv("FAKE_NOTIFY_OWNER_NOTICE", "1")  # airuleset upgraded
    assert check.run(closed_port_url()).exit_code == 0
    assert check.run(closed_port_url()).exit_code == 0

    sends = [_option(argv, "--owner-notice") for argv in check.calls()]
    assert sends == [None, "gateway-health"]  # re-sent once, never again
    assert set(check.u()) == {"gateway-health"} and check.state()["owner_notices"] is True


def test_a_kind_in_u_that_the_book_lost_is_still_cleared_and_a_failed_clear_is_retried(
    tmp_path, monkeypatch, project, with_flag
):
    check = NoticeCheck(tmp_path, monkeypatch, project)
    full = tmp_path / "full-disk"
    full.mkdir()
    check.notices = full / "owner-notices.json"
    (full / "owner-notices.json.lock").write_text("", encoding="utf-8")  # the lock opens, the write cannot
    full.chmod(0o500)
    check.store({})
    with FakeFleetMachine(healthz=True) as gateway:
        check.run_waiting(gateway.base_url, "predaj-a")
        assert set(check.u()) == {"enroll-pending"} and not check.notices.exists()  # in U, not in the book

        monkeypatch.setenv("FAKE_CLEAR_EXIT", "1")
        check.run_waiting(gateway.base_url)  # the set is empty now
        assert set(check.u()) == {"enroll-pending"} and check.state()["fleet_notices"] == {"enroll-pending": []}

        monkeypatch.delenv("FAKE_CLEAR_EXIT")
        check.run_waiting(gateway.base_url)
        assert check.u() == {} and check.state()["fleet_notices"] == {}
        check.run_waiting(gateway.base_url)

    clears = [argv for argv in check.calls() if "--clear-owner-notice" in argv]
    assert len(clears) == 2  # the failed one and its retry, never again
