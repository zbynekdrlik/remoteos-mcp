"""``remoteos-call put`` / ``get`` on a bad line (#180): retry, resume, ranged reads.

The real stack of ``test_cli_call`` (a real server behind a real gateway). A dropped chunk is made
at ``cli_call._run``, the network boundary every transfer call goes through: either the call never
reaches the machine, or it runs there and its reply is lost (the case a blind retry gets wrong).
The pure checks fake the replies there too (``remote``), like ``test_cli_put_and_shell_fields``.
"""

from __future__ import annotations

import hashlib
import secrets

import pytest
import test_cli_call
from fastmcp.client.client import CallToolResult
from mcp.types import TextContent

from remoteos import cli_call

# the real stack and its fixtures, shared with test_cli_call (one stack per module)
stack = test_cli_call.stack
run = test_cli_call.run
fleet_run = test_cli_call.fleet_run
_restore_process_wide_cli_settings = test_cli_call._restore_process_wide_cli_settings
MACHINE = test_cli_call.MACHINE

_M = cli_call.Machine("linux-x", "http://127.0.0.1:9/mcp")


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _dropped(message: str = "linux-cli-test: connection closed before the reply") -> cli_call.CallFailed:
    return cli_call.CallFailed(126, message, retryable=True)


@pytest.fixture(autouse=True)
def _no_backoff_wait(monkeypatch):
    monkeypatch.setattr(cli_call, "RETRY_BACKOFF_S", (0, 0, 0, 0, 0))


@pytest.fixture
def small_chunks(monkeypatch):
    monkeypatch.setattr(cli_call, "PUT_CHUNK_BYTES", 100_000)
    monkeypatch.setattr(cli_call, "GET_CHUNK_BYTES", 100_000)


@pytest.fixture
def small_blocks(monkeypatch, small_chunks):
    monkeypatch.setattr(cli_call, "GET_BLOCK_BYTES", 200_000)


@pytest.fixture
def files(tmp_path):
    """A remote file of 650 000 bytes, its bytes, and where the get goes."""
    payload = secrets.token_bytes(650_000)
    remote = tmp_path / "remote.bin"
    remote.write_bytes(payload)
    return payload, remote, tmp_path / "back.bin"


class Cut:
    """Wrap the real ``_run``: the Nth call of *tool* fails, before or after it reached the machine."""

    def __init__(self, monkeypatch, tool: str, nth: int, after: bool = False, error=None, times: int = 1):
        self.real = cli_call._run
        self.tool, self.nth, self.after, self.times = tool, nth, after, times
        self.error = error or _dropped
        self.seen = 0
        self.calls: list[tuple[str, dict]] = []
        monkeypatch.setattr(cli_call, "_run", self)

    def __call__(self, machine, tool, arguments, wait_s):
        self.calls.append((tool, dict(arguments)))
        if tool == self.tool:
            self.seen += 1
            if self.nth <= self.seen < self.nth + self.times:
                if self.after:
                    self.real(machine, tool, arguments, wait_s)  # it ran; only the reply is lost
                raise self.error()
        return self.real(machine, tool, arguments, wait_s)

    def tools(self) -> list[str]:
        return [tool for tool, _ in self.calls]


# -- put ------------------------------------------------------------------------------------------


@pytest.mark.parametrize("after", [False, True], ids=["never-arrived", "reply-lost"])
def test_a_dropped_chunk_is_retried_and_the_put_succeeds(run, tmp_path, monkeypatch, small_chunks, after):
    payload = secrets.token_bytes(450_000)
    local = tmp_path / "payload.bin"
    local.write_bytes(payload)
    remote = tmp_path / "remote.bin"
    cut = Cut(monkeypatch, "FileUpload", nth=3, after=after)
    ran = run(MACHINE, "put", str(local), str(remote))
    assert ran.code == 0, ran.stderr
    assert remote.read_bytes() == payload  # a chunk that landed is never appended twice
    assert "retry 1 of 5" in ran.stderr
    assert not (tmp_path / "remote.bin.part").exists()
    uploads = [args for tool, args in cut.calls if tool == "FileUpload"]
    assert uploads[0]["append"] is False and all(u["append"] for u in uploads[1:])  # never from zero


