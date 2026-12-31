"""How long the real server needs until /health answers on Windows, with and without client mode (#226).

The installer gives a new version about 30 seconds, longer only while its process lives, and then rolls
back. Here the server starts as start-remoteos.bat starts it (the same arguments, the key in the
environment, the BelowNormal class of a scheduled task), and once through the installer's own chain:
wscript, the .bat and Test-RemoteOSServerHealth. FastMCP's update check is not switched off here: the
start itself must not ask PyPI (#230).

The client URLs lead to this machine or to TEST-NET-1 (RFC 5737), never to a real endpoint.
Run with ``-rP`` to read the measured seconds.
"""

from __future__ import annotations

import contextlib
import datetime
import http.client
import ipaddress
import json
import os
import secrets
import socket
import ssl
import subprocess
import sys
import threading
import time
from pathlib import Path

import psutil
import pytest

INSTALLER = Path(__file__).resolve().parent.parent / "install.ps1"
INSTALLER_WAIT_S = 30.0  # Test-RemoteOSServerHealth: 6 attempts, 5 s apart
STAYS_UP_S = 20.0  # longer than the link's 15 s open timeout, so a failed attempt and its retry are inside
UNREACHABLE = "192.0.2.1"


def _free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def _tls_context(folder: Path) -> ssl.SSLContext:
    """A server context with a throwaway certificate that this machine does not trust."""
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.x509.oid import NameOID

    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "127.0.0.1")])
    now = datetime.datetime.now(datetime.timezone.utc)
    names = x509.SubjectAlternativeName([x509.IPAddress(ipaddress.ip_address("127.0.0.1"))])
    cert = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - datetime.timedelta(minutes=5))
        .not_valid_after(now + datetime.timedelta(days=1))
        .add_extension(names, False)
        .sign(key, hashes.SHA256())
    )
    pem, no_password = serialization.Encoding.PEM, serialization.NoEncryption()
    chain = folder / "peer.pem"
    chain.write_bytes(
        key.private_bytes(pem, serialization.PrivateFormat.PKCS8, no_password) + cert.public_bytes(pem)
    )
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(chain)
    return context


class _Peer:
    """Counts the link's attempts and refuses each: HTTP 401, or a certificate nobody trusts."""

    def __init__(self, tls: ssl.SSLContext | None = None) -> None:
        self.attempts, self._tls = 0, tls
        self._listener = socket.create_server(("127.0.0.1", 0))
        self.port = self._listener.getsockname()[1]
        threading.Thread(target=self._serve, daemon=True).start()

    def _serve(self) -> None:
        while True:
            try:
                sock, _ = self._listener.accept()
            except OSError:  # closed at the end of the test
                return
            self.attempts += 1
            sock.settimeout(10)
            with contextlib.suppress(OSError), sock:  # the client hangs up on the certificate
                stream = self._tls.wrap_socket(sock, server_side=True) if self._tls else sock
                stream.recv(4096)
                stream.sendall(b"HTTP/1.1 401 Unauthorized\r\nContent-Length: 0\r\nConnection: close\r\n\r\n")

    def close(self) -> None:
        self._listener.close()


def _health(port: int, timeout: float) -> dict | None:
    """/health's answer, or None. The connect has a short limit: Windows retries a refused one for 2 s."""
    connection = http.client.HTTPConnection("127.0.0.1", port, timeout=0.5)
    try:
        connection.connect()
        connection.sock.settimeout(timeout)
        connection.request("GET", "/health")
        return json.loads(connection.getresponse().read())
    except (OSError, http.client.HTTPException, ValueError):
        return None
    finally:
        connection.close()


