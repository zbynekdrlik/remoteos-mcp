"""A measurement registry (airuleset#1419) under ``tmp_path`` for the #151 tests, plus clocks to move.

The real one is ``/var/lib/airuleset/measure``. No test may read or write that one: ``conftest``
points ``REMOTEOS_GATEWAY_MEASURE_ROOT`` into tmp and ``hermetic_child_env`` does it for a real child.
Addresses are from the documentation range, and the names are made up.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path

DECISION = "secret-decision-text"  # must never reach a log line or the access log


class MeasureDir:
    """The registry's files as airuleset writes them."""

    def __init__(self, root: Path) -> None:
        self.root = root
        root.mkdir(parents=True, exist_ok=True)

    def account(self, account: str) -> Path:
        directory = self.root / account
        directory.mkdir(exist_ok=True)
        return directory

    def declare(self, account: str, boxes: dict[str, list[str]]) -> Path:
        path = self.account(account) / "boxes.json"
        spec = {name: {"addresses": addresses, "owner": "some-project"} for name, addresses in boxes.items()}
        path.write_text(json.dumps({"boxes": spec}), encoding="utf-8")
        return path

    def window(self, account: str, box: str, until: object, /, **fields: object) -> Path:
        directory = self.account(account) / "windows"
        directory.mkdir(exist_ok=True)
        path = directory / f"{box}.json"
        window = {"box": box, "account": account, "state": "open", "opened_at": 1, "until": until}
        path.write_text(json.dumps({**window, "decision": DECISION, "max_attempts": 2, **fields}), encoding="utf-8")
        return path


@dataclass
class Clock:
    """The wall clock and the monotonic clock, moved separately (a clock jump moves only one)."""

    wall: float = 1_800_000_000.0
    mono: float = 5_000.0

    def time(self) -> float:
        return self.wall

    def monotonic(self) -> float:
        return self.mono

    def pass_time(self, seconds: float) -> None:
        self.wall += seconds
        self.mono += seconds