def test_a_killed_put_resumes_where_it_stopped(run, tmp_path, monkeypatch, small_chunks):
    payload = secrets.token_bytes(450_000)
    local = tmp_path / "payload.bin"
    local.write_bytes(payload)
    remote = tmp_path / "remote.bin"
    remote.write_bytes(b"the old content")
    killed = Cut(monkeypatch, "FileUpload", nth=3, error=lambda: cli_call.CallFailed(126, "killed"))
    assert run(MACHINE, "put", str(local), str(remote)).code == 126  # not retryable: the run ends
    assert remote.read_bytes() == b"the old content"
    assert (tmp_path / "remote.bin.part").stat().st_size == 200_000

    assert killed.seen == 3
    monkeypatch.setattr(cli_call, "_run", killed.real)
    again = Cut(monkeypatch, "none", nth=1)  # records only
    ran = run(MACHINE, "put", str(local), str(remote))
    assert ran.code == 0, ran.stderr
    assert remote.read_bytes() == payload
    uploads = [args for tool, args in again.calls if tool == "FileUpload"]
    assert len(uploads) == 3  # 200 000 of 450 000 bytes were not sent again
    assert all(u["append"] for u in uploads)
    assert "resuming at 200000 of 450000 bytes" in ran.stderr


def test_a_part_that_is_not_this_file_s_prefix_is_replaced(run, tmp_path, monkeypatch, small_chunks):
    payload = secrets.token_bytes(250_000)
    local = tmp_path / "payload.bin"
    local.write_bytes(payload)
    remote = tmp_path / "remote.bin"
    (tmp_path / "remote.bin.part").write_bytes(secrets.token_bytes(100_000))  # another file's part
    cut = Cut(monkeypatch, "none", nth=1)
    ran = run(MACHINE, "put", str(local), str(remote))
    assert (ran.code, ran.stderr) == (0, "")
    assert remote.read_bytes() == payload
    uploads = [args for tool, args in cut.calls if tool == "FileUpload"]
    assert uploads[0]["append"] is False and len(uploads) == 3


def test_a_put_gives_up_after_the_bounded_attempts(run, tmp_path, monkeypatch, small_chunks):
    local = tmp_path / "payload.bin"
    local.write_bytes(secrets.token_bytes(250_000))
    remote = tmp_path / "remote.bin"
    cut = Cut(monkeypatch, "FileUpload", nth=2, times=100)
    ran = run(MACHINE, "put", str(local), str(remote))
    assert ran.code == 126
    assert ran.stderr.count("retry ") == 5
    assert ran.stderr.endswith("remoteos-call: linux-cli-test: connection closed before the reply\n")
    assert cut.seen == 7  # the first chunk, then the second one 6 times
    assert not remote.exists()


def test_progress_resets_the_attempts(run, tmp_path, monkeypatch, small_chunks):
    # every chunk fails once: 5 failures in all, but never 6 in a row without progress
    local = tmp_path / "payload.bin"
    payload = secrets.token_bytes(600_000)
    local.write_bytes(payload)
    remote = tmp_path / "remote.bin"
    real = cli_call._run
    part = tmp_path / "remote.bin.part"
    failed: set[int] = set()

    def every_chunk_once(machine, tool, arguments, wait_s):
        if tool == "FileUpload":
            offset = part.stat().st_size if part.exists() else -1
            if offset not in failed:
                failed.add(offset)
                raise _dropped()
        return real(machine, tool, arguments, wait_s)

    monkeypatch.setattr(cli_call, "_run", every_chunk_once)
    ran = run(MACHINE, "put", str(local), str(remote))
    assert ran.code == 0, ran.stderr
    assert remote.read_bytes() == payload
    assert ran.stderr.count("retry 1 of 5") == 6


def test_a_refused_call_is_never_retried(run, tmp_path, monkeypatch, small_chunks):
    local = tmp_path / "payload.bin"
    local.write_bytes(secrets.token_bytes(250_000))
    cut = Cut(
        monkeypatch, "FileUpload", nth=1, error=lambda: cli_call.CallFailed(126, "linux-cli-test: not allowed (403)")
    )
    ran = run(MACHINE, "put", str(local), str(tmp_path / "remote.bin"))
    assert (ran.code, ran.stderr) == (126, "remoteos-call: linux-cli-test: not allowed (403)\n")
    assert cut.seen == 1


# -- get ------------------------------------------------------------------------------------------


def test_get_reads_in_ranges_and_matches_the_sha256(run, tmp_path, monkeypatch, small_chunks):
    payload = secrets.token_bytes(450_000)
    remote = tmp_path / "remote.bin"
    remote.write_bytes(payload)
    back = tmp_path / "back.bin"
    cut = Cut(monkeypatch, "none", nth=1)
    ran = run(MACHINE, "get", str(remote), str(back))
    assert (ran.code, ran.stdout, ran.stderr) == (0, "", "")
    assert back.read_bytes() == payload
    reads = [args for tool, args in cut.calls if tool == "FileDownload"]
    assert [(r["offset"], r["length"]) for r in reads] == [
        (0, 100_000),
        (100_000, 100_000),
        (200_000, 100_000),
        (300_000, 100_000),
        (400_000, 50_000),
    ]
    hashes = [args for tool, args in cut.calls if tool == "FileHash"]
    assert all(0 < args["length"] <= cli_call.GET_BLOCK_BYTES for args in hashes)  # never the whole file at once
    assert cut.tools()[0] == "FileHash" and cut.tools()[-2:] == ["FileHash", "FileHash"]
    assert not (tmp_path / "back.bin.part").exists()


