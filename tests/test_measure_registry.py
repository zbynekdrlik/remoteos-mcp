"""Reading the measurement registry (#151): other accounts write it, so it is untrusted input.

Real files under ``tmp_path``. A bad file, folder or account affects only itself, nothing is
followed or waited for, and each problem is logged once, without a value from the file.
"""

from __future__ import annotations

import json
import logging
import os
import threading
import tracemalloc

import pytest
from measure_harness import DECISION, Clock, MeasureDir

from remoteos.gateway import measure_registry
from remoteos.gateway.measure_registry import (
    MeasureRegistry,
    ProblemLog,
    Window,
    machine_host,
    match_boxes,
    read_registry,
)

BOX_IP = "192.0.2.10"
NOW = 1_800_000_000.0
logger = logging.getLogger("remoteos.test.measure")


@pytest.fixture
def measure(tmp_path):
    return MeasureDir(tmp_path / "measure")


@pytest.fixture
def problems(caplog):
    caplog.set_level("DEBUG", logger="remoteos")
    return ProblemLog(logger)


def _read(measure, problems):
    """In a thread with a limit: a reader that waits for a FIFO fails the test, it does not hang it."""
    result: list = []
    thread = threading.Thread(target=lambda: result.append(read_registry(measure.root, problems)), daemon=True)
    thread.start()
    thread.join(timeout=10)
    assert result, "reading the registry hung or raised"
    return result[0]


def _holders(registry, host=BOX_IP, now=NOW):
    at_host = registry.windows_at({host}).get(host, {})
    return {account: window.box for account, window in at_host.items() if window.until > now}


def _good(measure):
    measure.declare("good", {"rig-a": [BOX_IP]})
    measure.window("good", "rig-a", NOW + 60)


# -- the format ----------------------------------------------------------------------------


def test_addresses_of_every_account_are_merged_and_the_folder_is_the_account(measure, problems, caplog):
    measure.declare("alpha", {"rig-a": ["192.0.2.10"]})
    measure.declare("beta", {"rig-a": ["Rig-A.Example."], "rig-b": ["2001:DB8:0::1", "[2001:db8::2]"]})
    measure.window("alpha", "rig-a", NOW + 60, account="somebody-else", box="rig-b")

    registry = _read(measure, problems)

    assert registry.boxes == {
        "rig-a": frozenset({"192.0.2.10", "rig-a.example"}),
        "rig-b": frozenset({"2001:db8::1", "2001:db8::2"}),
    }
    # the folder name is the account and the file name is the box, whatever the fields say
    assert _holders(registry) == {"alpha": "rig-a"}
    assert _holders(registry, "rig-a.example") == {"alpha": "rig-a"}
    assert _holders(registry, "2001:db8::1") == {}
    assert caplog.text == ""


@pytest.mark.parametrize(
    ("until", "fields", "held"),
    [
        (NOW + 1, {}, True),
        (NOW, {}, False),
        (NOW - 1, {}, False),
        (int(NOW) + 1, {}, True),
        (NOW + 60, {"state": "closed"}, False),
        (NOW + 60, {"state": "OPEN"}, False),
    ],
)
def test_a_window_is_open_by_its_state_and_until(measure, problems, caplog, until, fields, held):
    measure.declare("alpha", {"rig-a": [BOX_IP]})
    measure.window("alpha", "rig-a", until, **fields)

    assert _holders(_read(measure, problems)) == ({"alpha": "rig-a"} if held else {})
    assert caplog.text == ""  # an expired or closed window is normal, not a problem


def test_one_box_held_by_several_accounts(measure, problems):
    measure.declare("alpha", {"rig-a": [BOX_IP]})
    measure.window("alpha", "rig-a", NOW + 60)
    measure.window("beta", "rig-a", NOW + 60)
    measure.window("gamma", "rig-a", NOW - 60)

    assert _holders(_read(measure, problems)) == {"alpha": "rig-a", "beta": "rig-a"}


