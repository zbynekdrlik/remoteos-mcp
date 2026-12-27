"""File tools: read, write, list, search, and the binary transfer ones."""

from __future__ import annotations

import base64
from datetime import datetime
from pathlib import Path

from remoteos import file_fetch
from remoteos.app import ToolAnnotations, _tobool, log, mcp
from remoteos.errors import failure, reports_errors
from remoteos.file_transfer import hash_file, hash_range, replace_file, start_file_like

# The most bytes of a file one reply carries. A reply holds them several times (base64, text and
# structured content): a file of some GB took 20 GB of a broadcast PC's memory (#207).
REPLY_MAX_FILE_BYTES = 32 * 1024 * 1024
FILE_READ_MAX_CHARS = 100_000
# The most one ranged FileHash reads (#212): the size of a get's block
HASH_RANGE_MAX_BYTES = 16 * 1024 * 1024


def _read_for_reply(path: Path, offset: int = 0, length: int = 0) -> bytes:
    """The bytes from *offset* (*length* 0 = to the end), never more than the limit in memory.

    The file's size is not asked: it can grow, and a device or a /proc file reports 0."""
    wanted = min(length or REPLY_MAX_FILE_BYTES + 1, REPLY_MAX_FILE_BYTES + 1)
    with path.open("rb") as handle:
        handle.seek(offset)
        pieces = []
        # In pieces: one read(wanted) reserves all of it, also for a file of one byte
        while wanted and (piece := handle.read(min(wanted, 1024 * 1024))):
            pieces.append(piece)
            wanted -= len(piece)
        data = b"".join(pieces)
    if len(data) > REPLY_MAX_FILE_BYTES:
        raise failure(
            f"one reply carries at most {REPLY_MAX_FILE_BYTES} bytes of a file: read it with FileDownload in ranges"
            " (offset, length), or copy it with `remoteos-call <machine> get <remote> <local>`"
        )
    return data


@mcp.tool(
    annotations=ToolAnnotations(
        title="FileRead",
        readOnlyHint=True,
        openWorldHint=False,
    )
)
@reports_errors
def FileRead(path: str, encoding: str = "utf-8") -> str:
    """Read file content. Returns base64 for binary files.

    Args:
        path: File path.
        encoding: Text encoding (default utf-8). Use 'binary' for base64 output.
    """
    p = Path(path)
    if not p.exists():
        raise failure(f"File not found: {path}")
    if encoding == "binary":
        return base64.b64encode(_read_for_reply(p)).decode()
    with p.open(encoding=encoding, errors="replace") as handle:
        text = handle.read(FILE_READ_MAX_CHARS + 1)
    if len(text) > FILE_READ_MAX_CHARS:
        text = text[:FILE_READ_MAX_CHARS] + "\n\n[... truncated at 100KB]"
    return text


@mcp.tool(
    annotations=ToolAnnotations(
        title="FileWrite",
        destructiveHint=True,
        openWorldHint=False,
    )
)
@reports_errors
def FileWrite(path: str, content: str, encoding: str = "utf-8", append: bool | str = False) -> str:
    """Write content to a file.

    Args:
        path: File path.
        content: Content to write.
        encoding: Text encoding (default utf-8).
        append: Append instead of overwrite.
    """
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    mode = "a" if _tobool(append) else "w"
    with open(p, mode, encoding=encoding) as f:
        f.write(content)
    return f"Written {len(content)} chars to {path}"


@mcp.tool(
    annotations=ToolAnnotations(
        title="FileList",
        readOnlyHint=True,
        openWorldHint=False,
    )
)
@reports_errors
def FileList(path: str = ".", show_hidden: bool | str = False) -> str:
    """List directory contents with size and modification date.

    Args:
        path: Directory path.
        show_hidden: Include hidden files/folders.
    """
    from tabulate import tabulate

    p = Path(path)
    if not p.is_dir():
        raise failure(f"Not a directory: {path}")

    rows = []
    for item in sorted(p.iterdir()):
        name = item.name
        if not _tobool(show_hidden) and name.startswith("."):
            continue
        try:
            stat = item.stat()
            size = stat.st_size
            mtime = datetime.fromtimestamp(stat.st_mtime).strftime("%Y-%m-%d %H:%M")
            kind = "DIR" if item.is_dir() else "FILE"
            if item.is_dir():
                size_str = "<DIR>"
            elif size < 1024:
                size_str = f"{size}B"
            elif size < 1048576:
                size_str = f"{size // 1024}KB"
            else:
                size_str = f"{size // 1048576}MB"
            rows.append([kind, name, size_str, mtime])
        except (OSError, ValueError, OverflowError):  # one unreadable entry or out-of-range mtime: "?"
            rows.append(["?", name, "?", "?"])

    if not rows:
        return "Directory is empty."
    return tabulate(rows, headers=["Type", "Name", "Size", "Modified"], tablefmt="simple")