@pytest.mark.parametrize("after", [False, True], ids=["never-arrived", "reply-lost"])
def test_a_dropped_range_is_retried_and_the_get_succeeds(run, tmp_path, monkeypatch, small_chunks, after):
    payload = secrets.token_bytes(450_000)
    remote = tmp_path / "remote.bin"
    remote.write_bytes(payload)
    back = tmp_path / "back.bin"
    Cut(monkeypatch, "FileDownload", nth=2, after=after)
    ran = run(MACHINE, "get", str(remote), str(back))
    assert ran.code == 0, ran.stderr
    assert back.read_bytes() == payload
    assert "retry 1 of 5" in ran.stderr


def test_a_killed_get_resumes_where_it_stopped(run, tmp_path, monkeypatch, small_chunks):
    payload = secrets.token_bytes(450_000)
    remote = tmp_path / "remote.bin"
    remote.write_bytes(payload)
    back = tmp_path / "back.bin"
    back.write_bytes(b"old")
    back.chmod(0o640)
    killed = Cut(monkeypatch, "FileDownload", nth=3, error=lambda: cli_call.CallFailed(126, "killed"))
    assert run(MACHINE, "get", str(remote), str(back)).code == 126
    assert back.read_bytes() == b"old"
    assert (tmp_path / "back.bin.part").stat().st_size == 200_000

    monkeypatch.setattr(cli_call, "_run", killed.real)
    again = Cut(monkeypatch, "none", nth=1)
    ran = run(MACHINE, "get", str(remote), str(back))
    assert ran.code == 0, ran.stderr
    assert back.read_bytes() == payload
    assert back.stat().st_mode & 0o777 == 0o640  # an existing file keeps its mode, as before
    reads = [args["offset"] for tool, args in again.calls if tool == "FileDownload"]
    assert reads == [200_000, 300_000, 400_000]
    assert "resuming at 200000 of 450000 bytes" in ran.stderr


def test_a_resumed_part_that_does_not_match_is_fetched_again_once(run, tmp_path, monkeypatch, small_chunks):
    payload = secrets.token_bytes(250_000)
    remote = tmp_path / "remote.bin"
    remote.write_bytes(payload)
    back = tmp_path / "back.bin"
    (tmp_path / "back.bin.part").write_bytes(secrets.token_bytes(100_000))  # another file's start
    cut = Cut(monkeypatch, "none", nth=1)
    ran = run(MACHINE, "get", str(remote), str(back))
    assert ran.code == 0, ran.stderr
    assert back.read_bytes() == payload
    offsets = [args["offset"] for tool, args in cut.calls if tool == "FileDownload"]
    assert offsets == [0, 100_000, 200_000]  # the part is checked before anything is added to it
    assert "did not match" in ran.stderr


def test_a_file_that_changes_after_every_read_is_an_error_and_writes_nothing(run, tmp_path, monkeypatch):
    remote = tmp_path / "remote.bin"
    remote.write_bytes(secrets.token_bytes(250_000))
    back = tmp_path / "back.bin"
    real = cli_call._run

    def changes_after_the_read(machine, tool, arguments, wait_s):
        reply = real(machine, tool, arguments, wait_s)
        if tool == "FileDownload":
            remote.write_bytes(secrets.token_bytes(250_000))
        return reply

    monkeypatch.setattr(cli_call, "_run", changes_after_the_read)
    ran = run(MACHINE, "get", str(remote), str(back))
    assert ran.code == 125
    assert "sha256 mismatch" in ran.stderr
    assert not back.exists()
    assert not (tmp_path / "back.bin.part").exists()


