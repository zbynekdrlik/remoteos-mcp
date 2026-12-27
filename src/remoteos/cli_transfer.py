"""``remoteos-call put`` / ``get``: chunked, retried and resumable (#67, #180).

A bad line used to cost the whole transfer: the first failed chunk ended a put, and the next put
started from zero; a get was one ``FileDownload`` reply, so a drop lost it all and the fleet's
reply cap (20 MB of JSON, about 7 MB of file) was the largest file a fleet-only project could get.

**One rule for retry and resume: continue from what is really there.**

- put: ``FileHash(<remote>.part)``. Its size is the offset to continue from, but only when its
  sha256 equals the sha256 of the same local prefix; anything else (no part, a longer part,
  another file's part) starts from zero, and the first chunk then replaces the part.
- get: ``<local>.part``, checked block by block (``GET_BLOCK_BYTES``) against ranged ``FileHash`` calls
  and cut back to the last block that matches (#212). Nothing reads the whole file at once: each new
  block is hashed on the machine right after it was copied, while it is still in its cache. An agent
  without ranged ``FileHash`` (before 0.7.0.dev98) gets the older way: the whole file's sha256 first.

A call that left no tool result for a transport reason (``CallFailed.retryable``: a timeout, a
closed connection, a connect error, HTTP 5xx, the fleet's "unreachable") is tried again after a
backoff, and every try starts with that resync, so a chunk that landed while its reply was lost is
never appended twice. ``TRANSFER_ATTEMPTS`` failures in a row without progress end the transfer;
a refusal (401/403/404/413) or a tool error is never retried. A killed run is resumed by the next
run with the same rule. A put ends with a whole-file sha256 check, both end with the rename.

Every remote call goes through ``cli_call._run`` (the network boundary the tests use), and the
constants are read from ``cli_call`` at call time. This module imports ``cli_call`` lazily:
``cli_call`` imports ``run_put`` / ``run_get`` from here at its end.
"""

from __future__ import annotations

import base64
import hashlib
import logging
import os
import stat
import time
from collections.abc import Callable
from pathlib import Path

try:
    import fcntl
except ImportError:  # Windows
    fcntl = None

log = logging.getLogger("remoteos.cli_transfer")

_READ_BYTES = 1024 * 1024
_NOT_FOUND = "File not found: "
_SIZE_PROBE_BYTES = 64 * 1024


def _c():
    from remoteos import cli_call

    return cli_call


def _say(text: str) -> None:
    _c()._echo(f"remoteos-call: {text}", err=True)


class _Progress:
    """How far a transfer is (for the log) and how many chunks went through: the retry count
    starts again when a chunk went through since the last failure, also after a restart from zero."""

    def __init__(self) -> None:
        self.offset = 0
        self.moves = 0

    def moved(self, offset: int) -> None:
        self.offset = offset
        self.moves += 1


def _with_retries(label: str, progress: _Progress, attempt: Callable[[], None]) -> None:
    """Run *attempt* until it returns; a retryable failure waits and tries again (bounded)."""
    c = _c()
    failures = 0
    seen = progress.moves
    while True:
        try:
            attempt()
            return
        except c.CallFailed as exc:
            if not exc.retryable:
                raise
            if progress.moves > seen:
                failures, seen = 0, progress.moves
            failures += 1
            if failures >= c.TRANSFER_ATTEMPTS:
                log.info("%s gave up after %d tries in a row", label, failures)
                raise
            delay = c.RETRY_BACKOFF_S[min(failures, len(c.RETRY_BACKOFF_S)) - 1]
            _say(f"{label}: {exc.message}; retry {failures} of {c.TRANSFER_ATTEMPTS - 1} in {delay} s")
            log.info("%s retry %d at offset %d", label, failures, progress.offset)  # never a path
            time.sleep(delay)


