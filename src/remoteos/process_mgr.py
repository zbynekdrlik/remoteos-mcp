"""Process management utilities."""

from __future__ import annotations

import logging

import psutil
from tabulate import tabulate
from thefuzz import fuzz

log = logging.getLogger("remoteos.process_mgr")


# The last list's processes by PID, each with its start time: a CPU figure needs two readings of one object.
# Not psutil.process_iter(): its kept object of a reused PID says the old program's name on Windows, and the
# next call after it noticed the reuse leaves that PID out (#222).
_last: dict[int, tuple[float, psutil.Process]] = {}


def list_processes(
    filter_name: str = "",
    sort_by: str = "memory",
    limit: int = 30,
) -> str:
    """List running processes with CPU/memory usage.

    Args:
        filter_name: Fuzzy filter by process name.
        sort_by: Sort key — 'cpu', 'memory', or 'name'.
        limit: Max rows to return.
    """
    global _last
    procs = []
    seen: dict[int, tuple[float, psutil.Process]] = {}
    for pid in psutil.pids():
        try:
            process = psutil.Process(pid)
            info = process.as_dict(["pid", "name", "memory_info", "status", "create_time"])
            started = info["create_time"]
            if started is not None:  # refused by Windows: nothing proves that it is still the same program
                last_started, kept = _last.get(pid, (None, process))
                process = kept if last_started == started else process
                seen[pid] = (started, process)
            cpu = process.as_dict(["cpu_percent"])["cpu_percent"]
            name = info["name"] or ""
            if filter_name:
                if fuzz.partial_ratio(filter_name.lower(), name.lower()) < 60:
                    continue
            mem_mb = (info["memory_info"].rss / 1048576) if info["memory_info"] else 0
            procs.append(
                {
                    "PID": info["pid"],
                    "Name": name,
                    "CPU%": cpu or 0,
                    "Mem(MB)": round(mem_mb, 1),
                    "Status": info["status"],
                }
            )
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            continue

    _last = seen

    key_map = {"cpu": "CPU%", "memory": "Mem(MB)", "name": "Name"}
    sort_key = key_map.get(sort_by, "Mem(MB)")
    reverse = sort_key != "Name"
    procs.sort(key=lambda x: x[sort_key], reverse=reverse)
    procs = procs[:limit]

    if not procs:
        return "No processes found."
    return tabulate(procs, headers="keys", tablefmt="simple")


def kill_process(pid: int = 0, name: str = "") -> str:
    """Kill a process by PID or name; raises when nothing was killed (#32)."""
    if pid:
        try:
            p = psutil.Process(pid)
            proc_name = p.name()
            p.kill()
        except psutil.NoSuchProcess:
            raise RuntimeError(f"PID {pid} not found") from None
        except psutil.AccessDenied:
            raise PermissionError(f"Access denied for PID {pid}") from None
        log.info("killed PID %s", pid)  # never the process name: logs carry no tool replies (#31)
        return f"Killed PID {pid} ({proc_name})"

    if name:
        killed = []
        for found_pid in psutil.pids():
            try:
                p = psutil.Process(found_pid)  # fresh, never process_iter()'s kept one (#222)
                found = p.name()
                if found and fuzz.ratio(name.lower(), found.lower()) > 80:
                    p.kill()
                    killed.append(f"{found} (PID {found_pid})")
            except (psutil.NoSuchProcess, psutil.AccessDenied):
                continue
        if killed:
            log.info("killed %d process(es) by name", len(killed))  # never the name or the matches (#31)
            return f"Killed: {', '.join(killed)}"
        raise RuntimeError(f"No process matching '{name}'")

    raise ValueError("Provide pid or name.")


def get_system_info() -> str:
    """Return system info: CPU, memory, disk, network, uptime."""
    import datetime
    import platform

    cpu_pct = psutil.cpu_percent(interval=0.5)
    cpu_count = psutil.cpu_count()
    mem = psutil.virtual_memory()
    disk = psutil.disk_usage("C:\\") if platform.system() == "Windows" else psutil.disk_usage("/")
    boot = datetime.datetime.fromtimestamp(psutil.boot_time())
    uptime = datetime.datetime.now() - boot

    net = psutil.net_io_counters()
    disk_label = "C:" if platform.system() == "Windows" else "/"

    lines = [
        f"**System:** {platform.system()} {platform.release()} ({platform.machine()})",
        f"**CPU:** {cpu_pct}% ({cpu_count} cores)",
        f"**Memory:** {mem.percent}% — {mem.used // 1048576}MB / {mem.total // 1048576}MB",
        f"**Disk ({disk_label}):** {disk.percent}% — {disk.used // (1024**3)}GB / {disk.total // (1024**3)}GB",
        f"**Network:** Sent {net.bytes_sent // 1048576}MB / Recv {net.bytes_recv // 1048576}MB",
        f"**Uptime:** {str(uptime).split('.')[0]} (boot: {boot.strftime('%Y-%m-%d %H:%M')})",
    ]
    return "\n".join(lines)
