"""The shop PC skill's set-autologon.sh (#141), run whole with a fake ssh on PATH.

It carries Windows passwords, so these tests pin what reaches ssh: only the values of the named
environment variables, only on stdin, only to the host whose key was given. They also pin that the
wrapper never reports a success, or a known state, that the PC did not report itself.
"""

from __future__ import annotations

import base64
import json
import os
import re
import signal
import subprocess
import sys
import time
from pathlib import Path

import pytest

SKILL = Path(__file__).resolve().parent.parent / ".claude" / "skills" / "slovnormal-shop-pc"
SCRIPT = SKILL / "set-autologon.sh"
IP = "192.0.2.10"
ACCOUNT = "testadmin"
HOST_KEY = "ssh-ed25519 " + base64.b64encode(
    b"\x00\x00\x00\x0bssh-ed25519\x00\x00\x00\x20" + bytes(range(32))).decode()
CURRENT = "Old Žltý $(id) `x` \"q\" 1"
NEW = "New-kôň-2!"
RUSTDESK = "Rd \\ \"x\" kôň-3"

FAKE_SSH = """#!{python}
import json, os, sys
from pathlib import Path
here = Path(__file__).resolve().parent
plan = json.loads((here / "plan.json").read_text())
argv = sys.argv[1:]
known = [a.split("=", 1)[1] for a in argv if a.startswith("UserKnownHostsFile=")]
stdin = sys.stdin.read()
(here / "call.json").write_text(json.dumps({{
    "argv": argv, "env": dict(os.environ), "stdin": stdin,
    "known_hosts": Path(known[0]).read_text() if known else None,
    "known_hosts_path": known[0] if known else None,
}}))
sys.stdout.write(plan["out"])
sys.stderr.write(plan["err"])
sys.exit(plan["rc"])
"""

FAKE_TIMEOUT = "#!/bin/sh\nexit 124\n"


class Box:
    def __init__(self, tmp_path: Path) -> None:
        self.bin = tmp_path / "bin"
        self.tmp = tmp_path / "tmp"
        self.bin.mkdir()
        self.tmp.mkdir()
        self.key = tmp_path / "host_key.pub"
        self.key.write_text(HOST_KEY + " comment@pc\r\n")
        self.tool("ssh", FAKE_SSH.format(python=sys.executable))
        self.answers("")

    def tool(self, name: str, text: str) -> None:
        path = self.bin / name
        path.write_text(text)
        path.chmod(0o755)

    def answers(self, out: str, rc: int = 0, err: str = "") -> None:
        (self.bin / "plan.json").write_text(json.dumps({"out": out, "rc": rc, "err": err}))

    def run(self, *args: str, **env: str) -> subprocess.CompletedProcess:
        base = {"PATH": f"{self.bin}:/usr/bin:/bin", "HOME": str(self.tmp), "TMPDIR": str(self.tmp)}
        return subprocess.run(["bash", str(SCRIPT), *args], capture_output=True, text=True, timeout=60,
                              env={**base, **env}, stdin=subprocess.DEVNULL)

    def mode(self, mode: str, *names: str, **env: str) -> subprocess.CompletedProcess:
        values = {"T_SUCASNE": CURRENT, "T_NOVE": NEW, "T_RUSTDESK": RUSTDESK}
        return self.run(mode, IP, ACCOUNT, str(self.key), *names, **{**values, **env})

    @property
    def call(self) -> dict | None:
        path = self.bin / "call.json"
        return json.loads(path.read_text()) if path.exists() else None


@pytest.fixture
def box(tmp_path):
    return Box(tmp_path)


def _b64(text: str) -> str:
    return base64.b64encode(text.encode()).decode()