@pytest.mark.parametrize("nth", [1, 2])
def test_a_file_rewritten_at_the_same_size_during_a_get_is_never_mixed(run, tmp_path, monkeypatch, small_blocks, nth):
    """Every block matches at its own moment, and the size stays: only the time of the change tells."""
    remote = tmp_path / "remote.bin"
    remote.write_bytes(secrets.token_bytes(450_000))
    back = tmp_path / "back.bin"
    real, hashes = cli_call._run, []

    def changes_after_a_hash(machine, tool, arguments, wait_s):
        reply = real(machine, tool, arguments, wait_s)
        if tool == "FileHash":
            hashes.append(arguments)
            if len(hashes) == nth:
                remote.write_bytes(secrets.token_bytes(450_000))
        return reply

    monkeypatch.setattr(cli_call, "_run", changes_after_a_hash)
    ran = run(MACHINE, "get", str(remote), str(back))
    if nth == 1:  # before the first byte was copied: all of it is the new file
        assert ran.code == 0, ran.stderr
        assert back.read_bytes() == remote.read_bytes()
        return
    assert ran.code == 125 and "changed while it was read" in ran.stderr
    assert not back.exists()

    monkeypatch.setattr(cli_call, "_run", real)
    assert run(MACHINE, "get", str(remote), str(back)).code == 0
    assert back.read_bytes() == remote.read_bytes()


def test_a_log_that_grows_during_a_get_gives_what_was_there_at_the_start(run, tmp_path, monkeypatch, small_blocks):
    """It is only added to, so the bytes from before are still one file: checked once more, not refused."""
    remote = tmp_path / "remote.log"
    before = secrets.token_bytes(450_000)
    remote.write_bytes(before)
    back = tmp_path / "back.log"
    real = cli_call._run

    def grows_with_every_call(machine, tool, arguments, wait_s):
        reply = real(machine, tool, arguments, wait_s)
        with remote.open("ab") as log:
            log.write(b"one more line\n")
        return reply

    monkeypatch.setattr(cli_call, "_run", grows_with_every_call)
    ran = run(MACHINE, "get", str(remote), str(back))
    assert ran.code == 0, ran.stderr
    assert back.read_bytes() == before


def test_a_check_of_a_long_part_goes_on_where_the_line_dropped(run, files, monkeypatch, small_chunks):
    payload, remote, back = files
    monkeypatch.setattr(cli_call, "GET_BLOCK_BYTES", 50_000)
    (back.parent / "back.bin.part").write_bytes(payload)
    real, asked = cli_call._run, []

    def every_fourth_call_drops(machine, tool, arguments, wait_s):
        asked.append(arguments["offset"])
        if len(asked) > 60:
            raise cli_call.CallFailed(126, "the check never ends")
        if len(asked) % 4 == 0:
            raise _dropped()
        return real(machine, tool, arguments, wait_s)

    monkeypatch.setattr(cli_call, "_run", every_fourth_call_drops)
    ran = run(MACHINE, "get", str(remote), str(back))
    assert ran.code == 0, ran.stderr
    assert back.read_bytes() == payload
    assert "resuming at 650000 of 650000 bytes" in ran.stderr
    assert len(asked) == 15 + 4  # the size, 13 blocks, the size again, and the four that dropped


def test_a_second_get_to_the_same_file_is_refused_and_hurts_nothing(run, files, monkeypatch, small_blocks):
    payload, remote, back = files
    real, second = cli_call._run, []

    def another_get_meanwhile(machine, tool, arguments, wait_s):
        if tool == "FileDownload" and arguments["offset"] == 300_000 and not second:
            second.append(None)
            second[0] = pytest.raises(cli_call.CallFailed, cli_call.run_get, machine, str(remote), back, wait_s)
        return real(machine, tool, arguments, wait_s)

    monkeypatch.setattr(cli_call, "_run", another_get_meanwhile)
    ran = run(MACHINE, "get", str(remote), str(back))
    assert ran.code == 0, ran.stderr
    assert back.read_bytes() == payload
    assert second[0].value.code == 126 and "another get is writing" in second[0].value.message


def test_a_part_that_became_the_finished_file_is_not_written(tmp_path, monkeypatch):
    """The other get renamed the part between this one's open and its lock."""
    import fcntl
    import os

    from remoteos import cli_transfer

    part, back = tmp_path / "back.bin.part", tmp_path / "back.bin"
    part.write_bytes(b"finished")
    monkeypatch.setattr(fcntl, "flock", lambda *_: os.replace(part, back))
    with pytest.raises(cli_call.CallFailed, match="another get"):
        cli_transfer._open_part(part, None)
    assert back.read_bytes() == b"finished"


def test_a_file_system_without_locks_still_takes_a_get(tmp_path, monkeypatch):
    import errno
    import fcntl
    import os

    from remoteos import cli_transfer

    def no_locks(*_):
        raise OSError(errno.ENOLCK, "no locks")

    monkeypatch.setattr(fcntl, "flock", no_locks)
    os.close(cli_transfer._open_part(tmp_path / "back.bin.part", None))


