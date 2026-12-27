"""FileUpload(append), FileHash, FileRename and Shell's structured content (#67), on real files."""

from __future__ import annotations

import asyncio
import base64
import hashlib
import os

import pytest
from fastmcp import Client
from tool_surface import server
from tool_test_support import tool_error

from remoteos import file_transfer
from remoteos.tiers import TOOL_TIERS


def _b64(data: bytes) -> str:
    return base64.b64encode(data).decode()


def _call(tool: str, arguments: dict):
    async def go():
        async with Client(server.mcp) as client:
            return await client.call_tool(tool, arguments)

    return asyncio.run(go())


def test_append_adds_to_the_file_and_the_default_replaces_it(tmp_path):
    dest = tmp_path / "sub" / "f.bin"
    assert server.FileUpload(str(dest), _b64(b"one")) == f"Written 3 bytes to {dest}"
    assert server.FileUpload(str(dest), _b64(b"two"), append=True) == f"Written 3 bytes to {dest}"
    assert dest.read_bytes() == b"onetwo"
    server.FileUpload(str(dest), _b64(b"new"))
    assert dest.read_bytes() == b"new"


def test_append_creates_a_missing_file(tmp_path):
    dest = tmp_path / "new" / "f.bin"
    server.FileUpload(str(dest), _b64(b"x"), append=True)
    assert dest.read_bytes() == b"x"


def test_bad_base64_with_append_changes_nothing(tmp_path):
    dest = tmp_path / "f.bin"
    dest.write_bytes(b"keep")
    tool_error(lambda: server.FileUpload(str(dest), "!!!!", append=True))
    assert dest.read_bytes() == b"keep"


def test_file_hash_reports_the_sha256_and_the_size_across_read_pieces(tmp_path, monkeypatch):
    monkeypatch.setattr(file_transfer, "_READ_BYTES", 7)
    path = tmp_path / "f.bin"
    payload = bytes(range(256)) * 3
    path.write_bytes(payload)
    assert server.FileHash(str(path)) == f"sha256:{hashlib.sha256(payload).hexdigest()} {len(payload)} bytes"


def test_file_hash_of_a_missing_file_and_of_a_directory_are_errors(tmp_path):
    assert tool_error(lambda: server.FileHash(str(tmp_path / "no"))) == f"File not found: {tmp_path / 'no'}"
    assert tool_error(lambda: server.FileHash(str(tmp_path))).startswith("FileHash error: ")


def test_file_hash_of_a_range_names_the_size_and_the_time_of_the_whole_file(tmp_path):
    path = tmp_path / "f.bin"
    path.write_bytes(b"0123456789")

    def ranged(offset: int, length: int, data: bytes) -> None:
        modified = path.stat().st_mtime_ns
        expected = f"sha256:{hashlib.sha256(data).hexdigest()} {len(data)} bytes of 10, modified {modified}"
        assert server.FileHash(str(path), offset=offset, length=length) == expected

    ranged(0, 4, b"0123")
    ranged(3, 4, b"3456")
    ranged(8, 4, b"89")
    ranged(10, 1, b"")
    ranged(5000, 1, b"")


def test_file_hash_reads_no_more_than_the_range(tmp_path):
    big = tmp_path / "big.bin"
    limit = 16 * 1024 * 1024
    with big.open("wb") as handle:
        handle.truncate(limit * 3)
        handle.seek(limit + 5)
        handle.write(b"x")
    data = bytes(5) + b"x" + bytes(limit - 6)
    reply = server.FileHash(str(big), offset=limit, length=limit)
    assert reply.startswith(f"sha256:{hashlib.sha256(data).hexdigest()} {limit} bytes of {limit * 3}, modified ")


@pytest.mark.parametrize(
    "arguments",
    [{"offset": -1, "length": 5}, {"length": -1}, {"offset": 1}, {"length": 16 * 1024 * 1024 + 1}],
)
def test_file_hash_refuses_a_wrong_range(tmp_path, arguments):
    path = tmp_path / "f.bin"
    path.write_bytes(b"0123456789")
    assert tool_error(lambda: server.FileHash(str(path), **arguments)).startswith("FileHash error: ")


