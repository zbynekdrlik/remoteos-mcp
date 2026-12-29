"""What both ends of the client link (#226) must agree on. Stdlib only: the agent and dev1 import it."""

from __future__ import annotations

import hashlib
import hmac

_LABEL = b"remoteos-client-link-v1"

CONTROL_PATH = "/client/control"
DATA_PATH = "/client/data"
PROOF_HEADER = "x-remoteos-proof"
OPEN_HEADER = "x-remoteos-open"

# Answers to a link attempt, as HTTP statuses of the refused WebSocket handshake.
REFUSED_UNKNOWN = 401  # no machine and no waiting registration has this key
REFUSED_NOT_NEEDED = 409  # a machine that dev1 reaches at an ordinary address


def client_proof(key: str) -> str:
    """Proves that the agent holds the machine key without sending it; useless as that key."""
    return hmac.new(key.encode(), _LABEL, hashlib.sha256).hexdigest()
