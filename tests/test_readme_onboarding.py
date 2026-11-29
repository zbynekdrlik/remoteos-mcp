"""The README offers one way to add a computer: the enroll line (#139, #141).

The plain installer does not register a box with dev1. While its one-liner stood first in the README,
the owner ran it on a new PC and waited half an hour for a registration that could not come.
"""

import re
from pathlib import Path

import pytest

README = (Path(__file__).resolve().parent.parent / "README.md").read_text(encoding="utf-8")
RAW = "https://raw.githubusercontent.com/zbynekdrlik/remoteos-mcp/main"
WINDOWS = f"irm {RAW}/enroll.ps1 | iex"
# The two commands that add no computer: the gateway's own venv on dev1, and the uninstaller
GATEWAY_VENV = "~/.local/share/remoteos-gateway/venv/bin/pip install "
UNINSTALL = f"irm {RAW}/uninstall.ps1 | iex"
CLOSED = re.compile(r"<details>.*?</details>", re.S)  # no "open" attribute: closed until somebody opens it
# A script of ours by any URL (raw, github.com/.../raw, a CDN, a short link's target), a fetch piped into a
# shell, or an install of the package itself
COMMAND = re.compile(
    r"https?://\S*?/(?:install|enroll)[\w-]*\.(?:ps1|sh)\b"
    r"|\b(?:irm|iwr|curl|wget|Invoke-RestMethod|Invoke-WebRequest)\b[^\n|]*\|\s*(?:sudo\s+)?(?:\S+=\S+\s+)*"
    r"(?:iex|bash|sh|zsh|Invoke-Expression)\b"
    r"|\b(?:pip3?|pipx|uv tool|uv pip) install\b[^\n]*(?:remoteos|git\+)",
    re.I,
)


def _commands(text: str) -> list[str]:
    """The lines (continuations joined) that install something of ours."""
    joined = re.sub(r"[\\`]\n\s*", " ", text)
    return [line.strip() for line in joined.splitlines() if COMMAND.search(line)]


def _section() -> str:
    return README.split("## One-command onboarding\n", 1)[1].split("\n## ", 1)[0]


@pytest.mark.parametrize("line", [
    f"irm {RAW}/install.ps1 | iex",
    "iwr https://github.com/zbynekdrlik/remoteos-mcp/raw/main/install.ps1 -OutFile i.ps1",
    "curl -fsSL \\\n  https://cdn.jsdelivr.net/gh/zbynekdrlik/remoteos-mcp@main/install.sh \\\n  | bash",
    "curl -fsSL https://short.example/x | sudo REMOTEOS_MCP_REF=main bash",
    "pip install git+https://github.com/zbynekdrlik/remoteos-mcp",
])
def test_any_form_of_an_install_command_is_recognised(line):
    assert len(_commands(line)) == 1


def test_the_only_install_command_outside_the_closed_block_is_the_windows_enroll_line():
    first, gateway, uninstall = _commands(CLOSED.sub("", README))
    assert first == WINDOWS
    assert gateway.startswith(GATEWAY_VENV) and "enroll" not in gateway and uninstall == UNINSTALL


def test_the_closed_block_holds_the_linux_and_the_macos_enroll_line():
    [block] = CLOSED.findall(README)
    assert block in _section()
    assert _commands(block) == [f"curl -fsSL {RAW}/enroll-linux.sh | sudo bash", f"curl -fsSL {RAW}/enroll.sh | bash"]


def test_the_visible_code_block_is_exactly_the_one_command():
    blocks = re.findall(r"```\w*\n(.*?)```", CLOSED.sub("", _section()), re.S)
    assert [block.strip() for block in blocks] == [WINDOWS]
    first = re.search(r"```\w*\n(.*?)```", README, re.S)
    assert first and first[1].strip() == WINDOWS


def _anchor(heading: str) -> str:
    """GitHub's anchor: lower case, only letters, digits, _ - and spaces, spaces as dashes."""
    return re.sub(r"[^\w\- ]", "", heading.lower()).replace(" ", "-")


def test_both_onboarding_links_lead_to_a_heading():
    body = re.sub(r"```.*?```", "", README, flags=re.S)
    anchors = [_anchor(heading) for heading in re.findall(r"^#{1,6} (.+?)\s*$", body, re.M)]
    for target in ("how-the-onboarding-works", "one-command-onboarding"):
        assert f"](#{target})" in body
        assert anchors.count(target) == 1
