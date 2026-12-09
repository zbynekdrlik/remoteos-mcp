"""The Home Assistant app (#162): its config, its start script, and what the server refuses inside it.

The real image is built and run in ``tests_ha_app`` (its own CI job, it needs Docker).
"""

from __future__ import annotations

import logging
import os
import re
import socket
import subprocess
import sys
import textwrap
import tomllib
from pathlib import Path

import pytest
import yaml
from fastmcp.exceptions import ToolError
from tool_surface import server

from remoteos import ha_app, identity, selfupgrade, updater

ROOT = Path(__file__).resolve().parent.parent
APP = ROOT / "homeassistant" / "remoteos_mcp"
CONFIG = yaml.safe_load((APP / "config.yaml").read_text())


class TestConfig:
    def test_the_app_installs_the_release_it_is_part_of(self):
        """The pin: a version bump without the app's own line fails here."""
        project = tomllib.loads((ROOT / "pyproject.toml").read_text())["project"]
        assert CONFIG["version"] == project["version"]

    def test_the_dockerfile_takes_that_release_and_pins_its_base_image(self):
        text = (APP / "Dockerfile").read_text()
        source = "https://github.com/zbynekdrlik/remoteos-mcp/archive/refs/tags/v${BUILD_VERSION}.tar.gz"
        assert f"ARG REMOTEOS_SOURCE={source}\n" in text
        external = [image for image in re.findall(r"^FROM (\S+)", text, re.MULTILINE) if image != "base"]
        assert len(external) == 1 and re.search(r"@sha256:[0-9a-f]{64}$", external[0])

    def test_the_app_asks_for_exactly_these_rights(self):
        about = {"name", "version", "slug", "description", "url", "arch", "startup", "boot", "watchdog"}
        assert {key: value for key, value in CONFIG.items() if key not in about} == {
            "host_network": True,
            "host_uts": True,
            "docker_api": True,
            "hassio_api": True,
            "hassio_role": "manager",
        }

    def test_the_supervisor_starts_it_at_boot_and_watches_the_port_the_server_has(self):
        assert CONFIG["boot"] == "auto" and CONFIG["startup"] == "services"
        assert CONFIG["watchdog"] == "http://[HOST]:[PORT:8092]/health"
        assert "--host 0.0.0.0 --port 8092" in (APP / "run.sh").read_text()

    def test_the_names_in_the_docs_and_the_refusal_are_the_app_s(self):
        slug = f"local_{CONFIG['slug']}"
        assert APP.name == CONFIG["slug"]
        assert slug in ha_app.UPGRADE_REFUSAL and slug in (APP / "DOCS.md").read_text()
        assert str(APP.relative_to(ROOT)) in ha_app.UPGRADE_REFUSAL
        assert f"touch {ha_app.MARKER}" in (APP / "Dockerfile").read_text()


class App:
    """run.sh as committed, with its three paths moved into a temporary folder. The fake interpreter makes
    a real key and, as the server, records its command line and environment."""

    def __init__(self, tmp: Path):
        self.data, self.sock, self.record = tmp / "data", tmp / "docker.sock", tmp / "record"
        self.data.mkdir()
        self.listener = socket.socket(socket.AF_UNIX)
        self.listener.bind(str(self.sock))
        python = tmp / "python"
        python.write_text(
            textwrap.dedent(f"""\
            #!{sys.executable}
            import os, sys
            if sys.argv[1] == "-c":
                assert os.fstat(1).st_mode & 0o777 == 0o600, "the key file was open to others"
                exec(sys.argv[2])
            else:
                with open({str(self.record)!r}, "w") as f:
                    print(sys.argv[1:], os.environ.get("REMOTEOS_AUTH_KEY"), os.environ.get("key"),
                          oct(os.umask(0)), sep="\\n", file=f)
            """)
        )
        python.chmod(0o755)
        text = (APP / "run.sh").read_text()
        for line, path in {
            "DATA_DIR=/data ": self.data,
            "DOCKER_SOCKET=/run/docker.sock\n": self.sock,
            "PYTHON=/opt/remoteos-mcp-venv/bin/python\n": python,
        }.items():
            assert text.count(line) == 1
            text = text.replace(line, f"{line.split('=')[0]}={path}{line[-1]}")
        self.script = tmp / "run.sh"
        self.script.write_text(text)

    @property
    def key_file(self) -> Path:
        return self.data / "auth_key"

    def start(self, **env) -> subprocess.CompletedProcess:
        self.record.unlink(missing_ok=True)
        return subprocess.run(
            ["bash", str(self.script)],
            capture_output=True, text=True, timeout=30, env={**os.environ, **env}, umask=0o022,
        )  # fmt: skip