MODES = [
    ("check", (), "-", "-"),
    ("signin", ("T_SUCASNE",), _b64(CURRENT), "-"),
    ("change", ("T_SUCASNE", "T_NOVE"), _b64(CURRENT), _b64(NEW)),
    ("change-unlock", ("T_SUCASNE", "T_NOVE"), _b64(CURRENT), _b64(NEW)),
    ("change-signin", ("T_SUCASNE", "T_NOVE"), _b64(CURRENT), _b64(NEW)),
    ("change-unlock-signin", ("T_SUCASNE", "T_NOVE"), _b64(CURRENT), _b64(NEW)),
    ("reset", ("-", "T_NOVE"), "-", _b64(NEW)),
    ("reset-signin", ("-", "T_NOVE"), "-", _b64(NEW)),
    ("first", ("-", "T_NOVE"), "-", _b64(NEW)),
    ("first-signin", ("-", "T_NOVE"), "-", _b64(NEW)),
]


@pytest.mark.parametrize(("mode", "names", "current", "new"), MODES)
def test_each_mode_sends_the_script_the_account_the_mode_the_values_and_an_end_line(box, mode, names, current, new):
    box.answers(f"STATE something\r\nRESULT: OK {mode}\r\n")
    result = box.mode(mode, *names)
    assert result.returncode == 0, result.stdout + result.stderr
    script, *rest = box.call["stdin"].split("\n")
    assert base64.b64decode(script) == (SKILL / "ssh-lib.ps1").read_bytes() + (SKILL / "autologon.ps1").read_bytes()
    assert rest == [ACCOUNT, mode, current, new, "END", ""]
    assert "STATE something" in result.stdout


RUSTDESK_MODES = [("rustdesk-check", (), "-"), ("rustdesk", ("T_RUSTDESK",), _b64(RUSTDESK))]


@pytest.mark.parametrize(("mode", "names", "new"), RUSTDESK_MODES)
def test_the_rustdesk_modes_send_the_rustdesk_script_and_only_its_password(box, mode, names, new):
    box.answers(f"STATE something\r\nRESULT: OK {mode}\r\n")
    result = box.mode(mode, *names)
    assert result.returncode == 0, result.stdout + result.stderr
    script, *rest = box.call["stdin"].split("\n")
    assert base64.b64decode(script) == (SKILL / "ssh-lib.ps1").read_bytes() + (SKILL / "rustdesk.ps1").read_bytes()
    assert rest == [ACCOUNT, mode, "-", new, "END", ""]
    seen = json.dumps(box.call["argv"]) + json.dumps(box.call["env"]) + result.stdout + result.stderr
    for secret in (CURRENT, NEW, RUSTDESK):
        assert secret not in seen and _b64(secret) not in seen and json.dumps(secret)[1:-1] not in seen
    assert not any(name.startswith("T_") for name in box.call["env"])


@pytest.mark.parametrize(("mode", "names"), [
    ("rustdesk", ("T_NOVE",)),  # a Windows password is never sent as the RustDesk one
    ("rustdesk", ("T_SUCASNE",)),
    ("rustdesk", ("-",)),
    ("rustdesk", ()),
    ("rustdesk-check", ("T_RUSTDESK",)),
    ("signin", ("T_RUSTDESK",)),  # nor the RustDesk one as a Windows password
    ("change", ("T_SUCASNE", "T_RUSTDESK")),
    ("reset", ("-", "T_RUSTDESK")),
])
def test_the_rustdesk_password_and_the_windows_ones_never_mix(box, mode, names):
    result = box.mode(mode, *names)
    assert result.returncode == 2 and "nothing was sent" in result.stderr and box.call is None, result.stderr


def test_after_unknown_in_a_rustdesk_mode_the_message_asks_for_rustdesk_check(box):
    box.answers("", rc=255)
    err = box.mode("rustdesk", "T_RUSTDESK").stderr
    assert "state UNKNOWN" in err and "rustdesk-check" in err and "not proof" in err and "recorded" in err
    assert "PasswordLastSet" not in err


@pytest.mark.parametrize(("mode", "names"), [(m, n) for m, n, _, _ in MODES])
def test_no_password_is_in_the_argv_the_environment_or_the_output(box, mode, names):
    box.answers(f"RESULT: OK {mode}\n", err="Warning: something\n")
    result = box.mode(mode, *names)
    seen = json.dumps(box.call["argv"]) + json.dumps(box.call["env"]) + result.stdout + result.stderr
    for secret in (CURRENT, NEW):
        assert secret not in seen and _b64(secret) not in seen and json.dumps(secret)[1:-1] not in seen
    assert "T_SUCASNE" not in box.call["env"] and "T_NOVE" not in box.call["env"]


