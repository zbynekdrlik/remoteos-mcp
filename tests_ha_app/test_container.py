"""The Home Assistant app for real (#162): the image built as the Supervisor builds it, and run as it runs it.

Needs Docker and a free port 8092, so it is its own CI job (``testpaths`` keeps it out of ``pytest``).
``REMOTEOS_SOURCE`` is the archive of the commit under test. Without it the build takes the release that
``config.yaml`` names, as on a device: CI does that after the release exists.
"""

from __future__ import annotations

import http.server
import json
import os
import re
import socket
import socketserver
import subprocess
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parent.parent
APP = ROOT / "homeassistant" / "remoteos_mcp"
CONFIG = yaml.safe_load((APP / "config.yaml").read_text())
IMAGE = f"local/amd64-app-remoteos_mcp:{CONFIG['version']}"
NAME = "app_local_remoteos_mcp"  # the Supervisor's name for it (docker/app.py, slug_to_name)
SUPERVISOR = "ghcr.io/home-assistant/amd64-hassio-supervisor:2026.12.0"
URL = "http://127.0.0.1:8092"
# Idle, without the page cache. Home Assistant devices are small: growth past this is a decision.
MAX_IDLE_MB = 130


def docker(*args: str, check: bool = True) -> str:
    done = subprocess.run(["docker", *args], stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    assert not check or done.returncode == 0, done.stdout
    return done.stdout


def run(data: Path, *, protected: bool = False) -> None:
    """What Supervisor 2026.12.0 makes of this config.yaml (docker/app.py, ``run``), as far as the app uses it."""
    docker(
        "run", "--detach", "--name", NAME, "--init", "--network", "host", "--uts", "host",
        "--tmpfs", "/dev/shm", "--oom-score-adj", "200",
        "--env", "TZ=Europe/Bratislava", "--env", "SUPERVISOR_SOCKET=/run/supervisor/api/supervisor.sock",
        "--volume", "/dev:/dev:ro", "--volume", f"{data}:/data",
        "--volume", f"{data.parent / 'api'}:/run/supervisor/api:ro",
        *([] if protected else ["--volume", "/run/docker.sock:/run/docker.sock:ro"]),
        IMAGE,
    )  # fmt: skip


def remove() -> None:
    docker("rm", "--force", NAME, check=False)


def health() -> dict:
    """``/health`` once the server answers; a container that ended fails at once, with its log."""
    for _ in range(120):
        try:
            with urllib.request.urlopen(f"{URL}/health", timeout=5) as reply:
                return json.load(reply)
        except OSError:
            assert docker("inspect", "-f", "{{.State.Running}}", NAME).strip() == "true", docker("logs", NAME)
            time.sleep(0.5)
    raise AssertionError("no answer on /health: " + docker("logs", NAME))


def post(method: str, params: dict, key: str | None) -> tuple[int, dict]:
    headers = {"Content-Type": "application/json", "Accept": "application/json, text/event-stream"}
    if key:
        headers["Authorization"] = f"Bearer {key}"
    body = json.dumps({"jsonrpc": "2.0", "id": 1, "method": method, "params": params}).encode()
    try:
        with urllib.request.urlopen(urllib.request.Request(f"{URL}/mcp", body, headers), timeout=60) as reply:
            text = reply.read().decode()
            events = re.findall(r"^data: (.*)$", text, re.MULTILINE)
            return reply.status, json.loads(events[-1] if events else text)
    except urllib.error.HTTPError as refused:
        return refused.code, {}


def initialize(key: str | None) -> tuple[int, dict]:
    client = {"name": "test", "version": "1"}
    return post("initialize", {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": client}, key)


def call(key: str, tool: str, **arguments) -> dict:
    status, reply = post("tools/call", {"name": tool, "arguments": arguments}, key)
    assert status == 200, status
    return reply["result"]


def shell(key: str, command: str) -> str:
    result = call(key, "Shell", command=command)["structuredContent"]
    assert result["exit_code"] == 0, result
    return result["stdout"]


@pytest.fixture(scope="module")
def image():
    source = os.environ.get("REMOTEOS_SOURCE")
    docker(
        "buildx", "build", str(APP), "--load", "--tag", IMAGE, "--platform", "linux/amd64", "--pull",
        "--build-arg", f"BUILD_VERSION={CONFIG['version']}", "--build-arg", "BUILD_ARCH=amd64",
        *(["--build-arg", f"REMOTEOS_SOURCE={source}"] if source else []),
    )  # fmt: skip
    yield IMAGE
    docker("rmi", "--force", IMAGE, check=False)


class SupervisorStandIn(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        body = json.dumps({"asked": self.path}).encode()
        self.send_response(200)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *_):  # the default one needs a TCP client address
        pass


@pytest.fixture(scope="module")
def supervisor(data):
    """The Supervisor's side of the app's API socket."""
    with socketserver.UnixStreamServer(str(data.parent / "api" / "supervisor.sock"), SupervisorStandIn) as listener:
        threading.Thread(target=listener.serve_forever, daemon=True).start()
        yield
        listener.shutdown()


@pytest.fixture(scope="module")
def data(image, tmp_path_factory):
    """The app's /data; the Supervisor's socket folder is next to it."""
    folder = tmp_path_factory.mktemp("app") / "data"
    folder.mkdir()
    (folder.parent / "api").mkdir()
    yield folder
    docker("run", "--rm", "--volume", f"{folder}:/data", image, "rm", "-f", "/data/auth_key", check=False)


@pytest.fixture(scope="module")
def key(data):
    """The app, running, and its key, read with the command of DOCS.md."""
    remove()
    run(data)
    health()
    read = re.search(r"^ssh <device> '(.*)' \\$", (APP / "DOCS.md").read_text(), re.MULTILINE)
    done = subprocess.run(["sh", "-c", read[1]], capture_output=True, text=True, check=True)
    yield done.stdout.strip()
    remove()


def test_the_supervisor_s_own_schema_takes_the_config_and_knows_every_key():
    """Its schema drops what it does not know, so a misspelled right would silently be missing."""
    check = (
        "import json, sys; from supervisor.apps.validate import SCHEMA_APP_CONFIG;"
        "given = json.load(sys.stdin); valid = SCHEMA_APP_CONFIG(dict(given));"
        "print('UNKNOWN', sorted(set(given) - set(valid)), valid['hassio_role'], valid['startup'].value)"
    )
    done = subprocess.run(
        ["docker", "run", "--rm", "--interactive", "--entrypoint", "python3", SUPERVISOR, "-c", check],
        input=json.dumps(CONFIG), capture_output=True, text=True,
    )  # fmt: skip
    assert done.returncode == 0, done.stderr
    assert done.stdout.strip().endswith("UNKNOWN [] manager services"), done.stdout + done.stderr


def test_health_gives_the_app_s_version_and_the_device_s_hostname(key):
    answer = health()
    assert answer["status"] == "ok" and answer["version"] == CONFIG["version"] and answer["admin"] is True
    assert answer["hostname"] == socket.gethostname()
    assert answer["os"].startswith("Alpine Linux") and "Home Assistant" in answer["os"]


def test_only_the_key_gets_in(key):
    assert re.fullmatch(r"[0-9a-f]{64}", key)
    assert initialize(None)[0] == 401
    assert initialize("0" * 64)[0] == 401
    status, reply = initialize(key)
    assert status == 200 and socket.gethostname() in reply["result"]["instructions"]


def test_shell_manages_docker(key):
    assert NAME in shell(key, "docker ps --format '{{.Names}}'")


def test_shell_reaches_the_supervisor_with_the_command_of_the_docs(key, supervisor):
    command = re.search(r"^- The Supervisor API: `(curl .*?)`", (APP / "DOCS.md").read_text(), re.MULTILINE)
    assert json.loads(shell(key, command[1])) == {"asked": "/supervisor/info"}


def test_the_key_is_in_no_log_command_line_child_environment_or_image(key):
    assert "REMOTEOS_AUTH_KEY" not in shell(key, "env") and key not in shell(key, "env")
    command_lines = shell(key, r"cat /proc/[0-9]*/cmdline | tr '\0' ' '")
    assert "-m remoteos" in command_lines and key not in command_lines
    assert key not in docker("logs", NAME) and key not in docker("inspect", NAME)
    assert shell(key, "stat -c %a /data/auth_key").strip() == "600"
    # no stderr in the probe: docker() merges it into stdout in no fixed order (main run 48505275373)
    assert docker("run", "--rm", IMAGE, "sh", "-c", "test -e /data && echo present || echo none").strip() == "none"


def test_self_upgrade_and_the_updater_refuse_and_change_nothing(key):
    result = call(key, "SelfUpgrade", ref="main")
    assert result["isError"] and "ha apps update local_remoteos_mcp" in result["content"][0]["text"]
    command = "/opt/remoteos-mcp-venv/bin/python -m remoteos.updater"
    updater = call(key, "Shell", command=command)["structuredContent"]
    assert updater["exit_code"] == 1 and "ha apps update local_remoteos_mcp" in updater["stderr"]
    assert shell(key, "ls /etc/remoteos-mcp").split() == ["home-assistant-app"]


def test_the_memory_at_rest_is_small(key):
    """Runs after the calls above, so it is the memory of a server that has worked."""
    time.sleep(5)
    # The server's own cgroup: memory.current also counts the page cache, which the kernel takes back.
    stat = dict(line.split() for line in shell(key, "cat /sys/fs/cgroup/memory.stat").splitlines())
    used = {name: int(stat[name]) / 1e6 for name in ("anon", "file", "kernel")}
    size = int(docker("image", "inspect", "-f", "{{.Size}}", IMAGE)) / 1e6
    line = "idle memory: " + ", ".join(f"{name} {mb:.0f} MB" for name, mb in used.items()) + f"; image {size:.0f} MB"
    print(line, "|", docker("stats", "--no-stream", "--format", "{{.MemUsage}}", NAME).strip())
    if summary := os.environ.get("GITHUB_STEP_SUMMARY"):
        Path(summary).write_text(f"Home Assistant app {CONFIG['version']}: {line}\n")
    assert used["anon"] + used["kernel"] < MAX_IDLE_MB, line


def test_a_new_container_keeps_the_key(key, data):
    """What an update or a rebuild does: the container goes, /data stays. A stop is no failure (exit code 0)."""
    docker("stop", "--time", "10", NAME)
    assert docker("inspect", "-f", "{{.State.ExitCode}}", NAME).strip() == "0"
    log = docker("logs", NAME)
    remove()
    run(data)
    health()
    assert initialize(key)[0] == 200 and initialize(None)[0] == 401
    assert key not in log + docker("logs", NAME) and "a new key was created" not in docker("logs", NAME)


def test_with_protection_mode_on_it_stops_and_says_why(key, data):
    remove()
    run(data, protected=True)
    assert docker("wait", NAME).strip() == "1"
    assert "turn Protection mode OFF" in docker("logs", NAME)


def test_a_source_of_another_version_is_refused(image):
    """The app can never show one version and run another."""
    release = "https://github.com/zbynekdrlik/remoteos-mcp/archive/refs/tags/v0.7.0.dev81.tar.gz"
    command = ["docker", "buildx", "build", str(APP), "--build-arg", "BUILD_VERSION=0.0.1"]
    done = subprocess.run([*command, "--build-arg", f"REMOTEOS_SOURCE={release}"], capture_output=True, text=True)
    assert done.returncode != 0
    assert "the source is remoteos 0.7.0.dev81, config.yaml says 0.0.1" in done.stderr