class _Server:
    """The server process, and when each line of its output came."""

    def __init__(self, home: Path, env: dict[str, str]) -> None:
        self.port, self.lines = _free_port(), []
        argv = [sys.executable, "-m", "remoteos", "--transport", "streamable-http", "--enable-all"]
        self.started = time.monotonic()
        self.process = subprocess.Popen(
            [*argv, "--host", "0.0.0.0", "--port", str(self.port)],
            cwd=home, env=env, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            creationflags=subprocess.BELOW_NORMAL_PRIORITY_CLASS | subprocess.CREATE_NO_WINDOW,
        )
        self._reader = threading.Thread(target=self._read, daemon=True)
        self._reader.start()

    def _read(self) -> None:
        for raw in self.process.stdout:
            text = raw.decode("utf-8", "replace").rstrip()
            self.lines.append((time.monotonic() - self.started, text))

    def seconds_to_health(self, limit: float) -> float:
        while (waited := time.monotonic() - self.started) < limit:
            if self.process.poll() is not None:
                self._reader.join(5)
                pytest.fail(f"the server exited with {self.process.returncode} after {waited:.1f} s\n{self.output()}")
            if _health(self.port, timeout=5) is not None:
                return time.monotonic() - self.started
            time.sleep(0.05)
        pytest.fail(f"/health did not answer within {limit:.0f} s\n{self.output()}")

    def seconds_to(self, text: str) -> float:
        return next((when for when, line in list(self.lines) if text in line), float("nan"))

    def dials(self, host: str) -> bool:
        return any(c.raddr and c.raddr.ip == host for c in psutil.Process(self.process.pid).net_connections())

    def output(self) -> str:
        return "\n".join(f"{when:7.2f}  {line}" for when, line in list(self.lines))

    def stop(self) -> None:
        self.process.kill()
        self.process.wait(30)
        self._reader.join(5)


def _environment(home: Path, **extra: str) -> dict[str, str]:
    env = {k: v for k, v in os.environ.items() if not k.startswith(("REMOTEOS_", "FASTMCP_"))}
    env.update(USERPROFILE=str(home), HOME=str(home), REMOTEOS_AUTH_KEY=secrets.token_hex(16), PYTHONUNBUFFERED="1")
    # The update check's answer is kept here for 12 hours: a new folder is a box that never asked
    env.update(FASTMCP_HOME=str(home / "fastmcp"), **extra)
    return env


def _write_client_url(home: Path, url: str) -> None:
    folder = home / ".remoteos-mcp"
    folder.mkdir(exist_ok=True)
    (folder / "client-url").write_text(url + "\r\n", encoding="ascii")  # as Set-Content writes it


def _measure(mode: str, label: str, home: Path, limit: float, **extra: str) -> _Server:
    server = _Server(home, _environment(home, **extra))
    try:
        seconds = server.seconds_to_health(limit)
    except BaseException:
        server.stop()
        raise
    process, serving = server.seconds_to("Started server process"), server.seconds_to("Uvicorn running")
    print(f"START {mode:13} {label:12} health {seconds:6.2f} s  uvicorn {process:6.2f} s  listening {serving:6.2f} s")
    return server


@pytest.mark.parametrize("mode", ["no_client_url", "unreachable", "refused_401", "untrusted_tls"])
def test_health_answers_within_the_installer_s_wait(mode: str, tmp_path: Path) -> None:
    peer = {"refused_401": _Peer, "untrusted_tls": lambda: _Peer(_tls_context(tmp_path))}.get(mode, lambda: None)()
    url = {
        "unreachable": f"wss://{UNREACHABLE}",
        "refused_401": f"ws://127.0.0.1:{peer.port if peer else 0}",
        "untrusted_tls": f"wss://127.0.0.1:{peer.port if peer else 0}",
    }.get(mode)
    if url:
        _write_client_url(tmp_path, url)

    _measure(mode, "first", tmp_path, INSTALLER_WAIT_S).stop()

    # The link starts its attempts once the server listens: /health must go on answering next to them
    if peer:
        peer.attempts = 0
    server = _measure(mode, "stays up", tmp_path, INSTALLER_WAIT_S)
    try:
        slowest, dialled, end = 0.0, False, time.monotonic() + STAYS_UP_S
        while time.monotonic() < end:
            asked = time.monotonic()
            assert _health(server.port, timeout=10) is not None, f"/health stopped answering\n{server.output()}"
            slowest = max(slowest, time.monotonic() - asked)
            dialled = dialled or server.dials(UNREACHABLE)
            time.sleep(0.2)
        assert not (tmp_path / "fastmcp").exists(), "the start asked PyPI for a newer FastMCP (#230)"
        attempts = peer.attempts if peer else None
        print(f"START {mode:13} slowest /health in {STAYS_UP_S:.0f} s: {slowest:.2f} s, link attempts: {attempts}")
        # Without these the measurement could be one of a server whose client mode was off
        assert dialled == (mode == "unreachable"), server.output()
        assert attempts is None or attempts >= 2, server.output()
    finally:
        server.stop()
        if peer:
            peer.close()