def test_the_remote_command_fits_cmd_exe(box):
    box.answers("RESULT: OK check\n")
    box.mode("check")
    assert len(box.call["argv"][-1]) < 8191 // 2
    assert "-EncodedCommand" in box.call["argv"][-1]


@pytest.mark.parametrize("name", ["-", "1", "@", "*", "#", "?", "$", "!", "_x-y", "a b", "a[0]", "", "é", "x=1",
                                  "a[$(touch pwned)]"])
def test_only_a_plain_variable_name_is_taken(box, name):
    for args in [("change", name, "T_NOVE"), ("change", "T_SUCASNE", name), ("signin", name), ("reset", "-", name)]:
        result = box.mode(*args)
        assert result.returncode == 2, (args, result.stdout, result.stderr)
        assert "nothing was sent" in result.stderr
    assert box.call is None


# What the script sets itself, what bash computes, and what a session has: even an exported one is refused
@pytest.mark.parametrize("name", ["new", "cur", "unlock", "mode", "ip", "account", "value", "work", "script", "REPLY",
                                  "RANDOM", "BASH_VERSION", "IFS", "PATH", "HOME", "_", "TMUX", "SSH_AUTH_SOCK",
                                  "SOME_API_TOKEN", "_NOVE", "T_nove"])
def test_a_shell_or_session_variable_is_never_sent_as_a_password(box, name):
    exported = {} if name in ("PATH", "HOME", "_") else {name: "exported-value"}
    for names in (("T_SUCASNE", name), (name, "T_NOVE")):
        result = box.run("change", IP, ACCOUNT, str(box.key), *names,
                         **{"T_SUCASNE": CURRENT, "T_NOVE": NEW, **exported})
        assert result.returncode == 2, result.stdout + result.stderr
    assert box.call is None


def test_a_new_password_is_never_taken_from_the_name_of_the_current_one(box):
    for args in (("change", "T_NOVE", "T_SUCASNE"), ("reset", "-", "T_SUCASNE")):
        assert box.mode(*args).returncode == 2
    assert box.call is None


def test_the_value_comes_from_the_start_environment_only(box):
    # ${!name} would also resolve bash's own parameters and the script's variables
    source = SCRIPT.read_text()
    assert "/proc/$$/environ" in source and not re.search(r"(?m)^[^#\n]*\$\{!", source)


def test_shell_tracing_never_shows_a_password(box):
    box.answers("RESULT: OK change\n")
    result = box.mode("change", "T_SUCASNE", "T_NOVE", SHELLOPTS="xtrace:verbose")
    assert result.returncode == 0
    for secret in (CURRENT, NEW):
        assert secret not in result.stderr and _b64(secret) not in result.stderr
    assert "New-" not in result.stderr and "Old " not in result.stderr


C, N = "T_SUCASNE", "T_NOVE"


@pytest.mark.parametrize("args", [
    (), ("change",), (C, "unlock"), ("change", C), ("change", C, ""), ("change", C, N, "unlock"), ("change", "", N),
    ("change", "-", N), ("signin",), ("signin", "-"), ("signin", C, N), ("reset", N), ("reset", C, N),
    ("reset", "-", "-"), ("check", C), ("unlock", C, N), ("Change", C, N), ("reset-unlock", "-", N),
    ("signin-change", C, N), ("first", N), ("first", C, N), ("first", "-", "-"), ("first-unlock", "-", N),
])
def test_wrong_arguments_are_refused_before_any_connection(box, args):
    result = box.mode(*args) if args else box.run()
    assert result.returncode == 2, result.stdout + result.stderr
    assert box.call is None