def _hash(machine, path: str, wait_s: float, label: str) -> tuple[str, int] | None:
    """FileHash of a remote file: (sha256, size), or None when it does not exist."""
    c = _c()
    result = c._run(machine, "FileHash", {"path": path}, wait_s)
    reply = c.result_text(result)
    if result.is_error:
        if reply.startswith(_NOT_FOUND):
            return None
        raise c._tool_failed(result)
    match = c._HASH_RE.match(reply)
    if not match:
        raise c.CallFailed(c.EXIT_TOOL_ERROR, f"{label}: unexpected FileHash reply: {reply[:200]}")
    return match.group(1), int(match.group(2))


def _digest(source, size: int | None = None) -> tuple[str, int]:
    """sha256 and size of what *source* holds from its position on, or of the next *size* bytes."""
    digest = hashlib.sha256()
    read = 0
    while (size is None or read < size) and (
        piece := source.read(_READ_BYTES if size is None else min(_READ_BYTES, size - read))
    ):
        digest.update(piece)
        read += len(piece)
    return digest.hexdigest(), read


def _local_digest(local: Path, size: int | None = None) -> tuple[str, int]:
    """sha256 and size of *local*, or of its first *size* bytes."""
    try:
        with local.open("rb") as source:
            return _digest(source, size)
    except OSError as exc:
        raise _c().CallFailed(_c().EXIT_NO_CALL, f"cannot read {local}: {exc.strerror}") from None


# -- put ------------------------------------------------------------------------------------------


def _upload_chunk(machine, path: str, chunk: bytes, wait_s: float, target: str | None) -> None:
    """The first chunk names the *target*, so the part starts with its permissions; the rest append."""
    c = _c()
    arguments: dict = {"path": path, "data_base64": base64.b64encode(chunk).decode(), "append": target is None}
    if target is not None:
        arguments["permissions_from"] = target
    result = c._run(machine, "FileUpload", arguments, wait_s)
    if result.is_error:
        if "unexpected_keyword_argument" in c.result_text(result):  # refused before anything was written
            raise c.CallFailed(
                c.EXIT_TOOL_ERROR, f"put: {machine.name} runs a server older than 0.7.0.dev43: upgrade it"
            )
        raise c._tool_failed(result)
    reply = c.result_text(result)
    match = c._UPLOAD_RE.match(reply)
    if not match:
        raise c.CallFailed(c.EXIT_TOOL_ERROR, f"put: unexpected FileUpload reply: {reply[:200]}")
    written = int(match.group(1))
    if written != len(chunk):
        raise c.CallFailed(c.EXIT_TOOL_ERROR, f"put: size mismatch, sent {len(chunk)} bytes, remote wrote {written}")


def _put_offset(machine, local: Path, local_size: int, part: str, wait_s: float) -> int:
    """Where the part on the machine lets this put continue: its size if it is this file's prefix, else 0.

    Only a whole number of chunks: a put leaves nothing else, and a small part someone else planted
    in a shared folder (one guessable byte would match) must be replaced, never appended to with
    the rest of a private file."""
    found = _hash(machine, part, wait_s, "put")
    if found is None:
        return 0
    sha256, size = found
    chunk = _c().PUT_CHUNK_BYTES
    if size == 0 or size % chunk or size > local_size or _local_digest(local, size)[0] != sha256:
        return 0
    return size


def _upload_from(machine, local: Path, remote: str, part: str, offset: int, wait_s: float, progress) -> None:
    """Send *local* from *offset* to the end; offset 0 replaces the part (an empty file still gets one)."""
    c = _c()
    append = offset > 0
    try:
        with local.open("rb") as source:
            source.seek(offset)
            while (chunk := source.read(c.PUT_CHUNK_BYTES)) or not append:
                _upload_chunk(machine, part, chunk, wait_s, None if append else remote)
                offset += len(chunk)
                progress.moved(offset)
                append = True
    except OSError as exc:
        raise c.CallFailed(c.EXIT_NO_CALL, f"cannot read {local}: {exc.strerror}") from None