def test_a_full_disk_leaves_no_empty_part(run, files, monkeypatch):
    import errno

    from remoteos import cli_transfer

    _, remote, back = files

    def full(*_):
        raise OSError(errno.ENOSPC, "No space left on device")

    monkeypatch.setattr(cli_transfer, "_read_range", full)
    ran = run(MACHINE, "get", str(remote), str(back))
    assert ran.code == 126 and "No space left" in ran.stderr
    assert not back.exists() and not (back.parent / "back.bin.part").exists()


def test_a_get_through_the_fleet_is_not_limited_by_its_reply_cap(fleet_run, tmp_path):
    # 12 MB: one FileDownload reply would be ~32 MB of JSON, over the fleet's 20 MB per reply
    payload = secrets.token_bytes(12_000_000)
    remote = tmp_path / "big.bin"
    remote.write_bytes(payload)
    back = tmp_path / "big-back.bin"
    ran = fleet_run(MACHINE, "get", str(remote), str(back))
    assert (ran.code, ran.stderr) == (0, "")
    assert _sha256(back.read_bytes()) == _sha256(payload)


# -- blocks, checked against the machine (#212) -------------------------------------------------


def asked_ranges(cut: Cut, tool: str) -> list[tuple[int, int]]:
    return [(args["offset"], args["length"]) for name, args in cut.calls if name == tool]


def test_each_block_is_hashed_right_after_it_was_copied(run, files, monkeypatch, small_blocks):
    payload, remote, back = files
    cut = Cut(monkeypatch, "none", nth=1)
    ran = run(MACHINE, "get", str(remote), str(back))
    assert (ran.code, ran.stderr) == (0, "")
    assert back.read_bytes() == payload
    block = ["FileDownload", "FileDownload", "FileHash"]
    assert cut.tools() == ["FileHash", *block * 3, "FileDownload", "FileHash", "FileHash"]
    assert asked_ranges(cut, "FileHash")[1:] == [
        (0, 200_000), (200_000, 200_000), (400_000, 200_000), (600_000, 50_000), (650_000, 1)
    ]  # fmt: skip


def damage(monkeypatch, offset: int, times: int):
    """The reply that carries the range at *offset* has other bytes, *times* times."""
    real, done = cli_call._run, []

    def damaged(machine, tool, arguments, wait_s):
        reply = real(machine, tool, arguments, wait_s)
        if tool == "FileDownload" and arguments["offset"] == offset and len(done) < times:
            done.append(True)
            return _reply(f"base64:{arguments['length']}bytes:{'A' * (arguments['length'] * 4 // 3)}")
        return reply

    monkeypatch.setattr(cli_call, "_run", damaged)


def test_a_wrong_block_is_read_once_more(run, files, monkeypatch, small_blocks):
    payload, remote, back = files
    monkeypatch.setattr(cli_call, "GET_CHUNK_BYTES", 60_000)  # whole base64 groups, for damage()
    damage(monkeypatch, 260_000, times=1)
    cut = Cut(monkeypatch, "none", nth=1)
    ran = run(MACHINE, "get", str(remote), str(back))
    assert ran.code == 0, ran.stderr
    assert back.read_bytes() == payload
    assert ran.stderr.count("the block at 200000 did not match") == 1
    offsets = [offset for offset, _ in asked_ranges(cut, "FileDownload")]
    assert offsets.count(200_000) == 2 and offsets.count(0) == offsets.count(400_000) == 1


def test_a_block_that_is_wrong_twice_ends_the_get_and_the_good_blocks_stay(run, files, monkeypatch, small_blocks):
    payload, remote, back = files
    monkeypatch.setattr(cli_call, "GET_CHUNK_BYTES", 60_000)
    back.write_bytes(b"old")
    damage(monkeypatch, 260_000, times=2)
    ran = run(MACHINE, "get", str(remote), str(back))
    assert ran.code == 125 and "sha256 mismatch" in ran.stderr
    assert back.read_bytes() == b"old"
    assert (back.parent / "back.bin.part").read_bytes() == payload[:200_000]


def test_a_resumed_part_is_cut_back_to_the_last_block_that_matches(run, files, monkeypatch, small_blocks):
    payload, remote, back = files
    part = back.parent / "back.bin.part"
    part.write_bytes(payload[:250_000] + b"\0" + payload[250_001:500_000])
    cut = Cut(monkeypatch, "none", nth=1)
    ran = run(MACHINE, "get", str(remote), str(back))
    assert ran.code == 0, ran.stderr
    assert back.read_bytes() == payload
    assert min(offset for offset, _ in asked_ranges(cut, "FileDownload")) == 200_000
    assert "300000 bytes" in ran.stderr and "resuming at 200000 of 650000 bytes" in ran.stderr


