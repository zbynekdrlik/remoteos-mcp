"""The real macOS desktop, no fakes (#37): this directory runs only on macOS.

It is the macos-desktop CI job (`pytest tests_macos`). The Linux job never collects it (pytest's
`testpaths` is `tests`), so nothing is skipped anywhere. Started anywhere else it refuses to run.
"""

from __future__ import annotations

import sys

import pytest


def pytest_configure(config):
    if sys.platform != "darwin":
        raise pytest.UsageError("tests_macos drives a real macOS window: only on macOS (the macos-desktop CI job)")
