"""The README offers one way to add a computer: the enroll line (#139).

The plain installer does not register a box with dev1. While its one-liner stood first in the README,
the owner ran it on a new PC and waited half an hour for a registration that could not come.
"""

import re
from pathlib import Path

README = (Path(__file__).resolve().parent.parent / "README.md").read_text(encoding="utf-8")
RAW = "https://raw.githubusercontent.com/zbynekdrlik/remoteos-mcp/main"


def test_the_first_code_block_is_the_windows_enroll_line():
    first = re.search(r"```\w*\n(.*?)```", README, re.S)
    assert first.group(1).strip() == f"irm {RAW}/enroll.ps1 | iex"


def test_no_plain_install_one_liner():
    assert re.findall(rf"{re.escape(RAW)}/install[\w-]*\.(?:ps1|sh)", README) == []


def test_each_enroll_line_is_there_once_under_the_linked_heading():
    section = README.split("## One-command onboarding\n", 1)[1].split("\n## ", 1)[0]
    for script in ("enroll.ps1", "enroll-linux.sh", "enroll.sh"):
        assert README.count(f"{RAW}/{script}") == 1
        assert f"{RAW}/{script}" in section


def test_only_the_windows_command_is_visible_without_opening_a_block():
    section = README.split("## One-command onboarding\n", 1)[1].split("\n## ", 1)[0]
    visible = re.sub(r"<details>.*?</details>", "", section, flags=re.S)
    assert visible.count("```") == 2
    assert f"{RAW}/enroll.ps1" in visible
