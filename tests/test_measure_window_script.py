"""``scripts/test-measure-window.sh`` (#151): the try-out of a made-up box leaves nothing behind.

Its first version stopped only a shell wrapper, and its gateway went on listening. So after each case
here (success, a failure halfway, a used port, Ctrl-C) no process and no file may be left. The script
is the real one and its gateway is the real command. A small wrapper writes the first counter at once,
but leaves the 60 s for which a call counts. With a shorter time, a slow machine would forget the call
before the script looks at the count. The wrapper also writes down each PID it runs as.
"""

from __future__ import annotations

import os
import signal
import socket
import subprocess
import sys
import time
from pathlib import Path

import pytest
from fleet_harness import free_port, hermetic_child_env

SCRIPT = Path(__file__).parents[1] / "scripts" / "test-measure-window.sh"

WRAPPER = """#!{python}
import os, sys
with open({pids!r}, "a") as f:
    f.write(" ".join([str(os.getpid()), *(a for a in sys.argv if a in ("add", "expose", "allow", "serve"))]) + "\\n")
from remoteos.gateway import cli, measure
measure.Measurement.__init__.__kwdefaults__.update(write_s=0.2, refresh_s=0.2)
def lock_taken(when):
    measure.Measurement._locked_at = property(lambda self: when, lambda self, value: None)
lock_taken(float("-inf"))  # long ago, so the first counter does not wait for a minute
{patch}
cli.main()
"""


class Run:
    def __init__(self, tmp: Path, port: int, patch: str = "", script: Path = SCRIPT) -> None:
        self.tmp = tmp
        self.files = tmp / "tmpdir"
        self.files.mkdir()
        self.pids = tmp / "pids"
        self.port = port
        gateway = tmp / "remoteos-gateway"
        gateway.write_text(WRAPPER.format(python=sys.executable, pids=str(self.pids), patch=patch))
        gateway.chmod(0o755)
        env = {**hermetic_child_env(tmp), "TMPDIR": str(self.files), "GATEWAY": str(gateway), "PORT": str(port),
               "CURL_HOME": str(tmp),  # where curl looks for a .curlrc first
               "http_proxy": "http://127.0.0.1:9", "all_proxy": "http://127.0.0.1:9"}  # must not be used
        self.process = subprocess.Popen(  # its own group: Ctrl-C reaches the script and its children only
            ["bash", str(script)], env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
            start_new_session=True,
        )

    def finish(self) -> tuple[int, str]:
        output = self.process.communicate(timeout=90)[0]
        return self.process.returncode, output

    def started(self) -> list[int]:
        """The PIDs the gateway command ran as."""
        return [int(line.split()[0]) for line in self._lines()]

    def serving(self) -> bool:
        return any(line.endswith(" serve") for line in self._lines())

    def commands(self) -> list[str]:
        return [line.split()[1] for line in self._lines() if " " in line]

    def _lines(self) -> list[str]:
        return self.pids.read_text().splitlines() if self.pids.exists() else []

    def assert_nothing_is_left(self) -> None:
        assert os.listdir(self.files) == []
        for pid in self.started():
            with pytest.raises(ProcessLookupError):
                os.kill(pid, 0)
        with pytest.raises(ProcessLookupError):  # nobody at all is left in the script's process group
            os.killpg(self.process.pid, 0)
        if self.serving():
            with socket.socket() as probe:
                probe.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
                probe.bind(("127.0.0.1", self.port))


