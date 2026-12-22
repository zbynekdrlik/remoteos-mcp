"""Linux service and scheduled task management via systemctl/systemd."""

from __future__ import annotations

import os
import shutil

from remoteos import run_jobs
from remoteos.identity import LINUX_SHELL
from remoteos.platform.command import run_command as _run
from remoteos.platform.linux.shell_env import shell_env


def _shell_quote(s: str) -> str:
    """Return a shell-safe single-quoted string."""
    return "'" + s.replace("'", "'\\''") + "'"


# ---------------------------------------------------------------------------
# Services (systemctl)
# ---------------------------------------------------------------------------


def service_list(filter_str: str = "") -> str:
    """List systemd services via systemctl."""
    raw = _run(["systemctl", "list-units", "--type=service", "--no-pager", "--no-legend"])
    if filter_str:
        lines = raw.splitlines()
        filtered = [line for line in lines if filter_str.lower() in line.lower()]
        return "\n".join(filtered) if filtered else f"No services matching '{filter_str}'"
    return raw


def service_start(name: str) -> str:
    """Start a systemd service."""
    return _run(["systemctl", "start", name], check=True)


def service_stop(name: str) -> str:
    """Stop a systemd service."""
    return _run(["systemctl", "stop", name], check=True)


# ---------------------------------------------------------------------------
# Scheduled Tasks (systemd timers)
# ---------------------------------------------------------------------------

_SYSTEMD_DIR = "/etc/systemd/system"


def task_list(filter_str: str = "") -> str:
    """List systemd timers via systemctl."""
    raw = _run(["systemctl", "list-timers", "--all", "--no-pager", "--no-legend"])
    if filter_str:
        lines = raw.splitlines()
        filtered = [line for line in lines if filter_str.lower() in line.lower()]
        return "\n".join(filtered) if filtered else f"No timers matching '{filter_str}'"
    return raw


def task_create(name: str, command: str, schedule: str) -> str:
    """Create a systemd service + timer pair and enable it."""
    service_name = f"remoteos-{name}.service"
    timer_name = f"remoteos-{name}.timer"
    service_path = os.path.join(_SYSTEMD_DIR, service_name)
    timer_path = os.path.join(_SYSTEMD_DIR, timer_name)

    # Build the OnCalendar / OnActiveSec / OnBootSec expression
    schedule_upper = schedule.upper()
    if schedule_upper in ("ONSTART", "ONBOOT"):
        timer_section = "OnBootSec=0"
    elif schedule_upper == "DAILY":
        timer_section = "OnCalendar=daily"
    else:
        # Numeric seconds → OnActiveSec; otherwise treat as calendar expression
        try:
            secs = int(schedule)
            timer_section = f"OnActiveSec={secs}s\nOnBootSec=0"
        except ValueError:
            timer_section = f"OnCalendar={schedule}"

    service_content = f"""[Unit]
Description=RemoteOS task: {name}

[Service]
Type=oneshot
ExecStart=/bin/sh -c {_shell_quote(command)}
"""

    timer_content = f"""[Unit]
Description=RemoteOS timer: {name}

[Timer]
{timer_section}
Persistent=true

[Install]
WantedBy=timers.target
"""

    with open(service_path, "w") as f:
        f.write(service_content)

    with open(timer_path, "w") as f:
        f.write(timer_content)

    reload_out = _run(["systemctl", "daemon-reload"], check=True)
    enable_out = _run(["systemctl", "enable", "--now", timer_name], check=True)
    return f"Created {service_path} and {timer_path}\n{reload_out}\n{enable_out}"


def run_once(name: str, command: str) -> str:
    """Run ``command`` once, now, in a transient systemd unit of its own, as Shell would run it (#127).

    The unit belongs to the system manager, which needs root (the sudoers drop-in) and drops to the
    server's own user. ``KillMode=process``: what the command left running on purpose (``setsid -f``)
    outlives the job, as it outlives a Shell call.
    """
    if shutil.which("systemd-run") is None:
        raise RuntimeError(
            "schedule NOW needs systemd, which this machine does not have (e.g. the Home Assistant app). "
            "Start the command detached from Shell instead: setsid -f <command> >/path/to/log 2>&1"
        )
    euid = os.geteuid()

    def launch(job_id: str, runner: list[str]) -> None:
        unit = ["systemd-run", "--quiet", "--collect", f"--unit=remoteos-{job_id}", "--property=KillMode=process"]
        if euid != 0:
            unit = ["sudo", "-n", *unit, f"--uid={euid}"]
        _run([*unit, "--", *runner], check=True)

    return run_jobs.start(name, [LINUX_SHELL, "-c", command], launch, env=shell_env())


def task_delete(name: str) -> str:
    """Disable and remove a remoteos systemd timer and its service."""
    timer_name = f"remoteos-{name}.timer"
    service_name = f"remoteos-{name}.service"
    service_path = os.path.join(_SYSTEMD_DIR, service_name)
    timer_path = os.path.join(_SYSTEMD_DIR, timer_name)
    if not (os.path.exists(timer_path) or os.path.exists(service_path)):
        raise FileNotFoundError(f"No remoteos task '{name}' ({timer_path} not found)")

    # the unit files are removed even when systemd no longer knows the timer, so this one stays an answer
    disable_out = _run(["systemctl", "disable", "--now", timer_name])
    results = [disable_out]

    for path in (timer_path, service_path):
        if os.path.exists(path):
            os.remove(path)
            results.append(f"Deleted {path}")
        else:
            results.append(f"Not found: {path}")

    results.append(_run(["systemctl", "daemon-reload"], check=True))
    return "\n".join(results)


# ---------------------------------------------------------------------------
# Event Log (journalctl)
# ---------------------------------------------------------------------------

_LEVEL_MAP = {
    "critical": "crit",
    "error": "err",
    "warning": "warning",
    "warn": "warning",
    "info": "info",
    "debug": "debug",
}


def event_log(log_name: str = "system", count: int = 20, level: str = "") -> str:
    """Read systemd journal entries via journalctl."""
    cmd = ["journalctl", "--no-pager", "-n", str(count), "-o", "short-iso"]
    if log_name and log_name.lower() != "system":
        cmd += ["-u", log_name]
    if level:
        priority = _LEVEL_MAP.get(level.lower(), level)
        cmd += ["-p", priority]
    return _run(cmd, timeout=30)