def run_put(machine, local: Path, remote: str, wait_s: float) -> int:
    """Upload to ``<remote>.part`` (resumed, retried), check its size and sha256, rename it over *remote*.

    Any failure leaves *remote* as it was and keeps the part for the next put to continue.
    """
    c = _c()
    part = remote + c.PUT_SUFFIX
    sent_sha256, sent_size = _local_digest(local)  # also: a missing local file makes no call
    progress = _Progress()
    first = [True]
    tried: list = []

    def attempt() -> None:
        offset = _put_offset(machine, local, sent_size, part, wait_s)
        if offset and first[0]:
            _say(f"put: resuming at {offset} of {sent_size} bytes ({part})")
        first[0] = False
        progress.offset = offset
        _upload_from(machine, local, remote, part, offset, wait_s, progress)

    _with_retries("put", progress, attempt)
    found: list = []
    _with_retries("put", progress, lambda: found.append(_hash(machine, part, wait_s, "put")))
    if found[-1] is None:
        raise c.CallFailed(c.EXIT_TOOL_ERROR, f"put: {part} is gone, {remote} is untouched")
    sha256, size = found[-1]
    if size != sent_size:
        raise c.CallFailed(c.EXIT_TOOL_ERROR, f"put: size mismatch, sent {sent_size} bytes, {part} has {size}")
    if sha256 != sent_sha256:
        raise c.CallFailed(c.EXIT_TOOL_ERROR, f"put: sha256 mismatch on {part}, {remote} is untouched")
    _with_retries("put", progress, lambda: _rename(machine, part, remote, sent_sha256, wait_s, tried))
    return 0


def _rename(machine, part: str, remote: str, sha256: str, wait_s: float, tried: list) -> None:
    """FileRename the part over *remote*. A retry first checks whether the lost try did it."""
    c = _c()
    if tried and _hash(machine, part, wait_s, "put") is None:
        done = _hash(machine, remote, wait_s, "put")
        if done is not None and done[0] == sha256:
            return
    tried.append(True)
    result = c._run(machine, "FileRename", {"path": part, "new_path": remote}, wait_s)
    if result.is_error:
        raise c._tool_failed(result)


# -- get ------------------------------------------------------------------------------------------


class _NoRanges(Exception):
    """The machine's FileDownload takes no offset/length (older than 0.7.0.dev86)."""


class _NoRangedHash(Exception):
    """FileHash cannot check this file in blocks: the agent is older than 0.7.0.dev98, or the file system
    does not know the file's size (``/proc``, a device)."""


def _hash_range(machine, remote: str, offset: int, length: int, wait_s: float) -> tuple[str, int, tuple[int, int]]:
    """FileHash of a range: (sha256, the bytes that were there, the whole file's size and modification time)."""
    c = _c()
    result = c._run(machine, "FileHash", {"path": remote, "offset": offset, "length": length}, wait_s)
    reply = c.result_text(result)
    if result.is_error:
        if "unexpected_keyword_argument" in reply:
            raise _NoRangedHash
        raise c._tool_failed(result)
    match = c._RANGE_HASH_RE.match(reply)
    if not match:
        raise c.CallFailed(c.EXIT_TOOL_ERROR, f"get: unexpected FileHash reply: {reply[:200]}")
    return match.group(1), int(match.group(2)), (int(match.group(3)), int(match.group(4)))


def _decode_download(reply: str, label: str) -> bytes:
    c = _c()
    match = c._DOWNLOAD_RE.match(reply)
    if not match:
        raise c.CallFailed(c.EXIT_TOOL_ERROR, f"{label}: unexpected FileDownload reply: {reply[:200]}")
    declared = int(match.group(1))
    try:
        data = base64.b64decode(reply[match.end() :], validate=True)
    except ValueError as exc:
        raise c.CallFailed(c.EXIT_TOOL_ERROR, f"{label}: the FileDownload reply is not valid base64 ({exc})") from None
    if len(data) != declared:
        raise c.CallFailed(
            c.EXIT_TOOL_ERROR, f"{label}: size mismatch, remote sent {declared} bytes, received {len(data)}"
        )
    return data


