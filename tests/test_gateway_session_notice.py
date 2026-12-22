"""Status reports of ``check`` go to the remoteos-mcp session, not into the owner's footer U (#189).

Owner, 22.12.2026: U is for what the owner must answer. Boxes that are down, without admin rights or
kept from a check are told to the live project session through airuleset's ``peer_channel.py send``;
boxes behind stable are only logged. The fake ``peer_channel.py`` (``fleet_harness``) is a real script
run as a real subprocess, next to the fake ``airuleset.py`` like in the real checkout.
"""

from __future__ import annotations

import datetime as dt
import json
import logging
import time

import pytest
from fleet_harness import (
    FakeFleetMachine,
    closed_port_url,
    fresh_secret,
    install_fake_airuleset,
    peer_calls,
    session_texts,
    write_private_json,
)
from test_gateway_drift import OLD_VERSION, soaked
from test_gateway_owner_notice import NoticeCheck, _option

from remoteos.gateway import check as check_module
from remoteos.gateway import fleet_notice, session_notice
from remoteos.gateway.owner_notice import airuleset_notifier

# -- the send itself -----------------------------------------------------------------------------


@pytest.fixture
def notifier(tmp_path, monkeypatch, caplog):
    caplog.set_level(logging.INFO, logger="remoteos.gateway.session_notice")
    script, _ = install_fake_airuleset(tmp_path / "airuleset", monkeypatch)
    return airuleset_notifier(script, "zbynek")


def test_a_report_goes_to_the_projects_own_session_with_the_text_on_stdin(notifier):
    text = "MCP brána (dev1): nefunkčné stroje (1)\n• linux-a: nedostupný"
    assert session_notice.send(notifier, text) is True
    [call] = peer_calls(notifier.script.parent)
    assert call["argv"] == ["send", "--project", "remoteos-mcp", "--to", "remoteos-mcp"]
    assert call["text"] == text


def test_a_report_no_live_session_took_is_not_delivered_and_the_reason_is_logged(notifier, monkeypatch, caplog):
    monkeypatch.setenv("FAKE_PEER_EXIT", "1")
    assert session_notice.send(notifier, "text") is False
    assert "has no live session" in caplog.text


def test_a_missing_tool_is_not_delivered(notifier, caplog):
    notifier.script.with_name("peer_channel.py").unlink()
    assert session_notice.send(notifier, "text") is False
    assert "NOT delivered" in caplog.text


def test_a_tool_that_hangs_is_not_delivered_and_does_not_hold_the_run(notifier, monkeypatch, caplog):
    monkeypatch.setenv("FAKE_PEER_SLEEP", "30")
    monkeypatch.setattr(session_notice, "SEND_TIMEOUT_S", 0.5)
    started = time.monotonic()
    assert session_notice.send(notifier, "text") is False
    assert time.monotonic() - started < 15
    assert "TimeoutExpired" in caplog.text


# -- check, end to end ---------------------------------------------------------------------------


class SessionCheck(NoticeCheck):
    """``check`` as on dev1: owner notices go to U, and each run stands at ``self.now``."""

    def __init__(self, tmp_path, monkeypatch) -> None:
        project = tmp_path / "devel" / "remoteos-mcp"
        (project / ".git").mkdir(parents=True)
        super().__init__(tmp_path, monkeypatch, project)
        monkeypatch.setenv("FAKE_NOTIFY_OWNER_NOTICE", "1")
        monkeypatch.setenv("FAKE_NOTIFY_STATUS", "suppressed")
        self.now = dt.datetime(2026, 12, 22, 12, 0, tzinfo=dt.timezone.utc)
        monkeypatch.setattr(check_module, "utc_now", lambda: self.now)

    def after(self, minutes: float, gateway) -> str:
        """The output of a run *minutes* after the last one."""
        self.now += dt.timedelta(minutes=minutes)
        result = self.run(gateway.base_url)
        assert result.exit_code == 0, result.output
        return result.output

    def told(self) -> list[str]:
        return session_texts(self.airuleset.parent)

    def tries(self) -> int:
        return len(peer_calls(self.airuleset.parent))

    def store_down(self, *names: str) -> None:
        self.store({name: {"url": closed_port_url(), "key": fresh_secret("k")} for name in names})


@pytest.fixture
def check(tmp_path, monkeypatch):
    return SessionCheck(tmp_path, monkeypatch)