def test_file_hash_never_logs_the_path(tmp_path, caplog):
    caplog.set_level("DEBUG")
    path = tmp_path / "a-private-name.bin"
    path.write_bytes(b"0123456789")
    server.FileHash(str(path), offset=2, length=3)
    assert "FileHash read 3 bytes at offset 2" in caplog.text and "a-private-name" not in caplog.text


def test_rename_moves_the_file_to_a_new_name(tmp_path):
    source, target = tmp_path / "a", tmp_path / "b"
    source.write_bytes(b"data")
    assert server.FileRename(str(source), str(target)) == f"Renamed {source} to {target}"
    assert target.read_bytes() == b"data"
    assert not source.exists()


def test_rename_over_an_existing_file_keeps_its_mode(tmp_path):
    source, target = tmp_path / "a", tmp_path / "b"
    source.write_bytes(b"new")
    source.chmod(0o644)
    target.write_bytes(b"old")
    target.chmod(0o600)
    server.FileRename(str(source), str(target))
    assert target.read_bytes() == b"new"
    assert target.stat().st_mode & 0o777 == 0o600


def test_rename_to_a_new_name_keeps_the_source_mode(tmp_path):
    source, target = tmp_path / "a", tmp_path / "b"
    source.write_bytes(b"new")
    source.chmod(0o640)
    server.FileRename(str(source), str(target))
    assert target.stat().st_mode & 0o777 == 0o640


def test_rename_as_root_keeps_the_owner_of_the_existing_file(tmp_path, monkeypatch):
    source, target = tmp_path / "a", tmp_path / "b"
    source.write_bytes(b"new")
    target.write_bytes(b"old")
    owner = (target.stat().st_uid, target.stat().st_gid)
    calls = []
    real_chmod = file_transfer.os.chmod
    monkeypatch.setattr(file_transfer.os, "geteuid", lambda: 0)
    monkeypatch.setattr(file_transfer.os, "chown", lambda path, uid, gid: calls.append(("chown", path, uid, gid)))
    monkeypatch.setattr(file_transfer.os, "chmod", lambda path, mode: (calls.append("chmod"), real_chmod(path, mode)))
    server.FileRename(str(source), str(target))
    assert calls == [("chown", source, *owner), "chmod"]


def test_a_non_root_rename_keeps_the_group_and_leaves_the_owner(tmp_path, monkeypatch):
    source, target = tmp_path / "a", tmp_path / "b"
    source.write_bytes(b"new")
    target.write_bytes(b"old")
    calls = []
    monkeypatch.setattr(file_transfer.os, "geteuid", lambda: 1000)
    monkeypatch.setattr(file_transfer.os, "chown", lambda path, uid, gid: calls.append((path, uid, gid)))
    server.FileRename(str(source), str(target))
    assert calls == [(source, -1, target.stat().st_gid)]


def test_a_group_the_account_is_not_in_is_logged_and_the_rename_still_happens(tmp_path, monkeypatch, caplog):
    source, target = tmp_path / "a", tmp_path / "b"
    source.write_bytes(b"new")
    target.write_bytes(b"old")

    def refused(*_args):
        raise PermissionError(1, "Operation not permitted")

    monkeypatch.setattr(file_transfer.os, "geteuid", lambda: 1000)
    monkeypatch.setattr(file_transfer.os, "chown", refused)
    with caplog.at_level("WARNING", logger="remoteos.file_transfer"):
        server.FileRename(str(source), str(target))
    assert target.read_bytes() == b"new"
    assert "could not keep the target's group" in caplog.text


def test_a_refused_chown_as_root_is_an_error(tmp_path, monkeypatch):
    source, target = tmp_path / "a", tmp_path / "b"
    source.write_bytes(b"new")
    target.write_bytes(b"old")

    def refused(*_args):
        raise PermissionError(1, "Operation not permitted")

    monkeypatch.setattr(file_transfer.os, "geteuid", lambda: 0)
    monkeypatch.setattr(file_transfer.os, "chown", refused)
    assert tool_error(lambda: server.FileRename(str(source), str(target))).startswith("FileRename error: ")
    assert target.read_bytes() == b"old"