@pytest.fixture
def run(tmp_path):
    runs: list[Run] = []

    def start(port: int, patch: str = "", script: Path = SCRIPT) -> Run:
        runs.append(Run(tmp_path, port, patch, script))
        return runs[-1]

    yield start
    for one in runs:  # only when a test failed: its own process group, nothing else
        try:
            os.killpg(one.process.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        if one.process.poll() is None:
            one.process.wait(timeout=10)


def test_success_checks_everything_and_leaves_nothing(run):
    script = run(free_port())
    code, output = script.finish()

    assert code == 0, output
    seen = ("status 503", "window: unmapped fake-box (fake-account)", '"fake-box": 1', "kind=unmapped", "OK: flagged")
    for text in seen:
        assert text in output
    assert script.serving()
    script.assert_nothing_is_left()


@pytest.mark.parametrize(
    ("patch", "why"),
    [
        ("measure.Measurement._flags = lambda *args: []", "the flag"),
        ("measure.CallCounter.count = lambda *args: 0", "the count"),
        ("sys.exit('broken') if 'serve' in sys.argv else None", "gateway ended"),
    ],
)
def test_a_failure_halfway_fails_the_script_and_leaves_nothing(run, patch, why):
    script = run(free_port(), patch)
    code, output = script.finish()

    assert code == 1, output
    assert why in output and "OK: flagged and counted" not in output  # "OK" alone can be in a random name
    assert script.serving()
    script.assert_nothing_is_left()


@pytest.mark.parametrize("failing", ["add", "expose", "allow"])
def test_a_failed_setup_command_stops_the_script_at_once(run, failing):
    script = run(free_port(), f"sys.exit('setup broke here') if {failing!r} in sys.argv else None")
    code, output = script.finish()

    assert code == 1
    assert script.commands() == ["add", "expose", "allow"][: ["add", "expose", "allow"].index(failing) + 1]
    assert "FAILED: the setup" in output and "setup broke here" in output
    script.assert_nothing_is_left()


def test_the_callers_curlrc_is_not_read(run, tmp_path):
    (tmp_path / ".curlrc").write_text(f'trace-ascii = "{tmp_path}/curlrc-was-read"\n')
    script = run(free_port())
    code, output = script.finish()

    assert code == 0, output
    assert not (tmp_path / "curlrc-was-read").exists()
    script.assert_nothing_is_left()


def test_a_used_port_stops_it_before_any_gateway_runs_and_the_other_one_stays(run):
    with socket.socket() as other:
        other.bind(("127.0.0.1", 0))
        other.listen()
        script = run(other.getsockname()[1])
        code, output = script.finish()

        assert code == 1 and "already in use" in output
        assert not script.serving()
        script.assert_nothing_is_left()
        with socket.create_connection(other.getsockname(), timeout=5):
            pass


def test_another_listener_is_not_taken_for_our_gateway(run):
    """The port was free at the first look. Something else answers there by the time ours starts."""
    patch = (
        "if 'serve' in sys.argv:\n"
        "    import subprocess, time\n"
        "    code = 'import http.server as h; h.HTTPServer((\"127.0.0.1\", %s), h.BaseHTTPRequestHandler)"
        ".serve_forever()' % sys.argv[sys.argv.index('--port') + 1]\n"
        "    other = subprocess.Popen([sys.executable, '-c', code])\n"
        "    import signal\n"
        "    signal.signal(signal.SIGTERM, lambda *a: (other.kill(), other.wait(), sys.exit(0)))\n"
        "    time.sleep(60)\n"
    )
    script = run(free_port(), patch)
    code, output = script.finish()

    assert code == 1 and "is not the listener" in output, output
    script.assert_nothing_is_left()


@pytest.mark.parametrize("when", ["at once", "while the gateway runs"])
@pytest.mark.parametrize(("how", "code"), [(signal.SIGINT, 130), (signal.SIGTERM, 143)])
def test_ctrl_c_stops_the_gateway_too_and_leaves_nothing(run, when, how, code):
    # It never gets its first counter, so the script waits for it until the signal comes.
    script = run(free_port(), 'lock_taken(float("inf"))')
    deadline = time.monotonic() + 30

    def ready() -> bool:
        if when == "at once":
            return bool(os.listdir(script.files))
        with socket.socket() as probe:
            return script.serving() and probe.connect_ex(("127.0.0.1", script.port)) == 0

    while not ready():
        assert script.process.poll() is None and time.monotonic() < deadline
        time.sleep(0.02)
    os.killpg(script.process.pid, how)  # what a terminal does: the script and its children

    got, output = script.finish()
    assert got == code, output
    script.assert_nothing_is_left()


@pytest.mark.parametrize("line", ["    local status=$?\n", "    trap - EXIT\n"])
def test_a_second_signal_as_the_clean_up_starts_does_not_stop_it(run, tmp_path, line):
    """Seen once in CI with Ctrl-C (#162): exit code 130, and the folder was still there. SIGTERM here: whether
    bash runs the trap of a second SIGINT depends on what it was doing at the first one."""
    text = SCRIPT.read_text()
    assert text.count(line) == 1
    twice = tmp_path / "signalled-twice.sh"
    twice.write_text(text.replace(line, f"{line}    kill -TERM $$\n"))
    script = run(free_port(), 'lock_taken(float("inf"))', twice)
    deadline = time.monotonic() + 30
    while not script.serving():
        assert script.process.poll() is None and time.monotonic() < deadline
        time.sleep(0.02)
    os.killpg(script.process.pid, signal.SIGTERM)

    got, output = script.finish()
    assert got == 143, output
    script.assert_nothing_is_left()
