"""The fleet kinds (#102): ONE text per kind, never split, and which boxes are news (#109, #189)."""

from __future__ import annotations

from remoteos.gateway import fleet_notice
from remoteos.gateway.messages import CHUNK_LIMIT


def _down(count: int, name_length: int) -> dict[str, dict]:
    return {
        f"win-{index:03d}-" + "x" * name_length: {
            "state": "unreachable",
            "since": "2026-11-16T08:00:00.000+00:00",
            "detail": "ConnectError: " + "y" * 200,
            "notified": False,
        }
        for index in range(count)
    }


def test_a_big_down_fleet_is_one_text_that_names_every_box():
    """A box counts as told once its report is delivered, so none may be missing from it (#189)."""
    machines = _down(60, 50)
    notice = fleet_notice.build_kind(fleet_notice.DOWN, {"machines": machines}, "dev1")
    assert notice.text.startswith("MCP brána (dev1): nefunkčné stroje (60)")
    assert all(f"• {name}: " in notice.text for name in machines) and "… a ďalších" not in notice.text
    assert sorted(notice.names) == sorted(machines)


def test_a_long_queue_of_registrations_is_one_u_item_that_says_how_many_more():
    pending = [[f"{index:08x}", "predaj-" + "x" * 50] for index in range(60)]
    notice = fleet_notice.build_kind(fleet_notice.ENROLL, {fleet_notice.PENDING_KEY: pending}, "dev1")
    assert len(notice.text) <= CHUNK_LIMIT
    shown = notice.text.count("\n• ")
    assert 0 < shown < 60 and f"… a ďalších {60 - shown}" in notice.text
    assert len(notice.names) == 60  # all of them count


def test_a_short_down_fleet_lists_every_box_with_state_and_since():
    machines = _down(3, 1)
    machines["linux-b"] = {"state": "401", "since": "2026-11-15T07:30:00.000+00:00", "detail": "HTTP 401"}
    notice = fleet_notice.build_kind(fleet_notice.DOWN, {"machines": machines}, "dev1")
    assert "… a ďalších" not in notice.text
    assert "• linux-b: odmieta kľúč (401) (od 2026-11-15 08:30) — HTTP 401" in notice.text
    assert fleet_notice.KEY_HINT in notice.text


def test_nothing_open_builds_no_notice_and_no_open_slug():
    machines = {"linux-a": {"state": "ok", "since": "x", "detail": "ok"}}
    status = {"machines": machines}
    assert all(fleet_notice.build_kind(slug, status, "dev1") is None for slug in fleet_notice.KINDS)
    assert fleet_notice.open_in(status) == set()


# -- only a box not told before is news (#109, #189), and only another SET of registrations ---------


class _Recorder:
    def __init__(self) -> None:
        self.sent: list[tuple[str, str | None]] = []

    def __call__(self, body: str, notice: str | None = None, record: dict | None = None) -> bool:
        self.sent.append((body, notice))
        return True


def _status(machines: dict[str, dict], told: dict) -> dict:
    return {"machines": machines, fleet_notice.TOLD_KEY: told}


def _stale_box(version: str) -> dict:
    return {"state": "ok", "since": "x", "detail": "ok", "version": version,
            "drift": {"stable": "0.7.0.dev50", "since": "2026-11-01", "notified": True}}


def test_the_down_boxes_the_owner_was_shown_are_not_news_whatever_the_fingerprint_format_or_state():
    machines = _down(2, 1)
    names = sorted(machines)
    old_format = [[name, "unreachable"] for name in names]  # a fingerprint written by an older version
    machines[names[0]]["state"] = "401"  # same box, another state
    machines[names[0]]["org"] = "nlmedia"  # and an org the old fingerprint never had
    before = {fleet_notice.STATUS_KEY: {fleet_notice.DOWN: old_format}}
    status = _status(machines, fleet_notice.told_before(before))
    send, tell = _Recorder(), _Recorder()

    assert fleet_notice.reconcile(status, send, tell, "dev1") is None
    assert send.sent == tell.sent == []
    assert status[fleet_notice.TOLD_KEY][fleet_notice.DOWN] == names
    assert all(r["notified"] for r in machines.values())


def test_only_the_new_box_of_a_changed_down_set_is_told():
    machines = _down(2, 1)
    names = sorted(machines)
    status = _status(machines, {fleet_notice.DOWN: [names[0]]})
    send, tell = _Recorder(), _Recorder()
    assert fleet_notice.reconcile(status, send, tell, "dev1") is True
    [(body, _)] = tell.sent
    assert body.startswith("MCP brána (dev1): nefunkčné stroje (1)")
    assert names[1] in body and names[0] not in body and send.sent == []


def test_the_same_stale_boxes_on_a_newer_version_are_not_logged_again_but_a_new_box_is(caplog):
    status = _status({"linux-a": _stale_box("0.7.0.dev45")}, {fleet_notice.STALE: ["linux-a"]})  # still behind
    send = _Recorder()
    assert fleet_notice.reconcile(status, send, send, "dev1") is None and caplog.records == []

    status["machines"]["linux-b"] = _stale_box("0.7.0.dev41")
    assert fleet_notice.reconcile(status, send, send, "dev1") is None and send.sent == []  # nobody is told
    [record] = caplog.records
    assert "linux-b" in record.getMessage() and "linux-a" not in record.getMessage()


def test_an_owed_clear_or_a_hand_edited_fingerprint_is_sent_again():
    for known in ([], [["0a1b2c3d"], "x"], "junk"):
        status = {"machines": {}, fleet_notice.PENDING_KEY: [["0a1b2c3d", "predaj3"]],
                  fleet_notice.STATUS_KEY: {fleet_notice.ENROLL: known}}
        send, tell = _Recorder(), _Recorder()
        assert fleet_notice.reconcile(status, send, tell, "dev1") is True, known
        assert len(send.sent) == 1 and tell.sent == []


# -- a failed install that reached the enrollment endpoint (#230) -------------------------------------


def test_a_failed_install_is_told_to_the_session_once():
    """The first one lay unread for half an hour: nobody looks at a log nobody was told of."""
    told: list[str] = []
    failed = {"33851e83": {"hostname": "newbox", "os": "windows", "exit": "1", "source": "198.51.100.7"}}
    status = {"machines": {}, "checked_at": "2026-12-31T09:00:00.000+00:00", fleet_notice.FAILED_KEY: failed}
    tell = lambda text: told.append(text) or True  # noqa: E731

    assert fleet_notice.reconcile(status, None, tell, "dev1") is True
    assert len(told) == 1 and "newbox" in told[0] and "33851e83" in told[0] and "enroll-log" in told[0]
    # Anybody can post one: the session must know that before it reads the text
    assert "198.51.100.7" in told[0] and "nedôveryhodný" in told[0]

    again = {**status, fleet_notice.TOLD_KEY: fleet_notice.told_before(status)}
    assert fleet_notice.reconcile(again, None, tell, "dev1") is None
    assert len(told) == 1


def test_a_failed_install_nobody_took_is_told_on_the_next_run():
    failed = {"33851e83": {"hostname": "newbox", "os": "windows", "exit": "1"}}
    status = {"machines": {}, fleet_notice.FAILED_KEY: failed}
    assert fleet_notice.reconcile(status, None, lambda text: False, "dev1") is False
    assert fleet_notice.told_before(status)[fleet_notice.INSTALL] == []
    assert fleet_notice.open_in(status) == set()  # never a question to the owner