def test_rename_refuses_a_target_this_account_may_not_write_like_the_plain_write(tmp_path):
    source, target = tmp_path / "a", tmp_path / "b"
    source.write_bytes(b"new")
    target.write_bytes(b"old")
    target.chmod(0o444)
    if os.access(target, os.W_OK):
        pytest.fail("this test needs a non-root account")
    out = tool_error(lambda: server.FileRename(str(source), str(target)))
    assert out == f"FileRename error: {target} is not writable"
    assert target.read_bytes() == b"old"


def test_permissions_from_starts_the_file_with_the_model_s_mode_before_any_data(tmp_path):
    model, part = tmp_path / "target", tmp_path / "target.part"
    model.write_bytes(b"old")
    model.chmod(0o600)
    server.FileUpload(str(part), _b64(b"x"), permissions_from=str(model))
    assert part.stat().st_mode & 0o777 == 0o600
    assert part.read_bytes() == b"x"


def test_permissions_from_replaces_a_leftover_read_only_part(tmp_path):
    model, part = tmp_path / "target", tmp_path / "target.part"
    model.write_bytes(b"old")
    model.chmod(0o444)
    part.write_bytes(b"leftover")
    part.chmod(0o444)
    server.FileUpload(str(part), _b64(b"x"), permissions_from=str(model))
    assert part.read_bytes() == b"x"
    assert part.stat().st_mode & 0o200  # the owner can still append


def test_permissions_from_a_missing_file_uses_the_default_and_clears_a_leftover(tmp_path):
    part = tmp_path / "new.part"
    part.write_bytes(b"leftover")
    part.chmod(0o444)
    server.FileUpload(str(part), _b64(b"x"), permissions_from=str(tmp_path / "new"))
    assert part.read_bytes() == b"x"


def test_permissions_from_a_directory_is_refused_and_writes_nothing(tmp_path):
    part = tmp_path / "x.part"
    out = tool_error(lambda: server.FileUpload(str(part), _b64(b"x"), permissions_from=str(tmp_path)))
    assert out == f"FileUpload error: {tmp_path} is a directory"
    assert not part.exists()


def test_permissions_from_is_ignored_while_appending(tmp_path):
    model, part = tmp_path / "target", tmp_path / "target.part"
    model.write_bytes(b"old")
    part.write_bytes(b"first")
    server.FileUpload(str(part), _b64(b"+"), append=True, permissions_from=str(model))
    assert part.read_bytes() == b"first+"


def test_rename_writes_through_a_symlink(tmp_path):
    source, real, link = tmp_path / "a", tmp_path / "real", tmp_path / "link"
    source.write_bytes(b"new")
    real.write_bytes(b"old")
    link.symlink_to(real)
    server.FileRename(str(source), str(link))
    assert link.is_symlink()
    assert real.read_bytes() == b"new"


def test_rename_refuses_a_missing_source_and_a_directory_target(tmp_path):
    assert tool_error(lambda: server.FileRename(str(tmp_path / "no"), str(tmp_path / "b"))) == (
        f"File not found: {tmp_path / 'no'}"
    )
    source = tmp_path / "a"
    source.write_bytes(b"x")
    out = tool_error(lambda: server.FileRename(str(source), str(tmp_path)))
    assert out == f"FileRename error: {tmp_path} is a directory"
    assert source.read_bytes() == b"x"


def test_rename_syncs_the_data_before_the_name_changes(tmp_path, monkeypatch):
    source, target = tmp_path / "a", tmp_path / "b"
    source.write_bytes(b"new")
    order = []
    real_replace = file_transfer.os.replace
    monkeypatch.setattr(file_transfer.os, "fsync", lambda fd: order.append("fsync"))
    monkeypatch.setattr(file_transfer.os, "replace", lambda a, b: (order.append("replace"), real_replace(a, b)))
    server.FileRename(str(source), str(target))
    assert order == ["fsync", "replace", "fsync"]  # the data, then the rename itself


@pytest.mark.parametrize("tool", ["FileHash", "FileRename"])
def test_the_new_tools_are_tier_3(tool):
    assert tool in TOOL_TIERS["tier3"]


