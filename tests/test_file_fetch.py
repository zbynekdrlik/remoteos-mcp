"""FileFetch (#180): a machine pulls an https URL into a file, checked against a mandatory sha256.

A real TLS server on 127.0.0.1 with a self-signed certificate that the test trusts through
``SSL_CERT_FILE`` (``ssl.create_default_context`` reads it); the real tool writes into ``tmp_path``.
Nothing internal is faked. The initial URL may be any https host the caller chose (127.0.0.1 here);
a REDIRECT must stay https and lead to a public address, so a redirect to 127.0.0.1 is refused.
"""

from __future__ import annotations

import datetime
import hashlib
import ipaddress
import logging
import os
import socket
import ssl
import threading
import time
import tracemalloc
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest
from tool_surface import server
from tool_test_support import tool_error

from remoteos import file_fetch
from remoteos.taskmanager import TOOL_CATEGORIES, ToolCategory, declared_runtime
from remoteos.tiers import LINUX_EXCLUDED_TOOLS, TOOL_TIERS

PAYLOAD = os.urandom(200 * 1024) + b"end"  # the pz-server case: about 200 KB
DIGEST = hashlib.sha256(PAYLOAD).hexdigest()
PUBLIC_NAME = "fetch-public.test"  # resolves public for the redirect check, to 127.0.0.1 to connect


def _self_signed_cert(directory):
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.x509.oid import NameOID

    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "127.0.0.1")])
    now = datetime.datetime.now(datetime.timezone.utc)
    cert = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - datetime.timedelta(minutes=5))
        .not_valid_after(now + datetime.timedelta(days=1))
        .add_extension(
            x509.SubjectAlternativeName(
                [x509.IPAddress(ipaddress.ip_address("127.0.0.1")), x509.DNSName(PUBLIC_NAME)]
            ),
            False,
        )
        .add_extension(x509.BasicConstraints(ca=True, path_length=None), critical=True)
        .sign(key, hashes.SHA256())
    )
    certfile, keyfile = directory / "cert.pem", directory / "key.pem"
    certfile.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    keyfile.write_bytes(
        key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption())
    )
    return certfile, keyfile


class _Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):  # quiet
        pass

    def do_GET(self):  # noqa: N802 (http.server's name)
        site: _Site = self.server.site  # type: ignore[attr-defined]
        site.paths.append(self.path)
        route = self.path.split("?", 1)[0]
        if route == "/file":
            self._send(200, PAYLOAD)
        elif route == "/to-loopback":
            self._redirect(f"{site.url}/file")
        elif route == "/to-public":
            self._redirect(f"https://{PUBLIC_NAME}:{site.port}/file")
        elif route == "/to-public-with-a-big-body":
            self.send_response(302)
            self.send_header("Location", f"https://{PUBLIC_NAME}:{site.port}/file")
            self.send_header("Content-Length", str(len(site.redirect_body)))
            self.end_headers()
            self.wfile.write(site.redirect_body)  # ends in a broken pipe once the client closes
        elif route == "/drip":
            self.send_response(200)
            self.send_header("Content-Length", "100")
            self.end_headers()
            for _ in range(100):
                self.wfile.write(b"d")
                self.wfile.flush()
                time.sleep(0.2)
        elif route == "/to-http":
            self._redirect(f"http://127.0.0.1:{site.port}/file")
        elif route == "/to-file-scheme":
            self._redirect("file:///etc/passwd")
        elif route == "/declared-too-big":
            self.send_response(200)
            self.send_header("Content-Length", str(site.big))
            self.end_headers()
            self.wfile.write(b"x" * 16)
        elif route == "/undeclared-too-big":
            self.send_response(200)
            self.send_header("Connection", "close")
            self.end_headers()  # no Content-Length: the body ends when the connection closes
            self.wfile.write(b"x" * site.big)
            self.close_connection = True
        else:
            self._send(404, b"not here")

    def _send(self, status: int, body: bytes) -> None:
        self.send_response(status)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _redirect(self, location: str) -> None:
        self.send_response(302)
        self.send_header("Location", location)
        self.send_header("Content-Length", "0")
        self.end_headers()


class _Server(ThreadingHTTPServer):
    daemon_threads = True

    def handle_error(self, request, client_address):  # a client that hung up: expected here
        pass