def test_an_account_holding_a_machine_under_several_names_counts_once(measure, problems):
    names = [f"rig-{i}" for i in range(20)]
    measure.declare("alpha", {name: [BOX_IP] for name in names})
    for name in names:
        measure.window("alpha", name, NOW + 60)

    assert len(_holders(_read(measure, problems))) == 1


def test_no_windows_or_boxes_yet_is_not_a_problem(measure, problems, caplog):
    measure.account("alpha")

    registry = _read(measure, problems)

    assert (registry.boxes, registry.windows) == ({}, ())
    assert caplog.text == ""


def test_a_missing_root_is_logged_and_empty(tmp_path, problems, caplog):
    registry = read_registry(tmp_path / "nothing-here", problems)

    assert (registry.boxes, registry.windows) == ({}, ())
    assert "cannot be read" in caplog.text


def test_an_unreadable_root_is_logged_and_empty(measure, problems, caplog):
    _good(measure)
    measure.root.chmod(0)
    try:
        registry = _read(measure, problems)
    finally:
        measure.root.chmod(0o755)

    assert (registry.boxes, registry.windows) == ({}, ())
    assert "cannot be read" in caplog.text


# -- hostile files: only the bad file is lost ------------------------------------------------


@pytest.mark.parametrize(
    "content",
    [
        b"",
        b"{",
        b"\xff\xfe{}",
        b"[]",
        b"null",
        b'"open"',
        b"[" * 60_000,
        b'{"state": "open"}',
        b'{"state": ["open"], "until": 99999999999}',
        b'{"state": "open", "until": "99999999999"}',
        b'{"state": "open", "until": true}',
        b'{"state": "open", "until": null}',
        b'{"state": "open", "until": [99999999999]}',
        b'{"state": "open", "until": NaN}',
        b'{"state": "open", "until": Infinity}',
        b'{"state": "open", "until": 1e999}',
        b'{"state": "open", "until": 1' + b"0" * 400 + b"}",
        b'{"state": "open", "until": 1' + b"0" * 5000 + b"}",
        b'{"state": "open", "until": 99999999999, "x": "' + b"a" * 2_000_000 + b'"}',
        b'{"state": "open", "until": 99999999999}' + b" " * 2_000_000,  # still valid JSON when cut off
    ],
)
def test_a_bad_window_file_is_ignored_alone_and_logged_once(measure, problems, caplog, content):
    _good(measure)
    measure.window("evil", "rig-a", NOW + 60).write_bytes(content)
    measure.window("evil", "rig-b", NOW + 60)

    for _ in range(3):
        registry = _read(measure, problems)

    assert _holders(registry) == {"good": "rig-a"}
    assert {(w.account, w.box) for w in registry.windows} == {("good", "rig-a"), ("evil", "rig-b")}
    [record] = caplog.records  # three reads, one line
    assert "evil" in record.getMessage() and "rig-a.json" in record.getMessage()
    assert "99999999999" not in caplog.text and DECISION not in caplog.text


@pytest.mark.parametrize("content", ["{", "[]", '{"boxes": []}', '{"other": {}}', " " * 2_000_000 + '{"boxes": {}}'])
def test_a_boxes_file_that_cannot_be_read_is_ignored_alone_and_logged_once(measure, problems, caplog, content):
    _good(measure)
    measure.declare("evil", {}).write_text(content, encoding="utf-8")

    for _ in range(3):
        registry = _read(measure, problems)

    assert registry.boxes == {"rig-a": frozenset({BOX_IP})}
    assert _holders(registry) == {"good": "rig-a"}
    [record] = caplog.records
    assert "evil" in record.getMessage() and "boxes.json" in record.getMessage()