def _read_range(machine, remote: str, offset: int, length: int, wait_s: float) -> bytes:
    c = _c()
    result = c._run(machine, "FileDownload", {"path": remote, "offset": offset, "length": length}, wait_s)
    if result.is_error:
        if "unexpected_keyword_argument" in c.result_text(result):
            raise _NoRanges
        raise c._tool_failed(result)
    data = _decode_download(c.result_text(result), "get")
    if len(data) != length:
        raise c.CallFailed(
            c.EXIT_TOOL_ERROR, f"get: {remote} changed while it was read ({len(data)} of {length} bytes)"
        )
    return data


def _open_part(part: Path, mode: int | None) -> int:
    """The get's part, for appending: never through a symlink, only a regular file of our own.

    Over an existing file it starts with that file's permissions (plus owner write), so a private
    file's new content never sits in a world-readable part; a new file gets ``0o666`` minus the
    umask, as ``write_atomically`` does."""
    c = _c()
    flags = os.O_CREAT | os.O_RDWR | os.O_APPEND | getattr(os, "O_NOFOLLOW", 0)
    try:
        fd = os.open(part, flags, (mode | stat.S_IWUSR) if mode is not None else 0o666)
    except OSError as exc:
        raise c.CallFailed(c.EXIT_NO_CALL, f"cannot write {part}: {exc.strerror}") from None
    info = os.fstat(fd)
    foreign = hasattr(os, "geteuid") and info.st_uid != os.geteuid()
    if not stat.S_ISREG(info.st_mode) or foreign:
        os.close(fd)
        raise c.CallFailed(c.EXIT_NO_CALL, f"refusing {part}: not a regular file of this account")
    if fcntl is not None:
        # Two gets into one part would mix their bytes. The holder may just have renamed the part into
        # place: then this is the finished file, and the lock came too late.
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            ours = os.path.samestat(info, os.stat(part, follow_symlinks=False))
        except (BlockingIOError, FileNotFoundError):
            ours = False
        except OSError as exc:  # a file system without locks: as on Windows, two gets are not noticed
            log.debug("the part could not be locked: %s", type(exc).__name__)
            ours = True
        if not ours:
            os.close(fd)
            raise c.CallFailed(c.EXIT_NO_CALL, f"another get is writing {part} right now")
    if mode is not None and hasattr(os, "fchmod"):
        os.fchmod(fd, mode | stat.S_IWUSR)
    return fd


def _download_into(machine, remote: str, part: Path, mode, size: int, wait_s: float, progress) -> None:
    """Append the rest of *remote* to *part*, from the part's own size; each range is on disk at once."""
    c = _c()
    with os.fdopen(_open_part(part, mode), "ab") as handle:
        offset = handle.seek(0, os.SEEK_END)
        progress.offset = offset
        while offset < size:
            data = _read_range(machine, remote, offset, min(c.GET_CHUNK_BYTES, size - offset), wait_s)
            handle.write(data)
            handle.flush()
            offset += len(data)
            progress.moved(offset)


def _whole_file_get(machine, remote: str, local: Path, sha256: str, wait_s: float) -> int:
    """An older machine: one FileDownload of the whole file, as before #180, now sha256-checked."""
    c = _c()
    result = c._run(machine, "FileDownload", {"path": remote}, wait_s)
    if result.is_error:
        raise c._tool_failed(result)
    data = _decode_download(c.result_text(result), "get")
    if hashlib.sha256(data).hexdigest() != sha256:
        raise c.CallFailed(
            c.EXIT_TOOL_ERROR, f"get: sha256 mismatch, {remote} changed during the get? {local} is untouched"
        )
    c.write_atomically(local, data)
    return 0


