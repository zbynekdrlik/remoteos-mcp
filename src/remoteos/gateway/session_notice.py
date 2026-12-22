"""Reports of ``check`` to the live remoteos-mcp session (#189): a condition that needs work, but no
answer from the owner, so it does not belong in the footer U.

The tool is airuleset's ``peer_channel.py send`` (airuleset#1498), made for a program that reports to
the session of its own project. It lies next to ``airuleset.py``. The text goes on stdin; it exits 0
only when a live session took the text and says on stderr what happened. Anything else (no live
session, a timeout, no such tool) is not delivered: the caller keeps the report and retries it.
"""

from __future__ import annotations

import logging
import subprocess

from remoteos.gateway.owner_notice import Notifier
from remoteos.gateway.targets import last_line

logger = logging.getLogger("remoteos.gateway.session_notice")

PROJECT = "remoteos-mcp"
TOOL = "peer_channel.py"
SEND_TIMEOUT_S = 30  # the tool gives up by itself after 12 s (its SEND_BUDGET_S)


def send(notifier: Notifier, text: str) -> bool:
    """Give *text* to the live session of ``PROJECT``; whether one took it."""
    argv = [notifier.python, str(notifier.script.with_name(TOOL)), "send", "--project", PROJECT, "--to", PROJECT]
    try:
        proc = subprocess.run(
            argv, input=text.encode("utf-8"), capture_output=True, timeout=SEND_TIMEOUT_S, check=False
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        logger.error("report to the %s session NOT delivered (%s)", PROJECT, type(exc).__name__)
        return False
    said = last_line(proc.stderr)
    if proc.returncode != 0:
        logger.error("report to the %s session NOT delivered (%s)", PROJECT, said or f"exit {proc.returncode}")
        return False
    logger.info("report to the %s session: %s", PROJECT, said or "delivered")
    return True