@pytest.mark.parametrize(
    "bad",
    [
        '"rig-x": []',
        '"rig-x": {"owner": "p"}',
        '"rig-x": {"addresses": "192.0.2.66"}',
        '"rig-x": {"addresses": []}',
        '"rig-x": {"addresses": [192]}',
        '"rig-x": {"addresses": ["192.0.2.65", ""]}',
        '"rig-x": {"addresses": ["192.0.2.66 "]}',
        '"rig-x": {"addresses": ["192.0.2.66\\n"]}',
        '"rig-x": {"addresses": ["\\ud800"]}',
        '"Rig\\nX": {"addresses": ["192.0.2.66"]}',
        '"rig-x\\n": {"addresses": ["192.0.2.66"]}',
    ],
)
def test_a_bad_box_costs_only_itself_and_is_logged_once(measure, problems, caplog, bad):
    """A window on a good box of the same file must still be seen."""
    path = measure.declare("alpha", {})
    path.write_text('{"boxes": {%s, "rig-a": {"addresses": ["192.0.2.10"]}}}' % bad, encoding="utf-8")
    measure.window("alpha", "rig-a", NOW + 60)

    for _ in range(3):
        registry = _read(measure, problems)

    assert registry.boxes == {"rig-a": frozenset({BOX_IP})}
    assert _holders(registry) == {"alpha": "rig-a"}
    [record] = caplog.records
    assert "alpha" in record.getMessage() and "boxes.json" in record.getMessage()
    assert "192.0.2" not in caplog.text and "\n" not in record.getMessage()


def test_files_airuleset_accepts_are_accepted(measure, problems, caplog):
    """Far more than the 17 boxes on dev1 today: 250 boxes, one with 250 addresses, long texts."""
    many = {f"rig-{i}": [f"box-{i}.example"] for i in range(249)}
    measure.declare("alpha", {"rig-a": [BOX_IP, *(f"alias-{i}.example" for i in range(249))], **many})
    measure.window("alpha", "rig-a", NOW + 60, accept="why " * 100_000)
    for name in many:
        measure.window("alpha", name, NOW - 60, state="closed")

    registry = _read(measure, problems)

    assert len(registry.boxes) == 250 and len(registry.boxes["rig-a"]) == 250
    assert _holders(registry) == {"alpha": "rig-a"}
    assert caplog.text == ""


def test_a_box_past_the_address_limit_costs_only_itself(measure, problems, caplog, monkeypatch):
    monkeypatch.setattr(measure_registry, "MAX_ADDRESSES", 5)
    boxes = {"first": 3, "big": 6, "second": 3, "rig-a": 1}  # the limit is for all of them together
    measure.declare("alpha", {box: [f"{box}-{i}.example" for i in range(n)] for box, n in boxes.items()})
    measure.declare("beta", {"rig-b": [f"192.0.2.{i}" for i in range(20, 25)]})

    assert set(_read(measure, problems).boxes) == {"first", "rig-a", "rig-b"}
    ignored = [record.getMessage() for record in caplog.records]
    assert len(ignored) == 2 and all("alpha" in line for line in ignored)
    assert "box big" in ignored[0] and "box second" in ignored[1]


def test_boxes_past_the_limit_are_not_even_looked_at(measure, problems, caplog, monkeypatch):
    monkeypatch.setattr(measure_registry, "MAX_BOXES", 3)
    boxes = {"rig-a": {"addresses": [BOX_IP]}, **{f"bad-{i}": None for i in range(50)}}
    measure.declare("alpha", {}).write_text(json.dumps({"boxes": boxes}), encoding="utf-8")
    measure.declare("beta", {f"rig-{i}": [f"192.0.2.{i}"] for i in range(3)})

    assert set(_read(measure, problems).boxes) == {"rig-a", "rig-0", "rig-1", "rig-2"}
    assert len(caplog.records) == 3  # two bad boxes, and one line for all the rest
    assert "more than 3 boxes" in caplog.text


def test_the_bytes_read_are_limited_per_account(measure, problems, caplog, monkeypatch):
    monkeypatch.setattr(measure_registry, "MAX_ACCOUNT_BYTES", 3000)
    for i in range(5):
        measure.window("evil", f"rig-{i}", NOW + 60, accept="x" * 1000)
    _good(measure)

    registry = _read(measure, problems)

    assert [w.box for w in registry.windows if w.account == "evil"] == ["rig-0", "rig-1"]
    assert _holders(registry) == {"good": "rig-a"}
    assert "evil" in caplog.text and "rig-2.json" in caplog.text