def test_shell_carries_exact_structured_fields_beside_the_prefixed_text():
    result = _call("Shell", {"command": "printf ' out\\n\\n'; echo err >&2; exit 4"})
    fields = dict(result.structured_content)
    task_id = fields.pop("task_id")
    assert fields == {"stdout": " out\n\n", "stderr": "err\n", "exit_code": 4}
    text = result.content[0].text
    assert text.startswith(f"[task:{task_id}]")
    assert text.endswith("] out\n\n\n[STDERR] err\n\n[Exit code: 4]")


def test_a_failing_shell_call_is_still_an_error_without_fields():
    result = asyncio.run(_failing_call())
    assert result.is_error
    assert "working directory not found" in result.content[0].text


async def _failing_call():
    async with Client(server.mcp) as client:
        return await client.call_tool("Shell", {"command": "true", "cwd": "/no/such/dir"}, raise_on_error=False)


def test_filedownload_reads_a_range_and_the_default_is_the_whole_file(tmp_path):
    """#180: get reads a file in ranges, so no reply holds a whole big file."""
    path = tmp_path / "f.bin"
    path.write_bytes(b"0123456789")
    assert server.FileDownload(str(path)) == f"base64:10bytes:{_b64(b'0123456789')}"
    assert server.FileDownload(str(path), offset=3, length=4) == f"base64:4bytes:{_b64(b'3456')}"
    assert server.FileDownload(str(path), offset=8, length=4) == f"base64:2bytes:{_b64(b'89')}"
    assert server.FileDownload(str(path), offset=6) == f"base64:4bytes:{_b64(b'6789')}"
    assert server.FileDownload(str(path), offset=20, length=4) == "base64:0bytes:"


@pytest.mark.parametrize(("offset", "length"), [(-1, 0), (0, -1)])
def test_filedownload_refuses_a_negative_range(tmp_path, offset, length):
    path = tmp_path / "f.bin"
    path.write_bytes(b"x")
    out = tool_error(lambda: server.FileDownload(str(path), offset=offset, length=length))
    assert out == "FileDownload error: offset and length must be 0 or more"


# -- one reply never holds a big file (#207: it took 20 GB of a broadcast PC's memory) -------------

_REPLY_LIMIT = 32 * 1024 * 1024


def _sparse(path, size: int):
    with path.open("wb") as handle:
        handle.truncate(size)
    return path


@pytest.mark.parametrize("arguments", [{}, {"length": _REPLY_LIMIT + 1}, {"offset": 1, "length": 0}])
def test_filedownload_refuses_a_reply_above_the_limit(tmp_path, arguments):
    big = _sparse(tmp_path / "big.bin", _REPLY_LIMIT + 2)
    out = tool_error(lambda: server.FileDownload(str(big), **arguments))
    assert "at most 33554432 bytes" in out
    assert "remoteos-call" in out and "length" in out


def test_filedownload_still_reads_a_range_of_a_big_file(tmp_path):
    big = _sparse(tmp_path / "big.bin", _REPLY_LIMIT + 2)
    assert server.FileDownload(str(big), offset=_REPLY_LIMIT, length=5) == f"base64:2bytes:{_b64(bytes(2))}"


def test_a_whole_file_of_exactly_the_limit_is_still_sent(tmp_path):
    big = _sparse(tmp_path / "big.bin", _REPLY_LIMIT)
    assert server.FileDownload(str(big)).startswith("base64:33554432bytes:")


def test_a_binary_fileread_refuses_a_reply_above_the_limit(tmp_path):
    big = _sparse(tmp_path / "big.bin", _REPLY_LIMIT + 1)
    assert "at most 33554432 bytes" in tool_error(lambda: server.FileRead(str(big), encoding="binary"))


def test_a_text_fileread_reads_only_what_it_returns(tmp_path):
    import tracemalloc

    big = _sparse(tmp_path / "big.log", _REPLY_LIMIT)
    tracemalloc.start()
    try:
        out = server.FileRead(str(big))
        peak = tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()
    assert out == "\0" * 100_000 + "\n\n[... truncated at 100KB]"
    assert peak < 8 * 1024 * 1024


def test_a_small_file_does_not_reserve_the_limit(tmp_path):
    import tracemalloc

    small = tmp_path / "small.bin"
    small.write_bytes(b"x")
    tracemalloc.start()
    try:
        server.FileDownload(str(small))
        peak = tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()
    assert peak < 8 * 1024 * 1024