@mcp.tool(
    annotations=ToolAnnotations(
        title="FileSearch",
        readOnlyHint=True,
        openWorldHint=False,
    )
)
@reports_errors
def FileSearch(pattern: str, path: str = ".", recursive: bool | str = True, limit: int = 50) -> str:
    """Search files by name pattern.

    Args:
        pattern: Glob pattern (e.g. '*.py', 'report*').
        path: Root directory to search.
        recursive: Search subdirectories.
        limit: Max results.
    """
    p = Path(path)
    glob_iter = p.rglob(pattern) if _tobool(recursive) else p.glob(pattern)

    # Stream results — stop as soon as we have enough (don't scan entire disk)
    lines = []
    total = 0
    for m in glob_iter:
        total += 1
        if len(lines) < limit:
            try:
                size = m.stat().st_size
                lines.append(f"  {m} ({size} bytes)")
            except OSError:  # a match that vanished or cannot be stat'ed is listed without its size
                lines.append(f"  {m}")
        if len(lines) >= limit:
            break  # Don't keep scanning after hitting limit

    if not lines:
        return f"No files matching '{pattern}' in {path}"

    result = f"Found {total}+ files (showing first {limit})"
    result += ":\n" + "\n".join(lines)
    return result


# ========================== FILE TRANSFER (BINARY) =========================


@mcp.tool(
    annotations=ToolAnnotations(
        title="FileDownload",
        readOnlyHint=True,
        openWorldHint=False,
    )
)
@reports_errors
def FileDownload(path: str, offset: int = 0, length: int = 0) -> str:
    """Download a file, or a range of it, as base64-encoded content. Use for binary files.

    To copy a whole file, run ``remoteos-call --project <p> <machine> get <remote> <local>`` in a
    shell instead: it reads in ranges, retries, resumes and checks the sha256 (#180).

    Args:
        path: File path to download.
        offset: Byte offset to start at (0 = the start).
        length: Bytes to read from there (0 = to the end). Fewer come back only at the end of the file.
            One reply carries at most 32 MiB; more is an error.
    """
    if offset < 0 or length < 0:
        raise ValueError("offset and length must be 0 or more")
    p = Path(path)
    if not p.exists():
        raise failure(f"File not found: {path}")
    data = _read_for_reply(p, offset, length)
    log.info("FileDownload read %d bytes at offset %d", len(data), offset)  # never the path (#31)
    b64 = base64.b64encode(data).decode()
    return f"base64:{len(data)}bytes:{b64}"


# FileUpload cap on the base64 TEXT (~75 MB of file), checked before decoding (#31).
FILE_UPLOAD_MAX_BASE64 = 100 * 1024 * 1024
_B64_WHITESPACE = str.maketrans("", "", " \t\r\n")  # line-wrapped base64 (e.g. `base64` output) is fine


@mcp.tool(
    annotations=ToolAnnotations(
        title="FileUpload",
        destructiveHint=True,
        openWorldHint=False,
    )
)
@reports_errors
def FileUpload(path: str, data_base64: str, append: bool = False, permissions_from: str = "") -> str:
    """Upload a file from base64-encoded content. Use for binary files.

    To copy a whole file, do not base64-encode it by hand: run
    ``remoteos-call --project <p> <machine> put <local> <remote>`` (or ``get <remote> <local>``) in
    a shell, or let the machine pull an https URL with FileFetch.

    Over HTTP one request carries at most 4 MiB, so one call carries about 3 MB of file. Send a
    larger file in pieces: ``append=False`` first, then ``append=True``, ideally to a temporary
    name, checked with FileHash and moved into place with FileRename (``remoteos-call put`` does
    exactly that).

    Args:
        path: Destination file path.
        data_base64: Base64-encoded file content, at most 100 MB of base64 text. Line breaks are
            allowed; any other character outside the base64 alphabet is an error and nothing is
            written.
        append: Add to the end of the file instead of replacing it (a missing file is created).
        permissions_from: Without append: start a new file with this existing file's permissions,
            so a temporary copy of a private file is private too. A directory here is an error.
    """
    # Both checks run before the directory is created or the file opened (#31):
    # lax decoding dropped junk characters, so "!!!!" truncated a file to 0 bytes.
    if len(data_base64) > FILE_UPLOAD_MAX_BASE64:
        log.warning("FileUpload refused: %d base64 characters over the cap", len(data_base64))  # never the path
        raise ValueError(
            f"data_base64 is {len(data_base64)} characters; the limit is {FILE_UPLOAD_MAX_BASE64} (100 MB of base64)"
        )
    try:
        data = base64.b64decode(data_base64.translate(_B64_WHITESPACE), validate=True)
    except ValueError as e:  # binascii.Error is one; non-ASCII text raises a plain ValueError
        log.warning("FileUpload refused: invalid base64 (%s)", e)
        raise ValueError(f"data_base64 is not valid base64 ({e})") from e
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    if permissions_from and not append:
        start_file_like(p, permissions_from)
    with p.open("ab" if append else "wb") as handle:
        handle.write(data)
    log.info("FileUpload wrote %d bytes", len(data))  # never the path: logs carry no tool arguments (#31)
    return f"Written {len(data)} bytes to {path}"