class _Site:
    def __init__(self, directory):
        certfile, keyfile = _self_signed_cert(directory)
        self.certfile = certfile
        self.paths: list[str] = []
        self.big = 0
        self.redirect_body = b""
        self.httpd = _Server(("127.0.0.1", 0), _Handler)
        self.httpd.site = self  # type: ignore[attr-defined]
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.load_cert_chain(certfile, keyfile)
        self.httpd.socket = context.wrap_socket(self.httpd.socket, server_side=True)
        self.port = self.httpd.server_address[1]
        self.url = f"https://127.0.0.1:{self.port}"
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.thread.start()

    def stop(self) -> None:
        self.httpd.shutdown()
        self.httpd.server_close()


@pytest.fixture
def site(tmp_path, monkeypatch):
    cert_dir = tmp_path / "tls"
    cert_dir.mkdir()
    s = _Site(cert_dir)
    monkeypatch.setenv("SSL_CERT_FILE", str(s.certfile))
    monkeypatch.delenv("SSL_CERT_DIR", raising=False)
    for proxy in ("https_proxy", "HTTPS_PROXY", "http_proxy", "HTTP_PROXY", "all_proxy", "ALL_PROXY"):
        monkeypatch.delenv(proxy, raising=False)
    yield s
    s.stop()


@pytest.fixture
def public_name(monkeypatch):
    """``PUBLIC_NAME`` looks public to the redirect check and connects to 127.0.0.1.

    This is the documented rebinding limit put to use: ``scrape.refuse_private`` asks
    ``getaddrinfo(host, port, type=SOCK_STREAM)``, the connection ``getaddrinfo(host, port, 0,
    SOCK_STREAM)``. Only so can a test follow an ALLOWED redirect without the internet."""
    real = socket.getaddrinfo

    def resolve(host, port, *args, **kwargs):
        if host != PUBLIC_NAME:
            return real(host, port, *args, **kwargs)
        address = "93.184.216.34" if not args and "type" in kwargs else "127.0.0.1"
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (address, port))]

    monkeypatch.setattr(socket, "getaddrinfo", resolve)


def _leftovers(directory) -> list[str]:
    return sorted(p.name for p in directory.iterdir() if p.name.endswith(".part"))


# -- the good path ----------------------------------------------------------------------------


def test_fetch_writes_the_file_after_its_sha256_matched(site, tmp_path):
    dest = tmp_path / "out" / "drivers.zip"
    reply = server.FileFetch(f"{site.url}/file", str(dest), DIGEST)
    assert reply == f"Fetched {len(PAYLOAD)} bytes to {dest} (sha256:{DIGEST})"
    assert dest.read_bytes() == PAYLOAD
    assert _leftovers(dest.parent) == []


def test_an_upper_case_digest_is_the_same_digest(site, tmp_path):
    dest = tmp_path / "f.bin"
    server.FileFetch(f"{site.url}/file", str(dest), DIGEST.upper())
    assert dest.read_bytes() == PAYLOAD


def test_an_existing_file_is_replaced_and_keeps_its_mode(site, tmp_path):
    dest = tmp_path / "private.bin"
    dest.write_bytes(b"old")
    os.chmod(dest, 0o600)
    server.FileFetch(f"{site.url}/file", str(dest), DIGEST)
    assert dest.read_bytes() == PAYLOAD
    if os.name != "nt":
        assert dest.stat().st_mode & 0o777 == 0o600


# -- the digest ---------------------------------------------------------------------------------


def test_a_wrong_sha256_leaves_the_target_untouched_and_no_part(site, tmp_path):
    dest = tmp_path / "keep.bin"
    dest.write_bytes(b"precious")
    wrong = hashlib.sha256(b"something else").hexdigest()
    out = tool_error(lambda: server.FileFetch(f"{site.url}/file", str(dest), wrong))
    assert out.startswith("FileFetch error: sha256 mismatch")
    assert DIGEST in out and wrong in out
    assert dest.read_bytes() == b"precious"
    assert _leftovers(tmp_path) == []


@pytest.mark.parametrize("bad", ["", "abc", "g" * 64, DIGEST + "0", "sha256:" + DIGEST])
def test_a_malformed_sha256_is_refused_before_any_request(site, tmp_path, bad):
    out = tool_error(lambda: server.FileFetch(f"{site.url}/file", str(tmp_path / "f"), bad))
    assert out.startswith("FileFetch error: sha256 must be 64 hex characters")
    assert site.paths == []
    assert list(tmp_path.iterdir()) == [tmp_path / "tls"]