@pytest.fixture
def app(tmp_path):
    app = App(tmp_path)
    yield app
    app.listener.close()


class TestStart:
    def test_the_first_start_makes_a_private_key_and_hands_it_over_in_the_environment_only(self, app):
        done = app.start(key="exported-by-the-caller")
        assert done.returncode == 0, done.stderr
        key = app.key_file.read_text().strip()
        assert re.fullmatch(r"[0-9a-f]{64}", key)
        assert app.key_file.stat().st_mode & 0o777 == 0o600
        assert [p.name for p in app.data.iterdir()] == ["auth_key"]
        argv, handed_over, exported, umask = app.record.read_text().splitlines()
        assert handed_over == key and exported == "None" and umask == "0o22"
        assert key not in argv + done.stdout + done.stderr
        assert "--enable-all" in argv

    def test_the_next_start_keeps_the_key_and_closes_an_open_file(self, app):
        app.key_file.write_text("abc123\n")
        app.key_file.chmod(0o644)
        done = app.start()
        assert done.returncode == 0, done.stderr
        assert app.record.read_text().splitlines()[1] == "abc123"
        assert app.key_file.read_text() == "abc123\n" and app.key_file.stat().st_mode & 0o777 == 0o600

    @pytest.mark.parametrize("content", ["", "\n", "two words", "a\nb", "a-b", "é", "a" * 129])
    def test_a_bad_key_stops_the_start_and_is_neither_replaced_nor_printed(self, app, content):
        app.key_file.write_text(content)
        done = app.start()
        assert done.returncode == 1 and "must hold 1-128 letters and digits" in done.stderr
        assert app.key_file.read_text() == content and not app.record.exists()
        assert not content.strip() or content not in done.stdout + done.stderr.replace(str(app.key_file), "")

    def test_a_key_that_is_a_dead_link_or_a_folder_stops_the_start(self, app):
        app.key_file.symlink_to(app.data / "gone")
        assert app.start().returncode == 1
        app.key_file.unlink()
        app.key_file.mkdir()
        assert app.start().returncode == 1
        assert not app.record.exists()

    def test_protection_mode_stops_the_start_and_is_named(self, app):
        app.sock.unlink()
        done = app.start()
        assert done.returncode == 1 and "turn Protection mode OFF" in done.stderr
        assert not app.key_file.exists() and not app.record.exists()

    def test_without_the_supervisor_s_data_folder_nothing_starts(self, app):
        app.data.rmdir()
        done = app.start()
        assert done.returncode == 1 and "Supervisor" in done.stderr
        assert not app.record.exists()


class TestInsideTheApp:
    @pytest.fixture(autouse=True)
    def marker(self, tmp_path, monkeypatch):
        marker = tmp_path / "home-assistant-app"
        marker.touch()
        monkeypatch.setattr(ha_app, "MARKER", marker)

    def test_self_upgrade_refuses_names_the_right_way_and_starts_nothing(self, monkeypatch):
        monkeypatch.setattr(selfupgrade, "run_child", lambda *a, **k: pytest.fail("a command was started"))
        with pytest.raises(ToolError) as refusal:
            server.SelfUpgrade(ref="main")
        for part in ("Nothing was changed", "/addons", "ha store reload", "ha apps update local_remoteos_mcp"):
            assert part in str(refusal.value)

    def test_the_updater_refuses_before_it_asks_github_and_counts_no_try(self, tmp_path, caplog):
        folder = tmp_path / "config"
        folder.mkdir()

        def never(*_):
            pytest.fail("the updater went on")

        with caplog.at_level(logging.ERROR, logger="remoteos.updater"):
            assert updater.run(folder / "updater.json", fetch=never, start=never) == 1
        assert "ha apps update local_remoteos_mcp" in caplog.text
        assert list(folder.iterdir()) == []

    def test_the_os_says_that_shell_is_in_a_container_on_a_home_assistant_device(self, monkeypatch):
        monkeypatch.setattr(identity.platform, "freedesktop_os_release", lambda: {"PRETTY_NAME": "Alpine Linux v3.25"})
        os_name = identity.machine_identity()["os_name"]
        assert os_name == "Alpine Linux v3.25 (app container on a Home Assistant device)"


def test_any_other_box_is_not_the_app():
    assert not ha_app.is_home_assistant_app()
