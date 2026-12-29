"""What both ends of the client link (#226) must agree on. Stdlib only: the agent and dev1 import it."""

from __future__ import annotations

import hashlib
import hmac

_LABEL = b"remoteos-client-link-v1"

CONTROL_PATH = "/client/control"
DATA_PATH = "/client/data"
PROOF_HEADER = "x-remoteos-proof"
OPEN_HEADER = "x-remoteos-open"

# The agent says it is there this often, on the control link and on every data connection; dev1 ends one
# that is silent for longer (a notebook that changed its network leaves connections that never close).
# On our own messages and not on WebSocket pings: uvicorn has one ping setting for both routes, and on a
# data connection a missing pong is no proof (it waits behind the data on a slow network).
ALIVE_S = 20.0
SILENT_S = 70.0

# Answers to a link attempt, as HTTP statuses of the refused WebSocket handshake.
REFUSED_UNKNOWN = 401  # no machine and no waiting registration has this key
REFUSED_NOT_NEEDED = 409  # a machine that dev1 reaches at an ordinary address


def client_proof(key: str) -> str:
    """Proves that the agent holds the machine key. It opens no tool by itself, but it is a SECRET like
    the key: it never changes, and whoever links with it is handed the next call, the key included."""
    return hmac.new(key.encode(), _LABEL, hashlib.sha256).hexdigest()