def _q(value: object) -> str:
    return "'" + str(value).replace("'", "''") + "'"


@pytest.mark.parametrize("client", [False, True])
def test_the_installer_s_own_start_and_health_check_pass(client: bool, tmp_path: Path) -> None:
    folder, port, peer = tmp_path / ".remoteos-mcp", _free_port(), _Peer()
    folder.mkdir()
    if client:
        _write_client_url(tmp_path, f"ws://127.0.0.1:{peer.port}")
    flow = INSTALLER.read_text(encoding="utf-8-sig")
    launcher = flow[flow.index('@"\nSet WshShell'):]
    launcher = launcher[: launcher.index('"@ |') + 2]
    script = tmp_path / "start.ps1"
    script.write_text(
        f"""$ErrorActionPreference = 'Stop'
$ast = [System.Management.Automation.Language.Parser]::ParseFile({_q(INSTALLER)}, [ref]$null, [ref]$null)
$isFunction = {{ param($node) $node -is [System.Management.Automation.Language.FunctionDefinitionAst] }}
foreach ($definition in $ast.FindAll($isFunction, $false)) {{ . ([ScriptBlock]::Create($definition.Extent.Text)) }}
$folder = {_q(folder)}
New-RemoteOSStartScript -PythonPath {_q(sys.executable)} -Port {port} -AuthKey {_q(secrets.token_hex(16))} |
    Set-Content "$folder\\start-remoteos.bat"
{launcher} | Set-Content "$folder\\start-remoteos.vbs"
$version = & {_q(sys.executable)} -c "import importlib.metadata as m; print(m.version('remoteos-mcp'))"
$watch = [Diagnostics.Stopwatch]::StartNew()
$null = Start-RemoteOSServer -ConfigDir $folder -StartDirect $true
$health = Test-RemoteOSServerHealth -Port {port} -Version $version -StartDirect $true
@{{ ok = $health.Ok; message = $health.Message; seconds = $watch.Elapsed.TotalSeconds }} | ConvertTo-Json -Compress
""",
        encoding="utf-8-sig",
    )
    try:
        result = subprocess.run(
            ["powershell", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-File", str(script)],
            env=_environment(tmp_path), stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=180,
        )
        assert result.returncode == 0, f"{result.stdout}\n{result.stderr}"
        answer = json.loads(result.stdout.strip().splitlines()[-1])
        print(f"START installer chain, client mode {client}: {answer}")
        assert answer["ok"], answer
        # What the server said at its start, for the installer's diagnosis (#230)
        assert "Uvicorn running" in (folder / "server-start.log").read_text(encoding="utf-8", errors="replace")
        if client:
            end = time.monotonic() + 20
            while not peer.attempts and time.monotonic() < end:
                time.sleep(0.2)
            assert peer.attempts, "client mode was off in the server the start script started"
    finally:
        peer.close()
        for process in psutil.process_iter(["cmdline"]):  # the .bat loop first, or it starts the server again
            if str(folder / "start-remoteos.bat") in " ".join(process.info["cmdline"] or []):
                process.kill()
        for process in psutil.process_iter(["cmdline"]):
            if process.info["cmdline"] and process.info["cmdline"][-2:] == ["--port", str(port)]:
                process.kill()