@pytest.mark.parametrize("extra", [0, 10])
def test_a_part_as_long_as_the_file_or_longer_needs_no_new_read(run, files, monkeypatch, small_blocks, extra):
    payload, remote, back = files
    (back.parent / "back.bin.part").write_bytes(payload + b"x" * extra)
    cut = Cut(monkeypatch, "none", nth=1)
    assert run(MACHINE, "get", str(remote), str(back)).code == 0
    assert back.read_bytes() == payload
    assert "FileDownload" not in cut.tools()


@pytest.mark.parametrize("after", [False, True], ids=["never-arrived", "reply-lost"])
@pytest.mark.parametrize("nth", [1, 2, 3, 6])
def test_a_dropped_hash_call_is_retried(run, files, monkeypatch, small_blocks, nth, after):
    payload, remote, back = files
    (back.parent / "back.bin.part").write_bytes(payload[:300_000])  # so call 2 and 3 check the resumed part
    Cut(monkeypatch, "FileHash", nth=nth, after=after)
    ran = run(MACHINE, "get", str(remote), str(back))
    assert ran.code == 0, ran.stderr
    assert back.read_bytes() == payload and "retry 1 of 5" in ran.stderr


def test_a_file_that_gets_shorter_is_an_error_and_the_next_get_goes_on(run, files, monkeypatch, small_blocks):
    payload, remote, back = files
    changed = payload[:640_000]
    real = cli_call._run

    def changes_at_the_end(machine, tool, arguments, wait_s):
        if tool == "FileHash" and arguments["offset"] == len(payload):
            remote.write_bytes(changed)
        return real(machine, tool, arguments, wait_s)

    monkeypatch.setattr(cli_call, "_run", changes_at_the_end)
    ran = run(MACHINE, "get", str(remote), str(back))
    assert ran.code == 125 and "changed while it was read" in ran.stderr
    assert not back.exists()

    monkeypatch.setattr(cli_call, "_run", real)
    cut = Cut(monkeypatch, "none", nth=1)
    assert run(MACHINE, "get", str(remote), str(back)).code == 0
    assert back.read_bytes() == changed
    assert all(offset >= 600_000 for offset, _ in asked_ranges(cut, "FileDownload"))


def test_a_file_whose_size_the_system_does_not_know_is_read_the_older_way(run, tmp_path, monkeypatch):
    # /proc reports 0 bytes; the older way counts what it reads
    from pathlib import Path

    cut = Cut(monkeypatch, "none", nth=1)
    back = tmp_path / "version"
    ran = run(MACHINE, "get", "/proc/version", str(back))
    assert (ran.code, ran.stderr) == (0, "")
    assert back.read_bytes() == Path("/proc/version").read_bytes() != b""
    assert [args for tool, args in cut.calls if tool == "FileHash"][1] == {"path": "/proc/version"}


def test_an_agent_without_ranged_hashes_gets_todays_way(run, files, monkeypatch, small_blocks):
    """0.7.0.dev86 to dev97: the whole file's sha256 first, then the ranges. A resumed part that does not
    match in the end is dropped and read once more."""
    payload, remote, back = files
    (back.parent / "back.bin.part").write_bytes(secrets.token_bytes(100_000))
    real = cli_call._run
    monkeypatch.setattr(
        cli_call,
        "_run",
        lambda machine, tool, arguments, wait_s: (
            _NO_RANGED_HASH if tool == "FileHash" and "length" in arguments else real(machine, tool, arguments, wait_s)
        ),
    )
    cut = Cut(monkeypatch, "none", nth=1)
    ran = run(MACHINE, "get", str(remote), str(back))
    assert ran.code == 0, ran.stderr
    assert back.read_bytes() == payload
    assert [args for tool, args in cut.calls if tool == "FileHash"][1:] == [{"path": str(remote)}]
    offsets = [offset for offset, _ in asked_ranges(cut, "FileDownload")]
    assert (offsets[0], offsets.count(0), offsets.count(100_000)) == (100_000, 1, 2)
    assert "did not match" in ran.stderr


def test_a_part_that_is_no_file_of_ours_is_refused_and_left_alone(run, files):
    import os

    _, remote, back = files
    planted = back.parent / "back.bin.part"
    planted.mkdir()
    ran = run(MACHINE, "get", str(remote), str(back))
    assert ran.code == 126 and planted.is_dir() and not os.listdir(planted)


# -- replies a real server cannot give (faked at the boundary) ------------------------------------