def test_a_fifo_never_blocks(measure, problems, caplog):
    _good(measure)
    evil = measure.account("evil")
    os.mkfifo(evil / "boxes.json")
    (evil / "windows").mkdir()
    os.mkfifo(evil / "windows" / "rig-a.json")
    os.mkfifo(measure.account("evil2") / "windows")

    assert _holders(_read(measure, problems)) == {"good": "rig-a"}
    assert caplog.text.count("not a regular file") == 2
    assert "evil2" in caplog.text


def test_links_are_never_followed(measure, problems, caplog, tmp_path):
    _good(measure)
    outside = MeasureDir(tmp_path / "outside")
    outside.declare("x", {"rig-a": [BOX_IP], "rig-linked": ["192.0.2.77"]})
    outside.window("x", "rig-a", NOW + 60)

    files = measure.account("evil-files")
    (files / "boxes.json").symlink_to(outside.root / "x" / "boxes.json")
    (files / "windows").mkdir()
    (files / "windows" / "rig-a.json").symlink_to(outside.root / "x" / "windows" / "rig-a.json")
    (measure.account("evil-dir") / "windows").symlink_to(outside.root / "x" / "windows")
    (measure.root / "evil-account").symlink_to(outside.root / "x")

    registry = _read(measure, problems)

    assert registry.boxes == {"rig-a": frozenset({BOX_IP})}
    assert _holders(registry) == {"good": "rig-a"}
    assert "evil-files" in caplog.text and "evil-dir" in caplog.text


def test_a_folder_where_a_file_should_be_is_a_problem_of_that_account_only(measure, problems, caplog):
    _good(measure)
    (measure.account("evil") / "boxes.json").mkdir()
    (measure.account("evil") / "windows").write_text("x")

    assert _holders(_read(measure, problems)) == {"good": "rig-a"}
    assert "evil" in caplog.text


def test_bad_files_leave_no_open_file_behind(measure, problems):
    """The gateway reads every few seconds for months: one leaked descriptor per read stops it."""
    _good(measure)
    evil = measure.account("evil")
    (evil / "boxes.json").mkdir()
    (evil / "windows").mkdir()
    (evil / "windows" / "rig-a.json").mkdir()
    os.mkfifo(evil / "windows" / "rig-b.json")
    (evil / "windows" / "rig-c.json").write_text("{")
    (evil / "windows" / "rig-d.json").symlink_to("/dev/null")
    before = len(os.listdir("/proc/self/fd"))

    for _ in range(5):
        read_registry(measure.root, problems)

    assert len(os.listdir("/proc/self/fd")) == before


def test_an_unreadable_file_is_a_problem_of_that_file_only(measure, problems, caplog):
    _good(measure)
    measure.window("evil", "rig-a", NOW + 60).chmod(0)
    measure.window("evil", "rig-b", NOW + 60)

    registry = _read(measure, problems)

    assert {(w.account, w.box) for w in registry.windows} == {("good", "rig-a"), ("evil", "rig-b")}
    assert "Permission denied" in caplog.text


def test_too_many_files_cost_only_the_account_that_made_them(measure, problems, caplog):
    _good(measure)
    for i in range(measure_registry.MAX_WINDOWS + 1):
        measure.window("evil", f"rig-{i}", NOW + 60)
    litter = measure.account("litter") / "windows"
    litter.mkdir()
    for i in range(measure_registry.MAX_ENTRIES + 1):
        (litter / f".tmp.{i}").touch()

    registry = _read(measure, problems)

    assert {w.account for w in registry.windows} == {"good"}
    assert len(caplog.records) == 2
    assert "evil" in caplog.text and "litter" in caplog.text


def test_names_that_are_no_account_or_box_are_ignored(measure, problems, caplog):
    _good(measure)
    for name in ("Upper", ".hidden", "with space", "new\nline"):
        measure.window(name, "rig-a", NOW + 60)
    windows = measure.account("good") / "windows"
    for name in (".rig-a.json.x1y2", "rig-b.json.bak", "Rig.json", "rig\n.json", ".json"):
        (windows / name).write_text("{")
    (measure.root / "a-file").write_text("x")

    assert {(w.account, w.box) for w in _read(measure, problems).windows} == {("good", "rig-a")}
    assert caplog.text == ""