@pytest.fixture
def gateway():
    with FakeFleetMachine(healthz=True) as server:
        yield server


@pytest.fixture
def box():
    """A machine a test takes down (``accept_keys = []``: a 401) and brings back."""
    with FakeFleetMachine(version="1.0.0", admin=True) as server:
        server.key = fresh_secret("k")
        server.accept_keys = [server.key]
        yield server


def _down(box) -> None:
    box.accept_keys = []


def _up(box) -> None:
    box.accept_keys = [box.key]


@pytest.mark.parametrize(("seconds", "told"), [(30 * 60 - 1, 0), (30 * 60, 1)])
def test_a_down_box_is_told_to_the_session_after_30_minutes_and_never_in_u(check, gateway, seconds, told):
    check.store_down("linux-a")
    check.after(0, gateway)  # first seen down
    assert check.tries() == 0
    output = check.after(seconds / 60, gateway)

    assert len(check.told()) == told and "did NOT go out" not in output
    assert all("linux-a: nedostupný" in text for text in check.told())
    assert check.state()["machines"]["linux-a"]["notified"] is bool(told)
    assert check.u() == {} and check.calls() == []  # airuleset notify was never started


def test_a_told_box_is_not_told_again_and_only_the_new_one_is_named_next(check, gateway, box):
    old = {"linux-a": {"url": closed_port_url(), "key": fresh_secret("k")}}
    check.store({**old, "linux-b": {"url": box.url, "key": box.key}})
    for _ in range(5):
        check.after(30, gateway)
    assert len(check.told()) == 1

    _down(box)
    for _ in range(3):
        check.after(30, gateway)
    _, news = check.told()
    assert "linux-b: odmieta kľúč (401)" in news and "(1)" in news and "linux-a" not in news
    assert check.state()["fleet_told"]["fleet-down"] == ["linux-a", "linux-b"]


def test_a_box_that_is_back_is_only_logged_and_its_next_outage_is_news_again(check, gateway, box, caplog):
    caplog.set_level(logging.WARNING, logger="remoteos.gateway.check")
    check.store({"linux-a": {"url": box.url, "key": box.key}})
    check.after(0, gateway)
    for outage in (1, 2):
        _down(box)
        check.after(10, gateway)
        check.after(30, gateway)
        assert len(check.told()) == outage
        _up(box)
        caplog.clear()
        check.after(10, gateway)
        assert "linux-a is ok (was 401)" in caplog.text
        assert check.state()["fleet_told"]["fleet-down"] == []
        assert check.state()["machines"]["linux-a"]["notified"] is True
    assert check.tries() == 2 and check.calls() == [] and check.u() == {}


def test_a_short_outage_is_told_to_nobody(check, gateway, box):
    check.store({"linux-a": {"url": box.url, "key": box.key}})
    check.after(0, gateway)
    for _ in range(3):  # 20 minutes down, 10 up: the time starts again
        _down(box)
        check.after(10, gateway)
        check.after(19, gateway)
        _up(box)
        check.after(1, gateway)
    assert check.tries() == 0 and check.calls() == []


def test_another_kind_of_failure_does_not_start_the_30_minutes_again(check, gateway, box):
    check.store({"linux-a": {"url": box.url, "key": box.key}})
    check.after(0, gateway)
    _down(box)
    check.after(10, gateway)  # 401
    for minutes, status in ((20, 500), (9, None)):
        box.status = status
        check.after(minutes, gateway)
        assert check.tries() == 0
    check.after(1, gateway)
    [text] = check.told()
    assert "linux-a: odmieta kľúč (401)" in text


@pytest.mark.parametrize("since", ["yesterday", None, 5, "2026-12-22T11:55:00", "2031-01-01T00:00:00+00:00"])
def test_a_box_whose_start_cannot_be_read_is_told_at_once(check, gateway, since):
    check.store_down("linux-a")
    record = {"state": "unreachable", "since": "x", "down_since": since or "", "detail": "x", "notified": False}
    write_private_json(check.status, {"machines": {"linux-a": record}, "fleet_told": {}})
    check.after(0, gateway)
    assert len(check.told()) == 1


