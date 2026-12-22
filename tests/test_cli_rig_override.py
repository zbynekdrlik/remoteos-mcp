"""``remoteos-call --override-rig-lease`` (#165) through a real gateway, on a box another project holds."""

from __future__ import annotations

import json
import logging

import pytest
from click.testing import CliRunner
from fleet_harness import LoopbackServer
from gateway_harness import FakeMachine
from rig_lease_harness import answer, held, holder
from test_cli_call import _restore_process_wide_cli_settings  # noqa: F401 (an autouse fixture)
from test_gateway_rig_lease import (  # noqa: F401 (fixtures)
    OVERRIDDEN,
    REASON,
    RESTREAMER,
    STRIH,
    logged,
    rig,
    shown,
    stack,
)

from remoteos.cli_call import main
from remoteos.gateway.rig_override import OVERRIDE_HEADER

ECHO = ["Echo", "--json", '{"text": "ahoj"}']


@pytest.fixture(params=["machine entry", "fleet entry"])
def call(request, stack, tmp_path):  # noqa: F811
    """The CLI with the project's config, on each of the two paths; strih-snv is held by camera-box."""
    name = STRIH if request.param == "machine entry" else "fleet"
    headers = {"Authorization": f"Bearer {stack.tokens[RESTREAMER]}"}
    entry = {"type": "http", "url": f"{stack.gateway.base_url}/{name}/mcp", "headers": headers}
    config = tmp_path / "project.mcp.json"
    config.write_text(json.dumps({"mcpServers": {name: entry}}), encoding="utf-8")
    shown(stack, answer(strih_snv=held(holder())))
    return lambda *args: CliRunner().invoke(main, ["--config", str(config), *args])


def test_a_held_box_is_a_tool_error_that_names_the_holder(call, stack):  # noqa: F811
    result = call(STRIH, *ECHO)
    assert result.exit_code == 125 and result.stdout == ""
    assert "zbynekdrlik/camera-box" in result.stderr and "--override-rig-lease" in result.stderr
    assert stack.machine.received == []


def test_a_reason_runs_the_call(call, stack, caplog):  # noqa: F811
    caplog.set_level(logging.INFO)
    result = call("--override-rig-lease", REASON, STRIH, *ECHO)
    assert (result.exit_code, result.stdout) == (0, "echo: ahoj\n"), result.stderr
    assert "was not sent" not in result.stderr
    record = logged(stack, "Echo")
    assert record["rig_lease"] == OVERRIDDEN
    assert REASON in caplog.text


@pytest.mark.parametrize("args", [["--override-rig-lease", " ", STRIH, *ECHO], ["--override-rig-lease", "x", "--list"]])
def test_an_empty_reason_and_one_for_a_list_are_usage_errors(args):
    result = CliRunner().invoke(main, args)
    assert result.exit_code == 2 and "--override-rig-lease" in result.output


def test_the_reason_is_not_sent_to_a_direct_entry(tmp_path):
    """No gateway is in between to take it out, and nothing checks a lease there."""
    box = FakeMachine()
    with LoopbackServer(box.app()) as server:
        config = tmp_path / "direct.mcp.json"
        entry = {"type": "http", "url": f"{server.base_url}/mcp"}
        config.write_text(json.dumps({"mcpServers": {STRIH: entry}}), encoding="utf-8")
        result = CliRunner().invoke(main, ["--config", str(config), "--override-rig-lease", "x", STRIH, *ECHO])
    assert box.received
    assert f"--override-rig-lease was not sent: the url of {STRIH} does not end in /{STRIH}/mcp" in result.stderr
    assert all(OVERRIDE_HEADER not in {name.lower() for name, _ in sent["headers"]} for sent in box.received)