@mcp.tool(
    annotations=ToolAnnotations(
        title="FileHash",
        readOnlyHint=True,
        openWorldHint=False,
    )
)
@reports_errors
def FileHash(path: str, offset: int = 0, length: int = 0) -> str:
    """The SHA-256 and size of a file: ``sha256:<hex> <size> bytes``. Use it to check a transfer.

    With a length, the SHA-256 of that range only: ``sha256:<hex> <n> bytes of <size of the file>,
    modified <its time of modification in ns>``.

    Args:
        path: File path.
        offset: Byte offset the range starts at. Past the end of the file the range has 0 bytes.
        length: Bytes of the range, at most 16 MiB; 0 (with offset 0) = the whole file.
    """
    if offset < 0 or length < 0:
        raise ValueError("offset and length must be 0 or more")
    if length > HASH_RANGE_MAX_BYTES or (offset and not length):
        raise ValueError(f"a range has a length of 1 to {HASH_RANGE_MAX_BYTES} bytes")
    p = Path(path)
    if not p.exists():
        raise failure(f"File not found: {path}")
    if length:
        digest, read, info = hash_range(p, offset, length)
        log.info("FileHash read %d bytes at offset %d", read, offset)  # never the path (#31)
        return f"sha256:{digest} {read} bytes of {info.st_size}, modified {info.st_mtime_ns}"
    digest, size = hash_file(p)
    log.info("FileHash read %d bytes", size)  # never the path (#31)
    return f"sha256:{digest} {size} bytes"


@mcp.tool(
    annotations=ToolAnnotations(
        title="FileRename",
        destructiveHint=True,
        openWorldHint=False,
    )
)
@reports_errors
def FileRename(path: str, new_path: str) -> str:
    """Rename a file, replacing ``new_path`` in one step if it exists.

    The new file takes an existing ``new_path``'s POSIX mode and group (and, when the server runs
    as root, its owner), not its ACLs or extended attributes. A symlink there is written through,
    a ``new_path`` this account may not write is refused. Both paths must be on the same filesystem.

    Args:
        path: The file to rename.
        new_path: Its new path.
    """
    p = Path(path)
    if not p.exists():
        raise failure(f"File not found: {path}")
    replace_file(p, new_path)
    log.info("FileRename replaced a file")  # never the paths (#31)
    return f"Renamed {path} to {new_path}"


@mcp.tool(
    annotations=ToolAnnotations(
        title="FileFetch",
        destructiveHint=True,
        openWorldHint=True,
    )
)
@reports_errors
def FileFetch(url: str, path: str, sha256: str, timeout: int = file_fetch.FETCH_DEFAULT_TIMEOUT_S) -> str:
    """Download an https URL into a file on this machine, checked against its SHA-256.

    The way to put a file of any size here without base64: publish it at an https URL (for example
    ``airuleset.py share``) and pass its sha256. The body goes to ``<path>.fetch.part``; only a matching
    sha256 moves it over ``path``, so a failed or wrong download never touches ``path``.
    https only (also for redirects); a redirect must lead to a public address; at most 512 MiB.

    Args:
        url: The https:// URL of the file.
        path: Destination file path (its folder is created).
        sha256: The file's SHA-256, 64 hex characters. Required.
        timeout: Seconds the whole download may take, 1 to 3600 (default 300).
    """
    digest, size = file_fetch.fetch(url, path, sha256, timeout)
    return f"Fetched {size} bytes to {path} (sha256:{digest})"