def _reply(text: str, is_error: bool = False):
    return CallToolResult(
        content=[TextContent(type="text", text=text)], structured_content=None, meta=None, is_error=is_error
    )


_NO_RANGED_HASH = _reply(
    "[task:0] 1 validation error\noffset\n  Unexpected keyword argument [type=unexpected_keyword_argument]",
    is_error=True,
)


def test_a_box_without_ranges_gets_the_whole_file_as_before(monkeypatch, tmp_path):
    payload = b"hello"
    asked: list[tuple[str, dict]] = []
    replies = [
        _NO_RANGED_HASH,
        _reply(f"[task:a] sha256:{_sha256(payload)} 5 bytes"),
        _reply(
            "[task:b] 1 validation error\noffset\n  Unexpected keyword argument [type=unexpected_keyword_argument]",
            is_error=True,
        ),
        _reply("[task:c] base64:5bytes:aGVsbG8="),
    ]

    def fake_run(machine, tool, arguments, wait_s):
        asked.append((tool, dict(arguments)))
        return replies.pop(0)

    monkeypatch.setattr(cli_call, "_run", fake_run)
    back = tmp_path / "back.bin"
    assert cli_call.run_get(_M, "/r", back, 9.0) == 0
    assert back.read_bytes() == payload
    assert [tool for tool, _ in asked] == ["FileHash", "FileHash", "FileDownload", "FileDownload"]
    assert asked[1][1] == asked[3][1] == {"path": "/r"}
    assert not (tmp_path / "back.bin.part").exists()


def test_transport_failures_are_retryable_and_refusals_are_not():
    import httpx2

    machine = _M
    assert cli_call._transport_failure(httpx2.ConnectError("refused"), machine).retryable
    assert cli_call._transport_failure(httpx2.ReadTimeout("slow"), machine).retryable
    assert cli_call._transport_failure(RuntimeError("x"), machine, status=503).retryable
    for status in (401, 403, 404, 413):
        assert not cli_call._transport_failure(RuntimeError("x"), machine, status=status).retryable


def test_a_fleet_unreachable_box_is_retryable_and_not_allowed_is_not():
    unreachable = _reply("Machine 'linux-x' is unreachable through the gateway [offline]", is_error=True)
    refused = _reply("Machine 'linux-x' is not allowed for this token", is_error=True)
    assert cli_call._fleet_refusal(unreachable, _M).retryable
    assert not cli_call._fleet_refusal(refused, _M).retryable


# -- review round 1 -------------------------------------------------------------------------------


def test_a_planted_part_that_matches_a_guessable_prefix_is_replaced(run, tmp_path, monkeypatch, small_chunks):
    # another account could pre-create <remote>.part holding the file's first byte(s): never append to it
    payload = b"#" + secrets.token_bytes(250_000)
    local = tmp_path / "payload.bin"
    local.write_bytes(payload)
    remote = tmp_path / "remote.bin"
    (tmp_path / "remote.bin.part").write_bytes(payload[:1])
    cut = Cut(monkeypatch, "none", nth=1)
    ran = run(MACHINE, "put", str(local), str(remote))
    assert (ran.code, ran.stderr) == (0, "")
    assert remote.read_bytes() == payload
    uploads = [args for tool, args in cut.calls if tool == "FileUpload"]
    assert uploads[0]["append"] is False


def test_a_killed_get_over_a_private_file_leaves_a_private_part(run, tmp_path, monkeypatch, small_chunks):
    remote = tmp_path / "remote.bin"
    remote.write_bytes(secrets.token_bytes(450_000))
    back = tmp_path / "back.bin"
    back.write_bytes(b"old")
    back.chmod(0o600)
    Cut(monkeypatch, "FileDownload", nth=2, error=lambda: cli_call.CallFailed(126, "killed"))
    assert run(MACHINE, "get", str(remote), str(back)).code == 126
    assert (tmp_path / "back.bin.part").stat().st_mode & 0o777 == 0o600


def test_a_get_never_writes_through_a_planted_part_symlink(run, tmp_path):
    remote = tmp_path / "remote.bin"
    remote.write_bytes(b"remote bytes")
    victim = tmp_path / "victim"
    victim.write_bytes(b"victim")
    (tmp_path / "back.bin.part").symlink_to(victim)
    ran = run(MACHINE, "get", str(remote), str(tmp_path / "back.bin"))
    assert ran.code == 126
    assert "cannot write" in ran.stderr
    assert victim.read_bytes() == b"victim"
    assert not (tmp_path / "back.bin").exists()