# -- schemes and redirects ----------------------------------------------------------------------


@pytest.mark.parametrize("url", ["http://127.0.0.1:1/file", "file:///etc/passwd", "ftp://127.0.0.1/f", "//x/y"])
def test_only_https_is_fetched(site, tmp_path, url):
    out = tool_error(lambda: server.FileFetch(url, str(tmp_path / "f"), DIGEST))
    assert out.startswith("FileFetch error: only https:// URLs can be fetched")
    assert not (tmp_path / "f").exists()


def test_a_redirect_to_a_private_address_is_refused(site, tmp_path):
    dest = tmp_path / "keep.bin"
    dest.write_bytes(b"precious")
    out = tool_error(lambda: server.FileFetch(f"{site.url}/to-loopback", str(dest), DIGEST))
    assert "refusing a redirect to a private or local address" in out
    assert site.paths == ["/to-loopback"]  # the target of the redirect was never asked
    assert dest.read_bytes() == b"precious"
    assert _leftovers(tmp_path) == []


def test_a_redirect_to_http_is_refused(site, tmp_path):
    out = tool_error(lambda: server.FileFetch(f"{site.url}/to-http", str(tmp_path / "f"), DIGEST))
    assert "only https:// URLs can be fetched" in out
    assert site.paths == ["/to-http"]
    assert not (tmp_path / "f").exists()
    assert _leftovers(tmp_path) == []


def test_a_redirect_to_a_file_url_is_refused(site, tmp_path):
    # urllib itself refuses a redirect to a scheme other than http/https/ftp, before any handler
    out = tool_error(lambda: server.FileFetch(f"{site.url}/to-file-scheme", str(tmp_path / "f"), DIGEST))
    assert "is not allowed" in out
    assert not (tmp_path / "f").exists()
    assert _leftovers(tmp_path) == []


def test_a_redirect_to_a_public_https_address_is_followed(site, tmp_path, public_name):
    dest = tmp_path / "f"
    server.FileFetch(f"{site.url}/to-public", str(dest), DIGEST)
    assert dest.read_bytes() == PAYLOAD
    assert site.paths == ["/to-public", "/file"]


def test_a_redirect_s_own_body_is_never_read(site, tmp_path, public_name):
    # CPython's redirect handler reads the 30x body with a bare fp.read() unless it is closed first
    dest = tmp_path / "f"
    site.redirect_body = b"r" * (40 * 1024 * 1024)  # made before tracing: the server is in this process
    was_tracing = tracemalloc.is_tracing()
    tracemalloc.start()
    tracemalloc.reset_peak()
    try:
        server.FileFetch(f"{site.url}/to-public-with-a-big-body", str(dest), DIGEST)
        _, peak = tracemalloc.get_traced_memory()
    finally:
        if not was_tracing:
            tracemalloc.stop()
    assert dest.read_bytes() == PAYLOAD
    assert peak < 8 * 1024 * 1024, f"{peak} bytes allocated: the redirect body was read"


# -- size cap -----------------------------------------------------------------------------------


def test_a_declared_length_over_the_cap_fails_before_any_byte_is_written(site, tmp_path, monkeypatch):
    monkeypatch.setattr(file_fetch, "FETCH_MAX_BYTES", 1024)
    site.big = 1025
    out = tool_error(lambda: server.FileFetch(f"{site.url}/declared-too-big", str(tmp_path / "f"), DIGEST))
    assert "larger than 1024 bytes" in out
    assert not (tmp_path / "f").exists()
    assert _leftovers(tmp_path) == []


def test_a_body_over_the_cap_without_a_length_is_cut_off(site, tmp_path, monkeypatch):
    monkeypatch.setattr(file_fetch, "FETCH_MAX_BYTES", 4096)
    site.big = 4097
    out = tool_error(lambda: server.FileFetch(f"{site.url}/undeclared-too-big", str(tmp_path / "f"), DIGEST))
    assert "larger than 4096 bytes" in out
    assert not (tmp_path / "f").exists()
    assert _leftovers(tmp_path) == []


def test_a_body_exactly_at_the_cap_is_fine(site, tmp_path, monkeypatch):
    monkeypatch.setattr(file_fetch, "FETCH_MAX_BYTES", len(PAYLOAD))
    dest = tmp_path / "f"
    server.FileFetch(f"{site.url}/file", str(dest), DIGEST)
    assert dest.read_bytes() == PAYLOAD


