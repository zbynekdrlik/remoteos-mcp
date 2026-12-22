"""Status reports of ``check`` go to the remoteos-mcp session, not into the owner's footer U (#189).

Owner, 22.12.2026: U is for what the owner must answer. Boxes that are down, without admin rights or
kept from a check are told to the live project session through airuleset's ``peer_channel.py send``;
boxes behind stable are only logged. The fake ``peer_channel.py`` (``fleet_harness``) is a real script
run as a real subprocess, next to the fake ``airuleset.py`` like in the real checkout.
"""

from __future__ import annotations

import logging
import time

import pytest
from fleet_harness import install_fake_airuleset, peer_calls

from remoteos.gateway import session_notice
from remoteos.gateway.owner_notice import airuleset_notifier

# -- the send itself -----------------------------------------------------------------------------


@pytest.fixture
def notifier(tmp_path, monkeypatch, caplog):
    caplog.set_level(logging.INFO, logger="remoteos.gateway.session_notice")
    script, _ = install_fake_airuleset(tmp_path / "airuleset", monkeypatch)
    return airuleset_notifier(script, "zbynek")


def test_a_report_goes_to_the_projects_own_session_with_the_text_on_stdin(notifier):
    text = "MCP brána (dev1): nefunkčné stroje (1)\n• linux-a: nedostupný"
    assert session_notice.send(notifier, text) is True
    [call] = peer_calls(notifier.script.parent)
    assert call["argv"] == ["send", "--project", "remoteos-mcp", "--to", "remoteos-mcp"]
    assert call["text"] == text


def test_a_report_no_live_session_took_is_not_delivered_and_the_reason_is_logged(notifier, monkeypatch, caplog):
    monkeypatch.setenv("FAKE_PEER_EXIT", "1")
    assert session_notice.send(notifier, "text") is False
    assert "has no live session" in caplog.text


def test_a_missing_tool_is_not_delivered(notifier, caplog):
    notifier.script.with_name("peer_channel.py").unlink()
    assert session_notice.send(notifier, "text") is False
    assert "NOT delivered" in caplog.text


def test_a_tool_that_hangs_is_not_delivered_and_does_not_hold_the_run(notifier, monkeypatch, caplog):
    monkeypatch.setenv("FAKE_PEER_SLEEP", "30")
    monkeypatch.setattr(session_notice, "SEND_TIMEOUT_S", 0.5)
    started = time.monotonic()
    assert session_notice.send(notifier, "text") is False
    assert time.monotonic() - started < 15
    assert "TimeoutExpired" in caplog.text