@pytest.mark.parametrize(("mode", "names", "env"), [
    ("signin", ("T_SUCASNE",), {"T_SUCASNE": ""}), ("change", ("T_SUCASNE", "T_NOVE"), {"T_NOVE": ""}),
    ("change", ("T_SUCASNE", "T_NOVE"), {"T_NOVE": CURRENT}), ("change", ("T_SUCASNE", "T_SUCASNE"), {}),
    ("change", ("T_SUCASNE", "T_NOVE"), {"T_NOVE": "two\nlines"}), ("reset", ("-", "T_NOVE"), {"T_NOVE": "tail\r"}),
    ("reset", ("-", "MISSING"), {}), ("reset", ("-", "T_NOVE"), {"T_NOVE": "x" * 128}),
])
def test_an_empty_same_multi_line_or_missing_value_is_refused(box, mode, names, env):
    result = box.mode(mode, *names, **env)
    assert result.returncode == 2 and box.call is None
    assert CURRENT not in result.stderr and "nothing was sent" in result.stderr


@pytest.mark.parametrize(("ip", "account"), [
    ("-oProxyCommand=x", ACCOUNT), ("192.0.2", ACCOUNT), ("host name", ACCOUNT), ("", ACCOUNT),
    (IP, "-x"), (IP, "a b"), (IP, ""), (IP, "x" * 21), (IP, "a'b"),
])
def test_a_bad_address_or_account_is_refused(box, ip, account):
    result = box.run("check", ip, account, str(box.key))
    assert result.returncode == 2 and box.call is None


@pytest.mark.parametrize("text", [
    "", "not a key\n", "ssh-rsa AAAAB3NzaC1yc2EAAAA\n", HOST_KEY + "\n" + HOST_KEY + "\n", "* " + HOST_KEY + "\n",
    HOST_KEY[:-6] + "\n", "@cert-authority " + HOST_KEY + "\n",
])
def test_the_host_key_file_must_hold_exactly_one_ed25519_key(box, text):
    box.key.write_text(text)
    result = box.mode("change", "T_SUCASNE", "T_NOVE")
    assert result.returncode == 2 and box.call is None and "host key" in result.stderr


def test_a_missing_host_key_file_is_refused(box):
    result = box.run("check", IP, ACCOUNT, str(box.key) + ".missing")
    assert result.returncode == 2 and box.call is None and "host key" in result.stderr


def test_ssh_accepts_only_the_given_host_key(box):
    box.answers("RESULT: OK check\n")
    assert box.mode("check").returncode == 0
    assert box.call["known_hosts"] == f"shop-pc {HOST_KEY}\n"
    argv = box.call["argv"]
    assert f"{ACCOUNT}@{IP}" in argv and "accept-new" not in " ".join(argv)
    # What the real ssh client makes of these options against a hostile config (-G only prints, it never connects)
    config = box.tmp / "config"
    config.write_text(
        "Host *\n StrictHostKeyChecking no\n UserKnownHostsFile /hostile\n GlobalKnownHostsFile /hostile\n"
        " KnownHostsCommand /bin/hostile\n VerifyHostKeyDNS yes\n UpdateHostKeys yes\n HostKeyAlias hostile\n"
        " ControlMaster auto\n ControlPath /hostile\n ForwardAgent yes\n HostKeyAlgorithms ssh-rsa\n"
        " BatchMode no\n LogLevel QUIET\n")
    parsed = subprocess.run(["/usr/bin/ssh", "-F", str(config), "-G", *argv], capture_output=True, text=True,
                            timeout=30)
    assert parsed.returncode == 0, parsed.stderr
    options = dict(line.split(" ", 1) for line in parsed.stdout.splitlines() if " " in line)
    expected = {
        "stricthostkeychecking": "true", "globalknownhostsfile": "/dev/null", "hostkeyalias": "shop-pc",
        "userknownhostsfile": box.call["known_hosts_path"], "hostkeyalgorithms": "ssh-ed25519",
        "updatehostkeys": "false", "batchmode": "yes", "controlmaster": "false", "verifyhostkeydns": "false",
        "forwardagent": "no", "loglevel": "INFO",
    }
    assert {key: options.get(key) for key in expected} == expected
    assert options.get("controlpath", "none") == "none"
    assert options.get("knownhostscommand", "none") == "none"
    assert "hostile" not in parsed.stdout