# -- failures -----------------------------------------------------------------------------------


def test_an_untrusted_certificate_is_refused(site, tmp_path, monkeypatch):
    monkeypatch.delenv("SSL_CERT_FILE")
    monkeypatch.setenv("SSL_CERT_FILE", str(tmp_path / "no-such-ca.pem"))
    monkeypatch.setenv("SSL_CERT_DIR", str(tmp_path / "no-such-dir"))
    out = tool_error(lambda: server.FileFetch(f"{site.url}/file", str(tmp_path / "f"), DIGEST))
    assert "CERTIFICATE_VERIFY_FAILED" in out
    assert not (tmp_path / "f").exists()
    assert _leftovers(tmp_path) == []


def test_an_http_error_is_an_error_and_leaves_nothing(site, tmp_path):
    out = tool_error(lambda: server.FileFetch(f"{site.url}/missing", str(tmp_path / "f"), DIGEST))
    assert "404" in out
    assert not (tmp_path / "f").exists()
    assert _leftovers(tmp_path) == []


def test_a_directory_target_is_refused_before_any_request(site, tmp_path):
    out = tool_error(lambda: server.FileFetch(f"{site.url}/file", str(tmp_path), DIGEST))
    assert "is a directory" in out
    assert site.paths == []


@pytest.mark.parametrize("timeout", [0, -1, 3601])
def test_the_timeout_must_be_between_one_second_and_an_hour(site, tmp_path, timeout):
    out = tool_error(lambda: server.FileFetch(f"{site.url}/file", str(tmp_path / "f"), DIGEST, timeout=timeout))
    assert out.startswith("FileFetch error: timeout must be 1 to 3600 seconds")
    assert site.paths == []


def test_a_run_past_its_deadline_stops_and_leaves_nothing(site, tmp_path, monkeypatch):
    clock = iter([0.0] + [10_000.0] * 1000)  # the deadline is read once, then every piece is late
    monkeypatch.setattr(file_fetch.time, "monotonic", lambda: next(clock))
    out = tool_error(lambda: server.FileFetch(f"{site.url}/file", str(tmp_path / "f"), DIGEST, timeout=5))
    assert "took longer than 5 seconds" in out
    assert not (tmp_path / "f").exists()
    assert _leftovers(tmp_path) == []


def test_a_server_that_drips_is_stopped_at_the_timeout(site, tmp_path):
    started = time.monotonic()
    out = tool_error(lambda: server.FileFetch(f"{site.url}/drip", str(tmp_path / "f"), DIGEST, timeout=1))
    assert "took longer than 1 seconds" in out
    assert time.monotonic() - started < 6  # the whole drip takes 20 s
    assert not (tmp_path / "f").exists()
    assert _leftovers(tmp_path) == []


def test_the_partial_file_is_not_put_s(site, tmp_path):
    # a put to the same path keeps its own <remote>.part: a FileFetch must neither use nor delete it
    dest = tmp_path / "f"
    puts_part = tmp_path / "f.part"
    puts_part.write_bytes(b"a put in progress")
    tool_error(lambda: server.FileFetch(f"{site.url}/file", str(dest), "0" * 64))
    assert puts_part.read_bytes() == b"a put in progress"
    assert file_fetch.PART_SUFFIX == ".fetch.part"


# -- the tool's place ---------------------------------------------------------------------------


def test_filefetch_is_a_tier3_file_tool_on_every_os_that_declares_its_runtime():
    assert "FileFetch" in TOOL_TIERS["tier3"]
    assert "FileFetch" not in LINUX_EXCLUDED_TOOLS
    assert TOOL_CATEGORIES["FileFetch"] is ToolCategory.FILE
    assert declared_runtime({"timeout": 900}) == 960  # the stale-task sweep waits for it


def test_logs_carry_sizes_never_the_url_or_the_path(site, tmp_path, caplog):
    caplog.set_level(logging.DEBUG, logger="remoteos")
    marker = "m" + os.urandom(4).hex()
    dest = tmp_path / marker
    server.FileFetch(f"{site.url}/file?{marker}", str(dest), DIGEST)
    tool_error(lambda: server.FileFetch(f"{site.url}/to-loopback?{marker}", str(dest), DIGEST))
    assert caplog.records
    assert marker not in caplog.text
    assert str(site.port) not in caplog.text