def test_a_box_removed_from_the_key_store_is_forgotten_without_a_word(check, gateway):
    check.store_down("linux-a", "linux-b")
    check.after(0, gateway)
    check.after(30, gateway)
    [text] = check.told()
    assert "(2)" in text
    check.store_down("linux-b")
    check.after(10, gateway)
    assert check.state()["fleet_told"]["fleet-down"] == ["linux-b"]
    assert check.tries() == 1 and check.calls() == []


def test_a_report_nobody_took_is_tried_again_every_run_and_never_lands_in_u(check, gateway, monkeypatch):
    monkeypatch.setenv("FAKE_PEER_EXIT", "1")
    check.store_down("linux-a")
    check.after(0, gateway)
    for tries in (1, 2):
        assert "did NOT go out" in check.after(30, gateway)
        assert check.tries() == tries and check.told() == []
        assert check.state()["machines"]["linux-a"]["notified"] is False
        assert check.state()["fleet_told"]["fleet-down"] == []
        assert check.u() == {} and check.calls() == []

    monkeypatch.setenv("FAKE_PEER_EXIT", "0")
    check.after(10, gateway)
    check.after(10, gateway)
    assert len(check.told()) == 1 and check.state()["machines"]["linux-a"]["notified"] is True


def test_a_box_without_admin_is_told_at_once_and_once(check, gateway, box):
    box.admin = False
    check.store({"win-a": {"url": box.url, "key": box.key}})
    check.after(0, gateway)
    check.after(10, gateway)
    [text] = check.told()
    assert "• win-a: server nemá admin práva" in text
    assert check.state()["machines"]["win-a"]["no_admin"]["notified"] is True
    box.admin = True
    check.after(10, gateway)
    assert check.state()["fleet_told"]["fleet-no-admin"] == []
    assert check.tries() == 1 and check.calls() == [] and check.u() == {}


def test_a_box_behind_stable_is_logged_once_and_told_to_nobody(check, gateway, box, monkeypatch, caplog):
    caplog.set_level(logging.WARNING, logger="remoteos.gateway.fleet_notice")
    check.now = dt.datetime.now(dt.timezone.utc)  # the release list is made for today
    box.version = OLD_VERSION
    with FakeFleetMachine(releases=soaked()) as github:
        check.releases_url = f"{github.base_url}/releases"
        check.store({"win-a": {"url": box.url, "key": box.key}})
        for _ in range(3):
            assert "did NOT go out" not in check.after(10, gateway)
    assert sum("stroje pozadu za stable" in record.getMessage() for record in caplog.records) == 1
    record = check.state()["machines"]["win-a"]
    assert record["drift"]["notified"] is True and record["version"] == OLD_VERSION
    assert check.tries() == 0 and check.calls() == [] and check.u() == {}


def test_a_waiting_registration_is_still_the_owners(check, monkeypatch, tmp_path):
    from remoteos.gateway.check import run_check

    def run(pending):
        notifier = airuleset_notifier(check.airuleset, "zbynek", project_dir=check.project, notices=check.notices)
        with FakeFleetMachine(healthz=True) as gateway:
            run_check(check.keystore, check.status, gateway_url=gateway.base_url, notifier=notifier,
                      enroll_pending=pending)

    check.store({})
    for _ in range(2):
        run([["0a1b2c3d", "predaj3"]])
    assert set(check.u()) == {"enroll-pending"} and "predaj3" in check.u()["enroll-pending"]
    assert len(check.calls()) == 1
    run([["0a1b2c3d", "predaj3"], ["11223344", "dsg"]])  # another set replaces the item
    assert "dsg" in check.u()["enroll-pending"] and len(check.calls()) == 2
    run([])
    assert check.u() == {} and check.book() == {} and check.state()["fleet_notices"] == {}
    assert check.tries() == 0


# -- the state the version before #189 left --------------------------------------------------------


SHOWN = {"fleet-down": [["linux-a", "unreachable", "nlmedia"]], "fleet-stale": [["win-s", "0.7.0.dev1", "v0.7.0.dev9"]],
         "fleet-no-admin": [["win-n"]], "fleet-unchecked": [["win-u", "2026-12-20T08:00:00.000+00:00"]]}