class _BlockGet:
    """One get in checked blocks. ``part[:checked]`` is known to equal the machine's file."""

    def __init__(self, machine, remote: str, local: Path, part: Path, handle, state, wait_s: float) -> None:
        self.machine, self.remote, self.local, self.wait_s = machine, remote, local, wait_s
        self.part, self.handle = part, handle  # one handle for the whole get: it holds the part's lock
        self.state, self.size = state, state[0]
        self.checked = 0
        self.checked_again = 0  # after the file changed during the get
        self.resumed = False  # the part of an earlier run has been looked at
        self.failed_at: int | None = None  # the block that did not match once already
        self.progress = _Progress()

    def copy(self) -> None:
        """Copy the rest; after a transport failure it runs again and goes on from what is there."""
        c, handle = _c(), self.handle
        if not self.resumed:
            self._check_resumed()
        have = handle.seek(0, os.SEEK_END)
        self.progress.offset = have
        while self.checked < self.size:
            end = min(self.checked + c.GET_BLOCK_BYTES, self.size)
            while have < end:
                data = _read_range(self.machine, self.remote, have, min(c.GET_CHUNK_BYTES, end - have), self.wait_s)
                handle.write(data)
                handle.flush()
                have += len(data)
                self.progress.moved(have)
            if self._matches(self.checked, end):
                self.checked = end
                self.progress.moved(end)
                continue
            handle.truncate(self.checked)
            if self.failed_at == self.checked:
                raise c.CallFailed(
                    c.EXIT_TOOL_ERROR,
                    f"get: sha256 mismatch, {self.remote} changed during the get? {self.local} is untouched",
                )
            _say(f"get: the block at {self.checked} did not match the file's sha256; reading it again")
            self.failed_at = have = self.checked

    def _check_resumed(self) -> None:
        """Keep the part up to the first block that differs from the machine's file."""
        have = self.handle.seek(0, os.SEEK_END)
        usable = min(have, self.size)
        while self.checked < usable:  # a retry goes on at the block whose call failed
            end = min(self.checked + _c().GET_BLOCK_BYTES, usable)
            if not self._matches(self.checked, end):
                break
            self.checked = end
            self.progress.moved(end)
        if self.checked < have:
            self.handle.truncate(self.checked)
            _say(f"get: {have - self.checked} bytes of {self.part} did not match the file; reading them again")
        if self.checked:
            _say(f"get: resuming at {self.checked} of {self.size} bytes ({self.part})")
        self.resumed = True

    def _matches(self, start: int, end: int) -> bool:
        """The bytes on this disk against the machine's own hash of the same range. They are read through
        the locked handle: some file systems let no other one in."""
        there, _, _ = _hash_range(self.machine, self.remote, start, end - start, self.wait_s)
        self.handle.seek(start)
        return there == _digest(self.handle, end - start)[0]

    def check_unchanged(self) -> None:
        """Each block matched when it was copied. They are one file when nothing was written meanwhile. After
        a change every block is checked once more: a file that was only added to (a log) still has them all."""
        c = _c()
        _, _, state = _hash_range(self.machine, self.remote, self.size, 1, self.wait_s)
        if state == self.state:
            return
        same = state[0] >= self.size
        while same and self.checked_again < self.size:  # a retry goes on at the block whose call failed
            end = min(self.checked_again + c.GET_BLOCK_BYTES, self.size)
            same = self._matches(self.checked_again, end)
            if same:
                self.checked_again = end
                self.progress.moved(end)
        if not same:
            raise c.CallFailed(
                c.EXIT_TOOL_ERROR,
                f"get: {self.remote} changed while it was read, is it still being written? {self.local} is untouched",
            )


