"""Is this server the Home Assistant app (#162), and what does that change?

The app (``homeassistant/remoteos_mcp``) is a container the Home Assistant Supervisor builds and runs.
Its image holds ``MARKER``. There is no systemd and no installer in it, and whatever is installed into a
running container is gone at its next start: only a new image changes the version.

Standard library only: the updater must be able to log on a box whose packages are broken.
"""

from __future__ import annotations

from pathlib import Path

# A file in the image, not an environment variable: it also holds for a child with a cleaned environment.
MARKER = Path("/etc/remoteos-mcp/home-assistant-app")

UPGRADE_REFUSAL = (
    "This server is a Home Assistant app: its version is part of the app's image, so it cannot upgrade "
    "itself. Nothing was changed. To upgrade, replace the app's folder in the device's /addons with "
    "homeassistant/remoteos_mcp of the new release, then run `ha store reload` and "
    "`ha apps update local_remoteos_mcp` (homeassistant/remoteos_mcp/DOCS.md)."
)


def is_home_assistant_app() -> bool:
    return MARKER.exists()
