"""The task manager's own tools: CancelTask, GetTaskStatus, GetRunningTasks."""

from __future__ import annotations

from remoteos import run_jobs
from remoteos.app import ToolAnnotations, mcp
from remoteos.errors import failure, reports_errors
from remoteos.taskmanager import manager as task_manager


@mcp.tool(annotations=ToolAnnotations(readOnlyHint=True))
@reports_errors
def CancelTask(task_id: str) -> str:
    """Cancel a running or pending task by its task ID.

    Args:
        task_id: The task ID returned when the tool was invoked (e.g. from [task:abc123]).
    """
    result = task_manager.cancel_task(task_id)
    if "error" in result:
        raise failure(f"Cancel failed: {result['error']}")
    return f"Cancelled task {task_id} ({result['tool_name']})"


@mcp.tool(annotations=ToolAnnotations(readOnlyHint=True))
@reports_errors
def GetTaskStatus(task_id: str = "") -> str:
    """Get status of a specific task or list recent tasks.

    A run-once job (``run-…``, from TaskCreate with schedule="NOW") reports ``status`` (running,
    finished, or lost: its process is gone without an exit code), ``exit_code``, ``started_at`` and
    ``ended_at`` (UTC), and ``output``: the last 20,000 bytes of stdout and stderr together, also while
    it runs. ``output_truncated`` says there is more; ``output_file`` holds all of it.

    Args:
        task_id: If provided, get status of this task or run-once job. If empty, list recent tasks
            (not the run-once jobs).
    """
    import json

    if task_id:
        job = run_jobs.status(task_id)
        if job is not None:
            return json.dumps(job, indent=2, ensure_ascii=False)
        info = task_manager.get_task(task_id)
        if info is None:
            raise failure(f"Task {task_id} not found")
        return json.dumps(info, indent=2)
    tasks = task_manager.list_tasks()
    if not tasks:
        return "No tasks in history."
    lines = ["Recent tasks:"]
    for t in tasks[:20]:
        dur = f" ({t['duration']}s)" if t["duration"] is not None else ""
        err = f" — {t['error']}" if t.get("error") else ""
        lines.append(f"  [{t['task_id']}] {t['tool_name']} → {t['status']}{dur}{err}")
    return "\n".join(lines)


@mcp.tool(annotations=ToolAnnotations(readOnlyHint=True))
@reports_errors
def GetRunningTasks() -> str:
    """List all currently running and pending tasks."""

    running = task_manager.list_tasks("running")
    pending = task_manager.list_tasks("pending")
    all_active = running + pending
    if not all_active:
        return "No active tasks."
    lines = [f"Active tasks ({len(all_active)}):"]
    for t in all_active:
        dur = f" ({t['duration']}s)" if t["duration"] is not None else ""
        lines.append(f"  [{t['task_id']}] {t['tool_name']} [{t['category']}] {t['status']}{dur}")
    return "\n".join(lines)
