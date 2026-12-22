"""Windows service and scheduled task management.

Every caller value goes into the PowerShell script as ``ps_literal(value)``, a single-quoted literal
that PowerShell never expands (#39): a name like ``$(Set-Content x pwned)`` is a name, never code.
"""

from __future__ import annotations

import os
import subprocess
import sys

from remoteos import run_jobs
from remoteos.platform.command import powershell_argv, run_command
from remoteos.platform.win.psquote import ps_literal


def _ps(command: str, timeout: int = 30, check: bool = False) -> str:
    """Run a PowerShell command, its output as exact UTF-8 (#48); ``check=True`` for one that changes state."""
    return run_command(powershell_argv(command), timeout, check=check, label="PowerShell")


# ---------------------------------------------------------------------------
# Services
# ---------------------------------------------------------------------------


def service_list(filter_str: str = "") -> str:
    """List Windows services."""
    cmd = "Get-Service"
    if filter_str:
        pattern = ps_literal(f"*{filter_str}*")
        cmd += f" | Where-Object {{ $_.DisplayName -like {pattern} -or $_.Name -like {pattern} }}"
    cmd += " | Format-Table Name, DisplayName, Status -AutoSize"
    return _ps(cmd)


def service_start(name: str) -> str:
    """Start a Windows service."""
    return _ps(f"Start-Service -Name {ps_literal(name)} -PassThru | Format-Table Name, Status -AutoSize", check=True)


def service_stop(name: str) -> str:
    """Stop a Windows service."""
    return _ps(
        f"Stop-Service -Name {ps_literal(name)} -Force -PassThru | Format-Table Name, Status -AutoSize", check=True
    )


# ---------------------------------------------------------------------------
# Scheduled Tasks
# ---------------------------------------------------------------------------


def task_list(filter_str: str = "") -> str:
    """List scheduled tasks."""
    cmd = "Get-ScheduledTask"
    if filter_str:
        cmd += f" | Where-Object {{ $_.TaskName -like {ps_literal(f'*{filter_str}*')} }}"
    cmd += " | Format-Table TaskName, State, TaskPath -AutoSize"
    return _ps(cmd)


def task_create(name: str, command: str, schedule: str) -> str:
    """Create a scheduled task using schtasks."""
    cmd = f"schtasks /Create /TN {ps_literal(name)} /TR {ps_literal(command)} /SC {ps_literal(schedule)} /F"
    return _ps(cmd, check=True)


# No trigger (schtasks /Run starts it), no time limit, and on battery too. Registered with the cmdlets, as
# install.ps1 does: schtasks /TR takes 261 characters, which the runner's paths alone can pass. The job gets
# the server's own user, rights and kind of session: in the desktop session (Interactive) unless the server
# itself runs in session 0, where an Interactive task would wait for somebody to log on.
_RUN_ONCE_SCRIPT = """$ErrorActionPreference = 'Stop'
$me = [Security.Principal.WindowsIdentity]::GetCurrent()
$admin = ([Security.Principal.WindowsPrincipal]$me).IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)
$level = if ($admin) {{ 'Highest' }} else {{ 'Limited' }}
$logon = if ($me.IsSystem) {{ 'ServiceAccount' }}
    elseif ((Get-Process -Id $PID).SessionId -eq 0) {{ 'S4U' }} else {{ 'Interactive' }}
$task = @{{
    TaskName = {task}
    Action = New-ScheduledTaskAction -Execute {python} -Argument {arguments}
    Principal = New-ScheduledTaskPrincipal -UserId $me.Name -LogonType $logon -RunLevel $level
    Settings = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries `
        -ExecutionTimeLimit ([TimeSpan]::Zero)
}}
Register-ScheduledTask @task | Out-Null
schtasks /Run /TN {task}
if ($LASTEXITCODE -ne 0) {{ throw "schtasks /Run failed (exit $LASTEXITCODE)" }}
"""


def run_once(name: str, command: str) -> str:
    """Run ``command`` once, now, in a scheduled task of its own, as Shell would run it (#127).

    The runner deletes the task as its last step. It runs under ``pythonw.exe``: a console program would
    open a window on the desktop, and closing that window would kill the job.
    """
    pythonw = os.path.join(os.path.dirname(sys.executable), "pythonw.exe")
    if not os.path.isfile(pythonw):
        raise RuntimeError(f"no pythonw.exe next to {sys.executable}: a run-once job needs it to run without a window")

    def launch(job_id: str, runner: list[str]) -> None:
        script = _RUN_ONCE_SCRIPT.format(
            task=ps_literal(f"RemoteOS-{job_id}"),
            python=ps_literal(runner[0]),
            arguments=ps_literal(subprocess.list2cmdline(runner[1:])),
        )
        _ps(script, timeout=60, check=True)

    return run_jobs.start(
        name,
        powershell_argv(command),
        launch,
        unregister=lambda job_id: ["schtasks", "/Delete", "/TN", f"RemoteOS-{job_id}", "/F"],
        python=pythonw,
    )


def task_delete(name: str) -> str:
    """Delete a scheduled task."""
    return _ps(f"schtasks /Delete /TN {ps_literal(name)} /F", check=True)


# ---------------------------------------------------------------------------
# Event Log
# ---------------------------------------------------------------------------


def event_log(log_name: str = "System", count: int = 20, level: str = "") -> str:
    """Read Windows Event Log entries."""
    count = int(count)  # a number in the script, never text (#39)
    log = ps_literal(log_name)
    cmd = f"Get-WinEvent -LogName {log} -MaxEvents {count}"
    if level:
        level_map = {
            "critical": 1,
            "error": 2,
            "warning": 3,
            "information": 4,
            "verbose": 5,
        }
        lvl_num = level_map.get(level.lower())
        if lvl_num:
            cmd = f"Get-WinEvent -FilterHashtable @{{LogName={log};Level={lvl_num}}} -MaxEvents {count}"
    cmd += " | Format-Table TimeCreated, Id, LevelDisplayName, Message -AutoSize -Wrap"
    return _ps(cmd, timeout=30)