# -- the problem log -------------------------------------------------------------------------


def test_a_problem_that_flaps_is_not_logged_again_until_it_was_gone_for_an_hour(caplog):
    clock = Clock()
    log = ProblemLog(logger, monotonic=clock.monotonic)
    for reason in ("not valid JSON", "not a regular file") * 3:  # one key per file, whatever the reason
        log.report("evil", "boxes.json", reason)
        clock.pass_time(1800)  # there again and again, never gone for an hour
    assert len(caplog.records) == 1

    clock.pass_time(3600)
    log.report("evil", "boxes.json", "not valid JSON")
    assert len(caplog.records) == 2


def test_a_note_about_a_box_does_not_hide_a_later_error_about_it(caplog):
    caplog.set_level("INFO", logger="remoteos")
    log = ProblemLog(logger)
    log.report("alpha", "box rig-a", "matches no machine", logging.INFO)
    log.report("alpha", "box rig-a", "matches several machines", logging.ERROR)
    assert [r.levelno for r in caplog.records] == [logging.INFO, logging.ERROR]


def test_one_account_cannot_flood_the_log_or_hide_another_accounts_problem(caplog):
    log = ProblemLog(logger)
    for i in range(500):
        log.report("evil", f"windows/rig-{i}.json", "not valid JSON")
    flooded = len(caplog.records)
    log.report("other", "boxes.json", "not valid JSON")

    assert flooded <= measure_registry.MAX_PROBLEMS + 1
    assert len(caplog.records) == flooded + 1
    assert "other" in caplog.records[-1].getMessage()


# -- matching --------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("url", "host"),
    [
        ("http://192.0.2.10:8092/mcp", "192.0.2.10"),
        ("http://Box.Example.:8092/mcp", "box.example"),
        ("http://[2001:DB8:0:0::1]:8092/mcp", "2001:db8::1"),
        ("http://[::ffff:192.0.2.10]:8092/mcp", "192.0.2.10"),
        ("http://[bad/mcp", None),
        ("not a url", None),
    ],
)
def test_machine_host_is_normalised_like_a_declared_address(url, host):
    assert machine_host(url) == host


def test_the_window_that_ends_last_counts_unless_it_ends_too_late():
    """One window per account and address, so a short or a far-off one must not hide the one that counts."""
    registry = _registry(alpha={name: [BOX_IP] for name in ("a-short", "b-long", "c-far")})
    windows = tuple(Window("alpha", box, NOW + s) for box, s in (("a-short", 10), ("b-long", 100), ("c-far", 10**6)))
    registry = MeasureRegistry(registry.declared, windows)

    assert registry.windows_at({BOX_IP})[BOX_IP]["alpha"].box == "c-far"
    assert registry.windows_at({BOX_IP}, NOW + 3600)[BOX_IP]["alpha"].box == "b-long"
    assert registry.windows_at({"192.0.2.99"}) == {}


class _Name(str):
    """A box name that counts how often names are compared, which is the work of a sort."""

    compared = 0
    __hash__ = str.__hash__

    def __lt__(self, other):
        type(self).compared += 1
        return str.__lt__(self, other)


def test_matching_many_names_for_one_machine_sorts_them_once(problems, monkeypatch):
    work = []
    for count in (100, 1000):
        registry = MeasureRegistry(tuple(("evil", _Name(f"box-{i}"), BOX_IP) for i in range(count)))
        _Name.compared = 0
        assert match_boxes(registry, {"win-a": f"http://{BOX_IP}:8092/mcp"}, problems) == {}
        work.append(_Name.compared)

    assert work[1] < 20 * work[0]  # ten times the names: not a hundred times the work
    assert work[1] < 30_000