def test_the_work_directory_is_removed(box):
    box.answers("RESULT: FAILED\n", rc=1)
    box.mode("change", "T_SUCASNE", "T_NOVE")
    assert box.call is not None and list(box.tmp.iterdir()) == []


def test_ssh_errors_are_shown_and_only_the_clixml_is_left_out(box):
    clixml = '#< CLIXML\r\n<Objs Version="1.1.0.1"><Obj S="progress">hidden</Obj></Objs>'
    box.answers("", rc=255, err=clixml + "Host key verification failed.\r\nConnection refused\n")
    result = box.mode("change", "T_SUCASNE", "T_NOVE")
    assert "Host key verification failed." in result.stderr and "Connection refused" in result.stderr
    assert "CLIXML" not in result.stderr and "Objs" not in result.stderr and "hidden" not in result.stderr
    assert "state UNKNOWN" in result.stderr and "255" in result.stderr and result.returncode == 3


def test_a_hidden_powershell_error_record_is_mentioned(box):
    box.answers("", rc=1, err='#< CLIXML\n<Objs Version="1.1.0.1"><S S="Error">may quote input</S></Objs>')
    result = box.mode("check")
    assert "PowerShell error" in result.stderr and "may quote input" not in result.stderr


UNKNOWN = [
    ("", 0), ("password changed\n", 0), ("password changed\n", 1), ("RESULT: OK change\n", 1),
    ("RESULT: OK signin\n", 0), ("RESULT: OK change\nmore output\n", 0), ("RESULT: FAILED\n", 0),
    ("RESULT: REFUSED\n", 0), ("x RESULT: OK change\n", 0), ("RESULT: FAILED\n", 255), ("RESULT: OK change2\n", 0),
]


@pytest.mark.parametrize(("out", "rc"), UNKNOWN)
def test_without_the_matching_final_marker_the_state_is_unknown(box, out, rc):
    box.answers(out, rc=rc)
    result = box.mode("change", "T_SUCASNE", "T_NOVE")
    assert result.returncode == 3
    for what in ("state UNKNOWN", "PasswordLastSet", "User may change password", "Winlogon"):
        assert what in result.stderr


@pytest.mark.parametrize("marker", ["RESULT: FAILED", "RESULT: REFUSED"])
def test_a_failure_the_pc_reported_keeps_its_own_state_lines(box, marker):
    box.answers(f"STATE password: CHANGED\r\n{marker}\r\n\r\n", rc=1)
    result = box.mode("change", "T_SUCASNE", "T_NOVE")
    assert result.returncode == 1
    assert "STATE password: CHANGED" in result.stdout and "UNKNOWN" not in result.stderr


def test_a_timeout_is_unknown_and_says_so(box):
    box.tool("timeout", FAKE_TIMEOUT)
    result = box.mode("change", "T_SUCASNE", "T_NOVE")
    assert result.returncode == 3 and "state UNKNOWN" in result.stderr and "time limit" in result.stderr