def test_a_lost_reply_to_the_rename_is_checked_not_failed(run, tmp_path, monkeypatch, small_chunks):
    payload = secrets.token_bytes(250_000)
    local = tmp_path / "payload.bin"
    local.write_bytes(payload)
    remote = tmp_path / "remote.bin"
    cut = Cut(monkeypatch, "FileRename", nth=1, after=True)
    ran = run(MACHINE, "put", str(local), str(remote))
    assert ran.code == 0, ran.stderr
    assert remote.read_bytes() == payload
    assert cut.tools().count("FileRename") == 1  # the check found it done: no second rename
    assert cut.tools().count("FileUpload") == 3  # and nothing was sent again


def test_the_waits_between_tries_grow(run, tmp_path, monkeypatch, small_chunks):
    from remoteos import cli_transfer

    monkeypatch.setattr(cli_call, "RETRY_BACKOFF_S", (1, 2, 4, 8, 16))
    waits: list[float] = []
    monkeypatch.setattr(cli_transfer.time, "sleep", waits.append)
    local = tmp_path / "payload.bin"
    local.write_bytes(secrets.token_bytes(150_000))
    Cut(monkeypatch, "FileUpload", nth=1, times=100)
    assert run(MACHINE, "put", str(local), str(tmp_path / "remote.bin")).code == 126
    assert waits == [1, 2, 4, 8, 16]


def test_the_whole_file_fallback_checks_the_sha256(monkeypatch, tmp_path):
    replies = [
        _NO_RANGED_HASH,
        _reply(f"[task:a] sha256:{_sha256(b'other')} 5 bytes"),
        _reply("[task:b] offset\n  Unexpected keyword argument [type=unexpected_keyword_argument]", is_error=True),
        _reply("[task:c] base64:5bytes:aGVsbG8="),
    ]
    monkeypatch.setattr(cli_call, "_run", lambda *_: replies.pop(0))
    back = tmp_path / "back.bin"
    with pytest.raises(cli_call.CallFailed) as caught:
        cli_call.run_get(_M, "/r", back, 9.0)
    assert caught.value.code == 125
    assert caught.value.message.startswith("get: sha256 mismatch")
    assert not back.exists()


@pytest.mark.parametrize("over", [0, 1])
def test_an_old_box_is_never_asked_for_a_big_file_in_one_reply(monkeypatch, tmp_path, over):
    """#207: the whole-file fallback of a big file hung the agent and took 20 GB of the PC's memory."""
    size = 32 * 1024 * 1024 + over
    asked: list[dict] = []
    replies = [
        _NO_RANGED_HASH,
        _reply(f"[task:a] sha256:{_sha256(b'other')} {size} bytes"),
        _reply("[task:b] offset\n  Unexpected keyword argument [type=unexpected_keyword_argument]", is_error=True),
        _reply("[task:c] base64:5bytes:aGVsbG8="),
    ]

    def fake_run(machine, tool, arguments, wait_s):
        asked.append(dict(arguments))
        return replies.pop(0)

    monkeypatch.setattr(cli_call, "_run", fake_run)
    back = tmp_path / "back.bin"
    with pytest.raises(cli_call.CallFailed) as caught:
        cli_call.run_get(_M, "/r", back, 9.0)
    assert caught.value.code == 125
    assert not back.exists() and not (tmp_path / "back.bin.part").exists()
    if over:
        assert len(asked) == 3, "the whole file was asked for"
        assert "0.7.0.dev86" in caught.value.message and str(size) in caught.value.message
    else:
        assert asked[3] == {"path": "/r"}


def test_the_client_and_the_agent_have_the_same_limit_for_one_reply():
    from remoteos.tools import files

    assert cli_call.WHOLE_FILE_GET_MAX_BYTES == files.REPLY_MAX_FILE_BYTES
    assert cli_call.GET_BLOCK_BYTES == files.HASH_RANGE_MAX_BYTES


def test_python_m_cli_call_runs_put_with_the_same_exit_codes(tmp_path):
    """`python -m remoteos.cli_call` runs the file as __main__; put/get must still exit 126/125."""
    import json
    import subprocess
    import sys

    from fleet_harness import hermetic_child_env

    config = tmp_path / "mcp.json"
    config.write_text(json.dumps({"mcpServers": {"linux-x": {"type": "http", "url": "http://127.0.0.1:9/mcp"}}}))
    missing = tmp_path / "missing.bin"
    proc = subprocess.run(
        [sys.executable, "-m", "remoteos.cli_call", "--config", str(config), "linux-x", "put", str(missing), "/r"],
        env=hermetic_child_env(tmp_path),
        cwd=tmp_path,
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert (proc.returncode, proc.stderr) == (126, f"remoteos-call: cannot read {missing}: No such file or directory\n")