def run_get(machine, remote: str, local: Path, wait_s: float) -> int:
    """Read *remote* into ``<local>.part`` (resumed, retried) in blocks checked by sha256, rename it."""
    c = _c()
    target, mode = c.write_target(local)
    part = target.parent / (target.name + c.PUT_SUFFIX)
    probe: list = []
    try:
        _with_retries(
            "get", _Progress(), lambda: probe.append(_hash_range(machine, remote, 0, _SIZE_PROBE_BYTES, wait_s))
        )
        _, read, state = probe[-1]
        if read != min(state[0], _SIZE_PROBE_BYTES):
            raise _NoRangedHash
    except _NoRangedHash:
        return _get_by_whole_hash(machine, remote, local, target, mode, part, wait_s)
    try:
        with os.fdopen(_open_part(part, mode), "ab+") as handle:
            get = _BlockGet(machine, remote, local, part, handle, state, wait_s)
            try:
                _with_retries("get", get.progress, get.copy)
                _with_retries("get", get.progress, get.check_unchanged)
            except BaseException:
                _drop_empty(part)
                raise
            if os.name == "nt":  # an open file cannot be renamed there
                handle.close()
            c.move_into_place(part, target, mode, local)
    except OSError as exc:
        raise c.CallFailed(c.EXIT_NO_CALL, f"cannot write {local}: {exc.strerror}") from None
    return 0


def _drop_empty(part: Path) -> None:
    """A failed get keeps its part for the next one, but not one that holds nothing."""
    try:
        if part.stat().st_size == 0:
            part.unlink()
    except OSError as exc:
        log.debug("an empty part was left: %s", type(exc).__name__)


def _get_by_whole_hash(machine, remote: str, local: Path, target: Path, mode, part: Path, wait_s: float) -> int:
    """The get before #212: the whole file's sha256 first, then the ranges."""
    c = _c()
    found: list = []
    _with_retries("get", _Progress(), lambda: found.append(_hash(machine, remote, wait_s, "get")))
    if found[-1] is None:
        raise c.CallFailed(c.EXIT_TOOL_ERROR, f"{_NOT_FOUND}{remote}")
    sha256, size = found[-1]
    for _round in range(2):
        progress = _Progress()
        try:
            have = part.stat().st_size if not part.is_symlink() else 0
            if have > size:
                part.unlink()
                have = 0
        except FileNotFoundError:
            have = 0
        except OSError as exc:
            raise c.CallFailed(c.EXIT_NO_CALL, f"cannot write {local}: {exc.strerror}") from None
        if have:
            _say(f"get: resuming at {have} of {size} bytes ({part})")
        try:
            _with_retries("get", progress, lambda: _download_into(machine, remote, part, mode, size, wait_s, progress))
        except _NoRanges:
            _unlink(part, local)
            if size > c.WHOLE_FILE_GET_MAX_BYTES:
                raise c.CallFailed(
                    c.EXIT_TOOL_ERROR,
                    f"get: {remote} has {size} bytes and this machine's agent is older than 0.7.0.dev86: it can only"
                    f" send a whole file in one reply, which is refused above {c.WHOLE_FILE_GET_MAX_BYTES} bytes"
                    " (it hung the agent and used up the PC's memory). Upgrade the agent first; nothing was copied",
                ) from None
            return _whole_file_get(machine, remote, local, sha256, wait_s)
        except OSError as exc:
            raise c.CallFailed(c.EXIT_NO_CALL, f"cannot write {local}: {exc.strerror}") from None
        if _local_digest(part)[0] == sha256:
            c.move_into_place(part, target, mode, local)
            return 0
        _unlink(part, local)
        if not have:
            break
        _say("get: the resumed part did not match the file's sha256; reading it again from the start")
    mismatch = f"get: sha256 mismatch, {remote} changed during the get? {local} is untouched"
    raise c.CallFailed(c.EXIT_TOOL_ERROR, mismatch)


def _unlink(part: Path, local: Path) -> None:
    c = _c()
    try:
        part.unlink(missing_ok=True)
    except OSError as exc:
        raise c.CallFailed(c.EXIT_NO_CALL, f"cannot write {local}: {exc.strerror}") from None