def _upgrade_from(check, notices: dict, *, booked: bool = True, boxes: tuple[str, ...] = ("linux-a",)) -> None:
    """The files and the U a run of the older version wrote: every kind of *notices* is in U."""
    old = {"state": "unreachable", "since": "2026-12-22T08:00:00.000+00:00", "detail": "x", "previous": "ok"}
    check.store_down(*boxes)
    write_private_json(check.status, {
        "checked_at": "2026-12-22T11:50:00.000+00:00", "owner_notices": True, "fleet_notices": notices,
        "machines": {name: {**old, "notified": True} for name in boxes},
    })
    if booked:
        entries = {slug: {"since": "2026-12-22T08:00:00.000+00:00"} for slug in notices}
        write_private_json(check.notices, {"notices": entries})
    items = {f"{check.project}|{slug}": "an old report" for slug in notices}
    (check.airuleset.parent / "footer-u.json").write_text(json.dumps(items), encoding="utf-8")


@pytest.mark.parametrize("booked", [True, False])
def test_the_first_run_after_the_upgrade_clears_u_and_reports_no_box_the_owner_saw(check, gateway, booked):
    _upgrade_from(check, SHOWN, booked=booked)
    assert set(check.u()) == set(SHOWN)
    check.after(0, gateway)

    assert check.u() == {} and check.book() == {} and check.state()["fleet_notices"] == {}
    cleared = sorted(_option(argv, "--clear-owner-notice") for argv in check.calls())
    assert cleared == sorted(SHOWN)
    assert check.tries() == 0
    assert check.state()["fleet_told"]["fleet-down"] == ["linux-a"]

    check.after(60, gateway)
    assert check.tries() == 0 and len(check.calls()) == len(SHOWN)  # nothing is cleared twice


def test_after_the_upgrade_a_box_the_owner_did_not_see_is_news(check, gateway):
    _upgrade_from(check, SHOWN, boxes=("linux-a", "linux-b"))  # b went down after the last delivered item
    check.after(0, gateway)
    [text] = check.told()
    assert "linux-b" in text and "linux-a" not in text


@pytest.mark.parametrize("booked", [True, False])
def test_a_clear_that_fails_after_the_upgrade_is_retried(check, gateway, monkeypatch, booked):
    _upgrade_from(check, {"fleet-down": SHOWN["fleet-down"]}, booked=booked)
    monkeypatch.setenv("FAKE_CLEAR_EXIT", "1")
    check.after(0, gateway)
    assert set(check.u()) == {"fleet-down"}
    monkeypatch.delenv("FAKE_CLEAR_EXIT")
    check.after(10, gateway)
    assert check.u() == {} and check.book() == {} and check.state()["fleet_notices"] == {}
    assert check.tries() == 0


def test_a_first_run_that_cannot_reach_u_keeps_both_lists_for_the_next(check, gateway, monkeypatch):
    _upgrade_from(check, SHOWN)
    monkeypatch.delenv("FAKE_NOTIFY_OWNER_NOTICE")  # one run where `notify --help` lacks the flag
    check.after(0, gateway)
    assert set(check.u()) == set(SHOWN)
    monkeypatch.setenv("FAKE_NOTIFY_OWNER_NOTICE", "1")
    check.after(10, gateway)
    assert check.u() == {} and check.tries() == 0


@pytest.mark.parametrize("told", ["x", [], {"fleet-down": "linux-a"}, {"fleet-down": [["linux-a"], 5]}, {"x": ["y"]}])
def test_a_hand_edited_list_of_told_boxes_never_breaks_the_run(check, gateway, told):
    _upgrade_from(check, {})
    write_private_json(check.status, {**check.state(), "fleet_told": told})
    check.after(0, gateway)
    assert len(check.told()) == 1 and check.state()["fleet_told"]["fleet-down"] == ["linux-a"]


def test_one_kind_that_fails_does_not_stop_the_others(monkeypatch):
    def broken(machines, host):
        raise RuntimeError("boom")

    monkeypatch.setattr(fleet_notice, "_down", broken)
    machines = {"win-a": {"state": "401", "since": "x", "detail": "x", "no_admin": {"since": "x", "notified": False}}}
    status = {"machines": machines, fleet_notice.TOLD_KEY: {}, fleet_notice.STATUS_KEY: {}}
    told = []
    assert fleet_notice.reconcile(status, None, lambda text: told.append(text) or True, "dev1") is False
    assert len(told) == 1 and "admin" in told[0]
    assert status[fleet_notice.TOLD_KEY] == {"fleet-down": [], "fleet-no-admin": ["win-a"], "fleet-unchecked": [],
                                             "fleet-stale": []}