@pytest.mark.parametrize("number", [signal.SIGTERM, signal.SIGHUP, signal.SIGINT])
def test_a_signal_after_sending_stops_ssh_and_says_unknown(box, number):
    box.tool("ssh", f"""#!{sys.executable}
import os, sys, time
sys.stdin.read()
open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "sent"), "w").write(str(os.getpid()))
time.sleep(60)
""")
    sent = box.bin / "sent"
    process = subprocess.Popen(
        ["bash", str(SCRIPT), "change", IP, ACCOUNT, str(box.key), "T_SUCASNE", "T_NOVE"], text=True,
        env={"PATH": f"{box.bin}:/usr/bin:/bin", "HOME": str(box.tmp), "TMPDIR": str(box.tmp),
             "T_SUCASNE": CURRENT, "T_NOVE": NEW},
        stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    try:
        deadline = time.monotonic() + 20
        while not (sent.exists() and sent.read_text()) and time.monotonic() < deadline:
            time.sleep(0.05)
        process.send_signal(number)
        _, err = process.communicate(timeout=20)
    finally:
        process.kill()
    assert process.returncode == 3 and "state UNKNOWN" in err and "may still be running" in err, err
    with pytest.raises(ProcessLookupError):
        os.kill(int(sent.read_text()), 0)
    assert list(box.tmp.iterdir()) == []


@pytest.mark.parametrize("number", [signal.SIGTERM, signal.SIGHUP, signal.SIGINT])
def test_a_signal_before_sending_never_says_that_something_may_run_on_the_pc(box, number):
    box.tool("iconv", f"""#!/bin/sh
touch {box.bin}/started
sleep 1
exec /usr/bin/iconv "$@"
""")
    process = subprocess.Popen(
        ["bash", str(SCRIPT), "check", IP, ACCOUNT, str(box.key)], text=True,
        env={"PATH": f"{box.bin}:/usr/bin:/bin", "HOME": str(box.tmp), "TMPDIR": str(box.tmp)},
        stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    try:
        deadline = time.monotonic() + 20
        while not (box.bin / "started").exists() and time.monotonic() < deadline:
            time.sleep(0.02)
        process.send_signal(number)
        _, err = process.communicate(timeout=20)
    finally:
        process.kill()
    assert process.returncode == 2 and box.call is None, err
    assert "a signal" in err and "nothing was sent" in err
    assert "running on the PC" not in err and "UNKNOWN" not in err


def test_after_unknown_the_message_asks_for_a_check_that_got_the_lock(box):
    box.answers("", rc=255)
    err = box.mode("change", "T_SUCASNE", "T_NOVE").stderr
    assert "state UNKNOWN" in err and "wait 2 minutes" in err and "another run is active" in err
    assert "not proof" in err  # 2 minutes is a margin
    # Only the time recorded before the run tells whether the password changed
    assert "recorded" in err and "stays UNKNOWN" in err


def test_the_skill_records_a_check_before_each_change_and_compares_after_every_unknown():
    step = SKILL_TEXT.split("9. **The admin account", 1)[1].split("10. **Old accounts", 1)[0]
    assert "right before each change or reset" in step and "PasswordLastSet: now" in step
    table = SKILL_TEXT.split("| Exit | Last line |", 1)[1]
    [unknown] = [line for line in table.splitlines() if line.startswith("| 3 |")]
    for text in ("recorded", "stays UNKNOWN", "not proof", "missing `NOTE` proves nothing", "-EncodedCommand",
                 "does not show which password works", "do not retry or reset", "one failed sign-in"):
        assert text in unknown, text
    leftovers = SKILL_TEXT.split("The processes that an SSH run can have left", 1)[1]
    for text in ("extra evidence, not proof", "none found", "elevated", "`sshd%.exe`", "sshd-session.exe",
                 "Name LIKE 'sshd%.exe'", "cmd.exe", "not readable"):
        assert text in leftovers, text
    assert "none\nleft" not in leftovers and "none left" not in leftovers


@pytest.mark.parametrize("cat", ["", "#!/bin/sh\nexit 0\n"])
def test_lost_output_is_unknown_never_a_result_of_the_pc(box, cat):
    if cat:  # ubuntu-26.04's cat exits 0 when its stdout is closed
        box.tool("cat", cat)
    box.answers("RESULT: OK change\n")
    command = f'bash "{SCRIPT}" change {IP} {ACCOUNT} "{box.key}" T_SUCASNE T_NOVE'
    env = {"PATH": f"{box.bin}:/usr/bin:/bin", "HOME": str(box.tmp), "TMPDIR": str(box.tmp),
           "T_SUCASNE": CURRENT, "T_NOVE": NEW}
    for redirect in ("> /dev/full", ">&-"):
        result = subprocess.run(["bash", "-c", f"{command} {redirect}"], capture_output=True, text=True, env=env,
                                timeout=60, stdin=subprocess.DEVNULL)
        assert result.returncode == 3 and "state UNKNOWN" in result.stderr, (redirect, result.stderr)
    reader, writer = os.pipe()
    os.close(reader)  # the reader of the output is gone
    result = subprocess.run(["bash", "-c", command], stdout=writer, stderr=subprocess.PIPE, text=True, env=env,
                            timeout=60, stdin=subprocess.DEVNULL)
    os.close(writer)
    assert result.returncode == 3 and "state UNKNOWN" in result.stderr


@pytest.mark.parametrize("redirect", ["> /dev/full", ">&-"])
@pytest.mark.parametrize(("out", "rc"), [("RESULT: OK change\n", 0), ("RESULT: FAILED\n", 1),
                                         ("RESULT: REFUSED\n", 1)])
def test_lost_output_is_unknown_when_the_script_is_run_directly(box, redirect, out, rc):
    box.answers(out, rc=rc)  # as `secret exec` runs it: through its first line, not with `bash script`
    command = f'"{SCRIPT}" change {IP} {ACCOUNT} "{box.key}" T_SUCASNE T_NOVE {redirect}'
    result = subprocess.run(["bash", "-c", command], capture_output=True, text=True, timeout=60,
                            stdin=subprocess.DEVNULL,
                            env={"PATH": f"{box.bin}:/usr/bin:/bin", "HOME": str(box.tmp), "TMPDIR": str(box.tmp),
                                 "T_SUCASNE": CURRENT, "T_NOVE": NEW})
    assert box.call and result.returncode == 3 and "state UNKNOWN" in result.stderr


@pytest.mark.parametrize("tool", ["mktemp", "base64", "iconv"])
def test_a_local_failure_before_sending_says_that_nothing_was_sent(box, tool):
    box.tool(tool, "#!/bin/sh\nexit 1\n")
    result = box.mode("change", "T_SUCASNE", "T_NOVE")
    assert result.returncode == 2 and "nothing was sent" in result.stderr and box.call is None


def test_the_wrapper_is_executable():
    assert os.access(SCRIPT, os.X_OK)


def test_the_account_is_always_a_parameter_and_no_file_holds_an_address():
    source = (SKILL / "autologon.ps1").read_text(encoding="utf-8")
    calls = re.findall(r"(?:Get|Set)-LocalUser[^\n]*", re.sub(r"(?m)^\s*#.*$", "", source))
    assert calls and all(call.split()[1:3] == ["-Name", "$S.Account"] for call in calls), calls
    for path in SKILL.iterdir():
        text = path.read_text(encoding="utf-8")
        assert re.findall(r"\b\d{1,3}(?:\.\d{1,3}){3}\b", text) == [], path.name


SKILL_TEXT = (SKILL / "SKILL.md").read_text(encoding="utf-8")


@pytest.mark.parametrize(("mode", "current"), [(m, c[0]) for m, c, _, _ in MODES if m != "check"]
                         + [("rustdesk", "T_RUSTDESK")])
def test_the_skill_has_one_full_command_per_mode(mode, current):
    lines = [line for line in SKILL_TEXT.splitlines() if line.startswith("python3 ") and f'"$S" {mode} ' in line]
    assert len(lines) == 1, lines
    wrapped, call = lines[0].split(f'"$S" {mode} ', 1)
    names = [name for name in call.split()[3:] if name != "-"]
    assert call.startswith('<ip> <account> "$K" ')
    assert re.findall(r"secret exec (\S+) -- ", wrapped) == names
    assert (call.split()[3] == "-") == (current == "-")


def test_the_skill_pins_one_installer_hash_before_the_exe_runs():
    [digest] = set(re.findall(r"\b[0-9A-Fa-f]{64}\b", SKILL_TEXT))
    assert SKILL_TEXT.index("Get-FileHash") < SKILL_TEXT.index(digest) < SKILL_TEXT.index("'--silent-install'")


def test_the_skill_order_is_allow_after_accept_and_host_key_before_the_password():
    steps = SKILL_TEXT.split("## Steps", 1)[1]
    assert steps.index("enroll-accept <ref>") < steps.index("remoteos-gateway allow")
    assert steps.index("sign-in OK now") < steps.index("$S check") < steps.index("<SHOP>_SUCASNE")