def test_full_accounts_stay_far_below_the_gateways_memory_limit(measure, problems):
    """Every account at its limits, with long names and addresses. The gateway has 512 MB, and needs
    about 95 MB at rest and 320 MB for large replies. A new read overlaps the old one, so measure both."""
    addresses = measure_registry.MAX_ADDRESSES
    for n in range(measure_registry.MAX_ACCOUNTS):
        boxes = {f"box-{n}-{i}-" + "x" * 45: [f"a{n}-{i}-" + "y" * 220] for i in range(addresses)}
        measure.declare(f"account-{n}", boxes)
    hosts = {f"host-{i}" for i in range(100)}
    tracemalloc.start()
    try:
        kept = []
        for _ in range(2):
            declared = read_registry(measure.root, problems).declared
            names = [(account, "w" * 55 + str(i)) for account in range(measure_registry.MAX_ACCOUNTS)
                     for i in range(measure_registry.MAX_WINDOWS)]
            windows = tuple(Window(f"account-{account}", box, NOW) for account, box in names)
            registry = MeasureRegistry(declared, windows)
            kept.append((registry, registry.windows_at(hosts)))
        peak = tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()

    assert len(registry.boxes) == addresses * measure_registry.MAX_ACCOUNTS
    assert peak < 90 * 1024 * 1024, f"{peak / 1024 / 1024:.0f} MiB"


def _registry(**accounts):
    """``alpha={"rig-a": ["192.0.2.1"]}``: what each account declares."""
    pairs = [(account, box, address) for account, boxes in accounts.items() for box, found in boxes.items()
             for address in found]
    return MeasureRegistry(tuple(pairs))


@pytest.mark.parametrize("flood", ["unmatched", "several machines", "several boxes"])
def test_one_accounts_boxes_never_hide_another_accounts_match_problem(problems, caplog, flood):
    urls = {"win-a": "http://192.0.2.1:8092/mcp", "win-b": "http://192.0.2.2:8092/mcp",
            "win-c": "http://192.0.2.3:8092/mcp"}
    addresses = {"unmatched": ["192.0.2.99"], "several machines": ["192.0.2.1", "192.0.2.3"],
                 "several boxes": ["192.0.2.1"]}[flood]
    for i in range(50):
        evil = {f"junk-{i}-{n}": addresses for n in range(10)}
        match_boxes(_registry(evil=evil), urls, problems)
    assert len(caplog.records) <= 2 * (measure_registry.MAX_PROBLEMS + 1)
    caplog.clear()
    good = {"lost": ["192.0.2.98"], "two": ["192.0.2.2", "192.0.2.3"], "name-a": ["192.0.2.1"],
            "name-b": ["192.0.2.1"]}
    match_boxes(_registry(good=good), urls, problems)

    text = "\n".join(r.getMessage() for r in caplog.records if " good: " in r.getMessage())
    assert all(f"box {box}" in text for box in good)


def test_only_a_one_to_one_match_counts_and_the_rest_is_a_configuration_error(problems, caplog):
    registry = _registry(
        alpha={"rig-one": ["192.0.2.1", "192.0.2.101"], "rig-none": ["192.0.2.2"],
               "rig-twice": ["192.0.2.3", "192.0.2.4"], "alias-a": ["192.0.2.5"]},
        beta={"alias-b": ["192.0.2.5"]},
    )
    urls = {
        "win-one": "http://192.0.2.1:8092/mcp",
        "win-three": "http://192.0.2.3:8092/mcp",
        "win-four": "http://192.0.2.4:8092/mcp",
        "win-five": "http://192.0.2.5:8092/mcp",
        "win-elsewhere": "http://192.0.2.9:8092/mcp",
    }
    for _ in range(3):
        assert match_boxes(registry, urls, problems) == {"rig-one": "win-one"}

    errors = [r.getMessage() for r in caplog.records if r.levelno == logging.ERROR]
    assert len(errors) == 3
    for account, box in (("alpha", "alias-a"), ("beta", "alias-b")):  # each under its own account
        [error] = [e for e in errors if f" {account}: box {box}" in e]
        assert all(name in error for name in ("win-five", "alias-a", "alias-b"))
    assert any("rig-twice" in e and "win-three" in e and "win-four" in e for e in errors)
    [unmatched] = [r.getMessage() for r in caplog.records if r.levelno < logging.ERROR]
    assert "rig-none" in unmatched
    assert "192.0.2" not in caplog.text
