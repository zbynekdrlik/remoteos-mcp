"""A lease server on loopback for the #165 tests, answering in dcontroller's own shape.

The shapes are ``rig/lease/rig_lease_state.py``'s (dcontroller, read 22.12.2026): ``_free_entry`` /
``_entry`` per resource, the v1 keys of the TOP holder first, ``degraded_view`` without ``resources``.
No test talks to the real one.
"""

from __future__ import annotations

import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

ATOMS = ("snv-cams", "strih-snv", "stream-snv", "imag", "resolume-snv", "strih-pp", "stream-pp")
UNTIL = "2026-12-22T15:30:00Z"
FREE = dict.fromkeys(("via", "holder", "declared", "heartbeat_age_s", "stale", "expected_release_at", "ttl_s"))


def holder(repo: object = "zbynekdrlik/camera-box", job: object = "full-path-e2e", until: object = UNTIL) -> dict:
    return {
        "repo": repo,
        "run_id": "48452174169",
        "run_url": "https://github.com/x/y/actions/runs/48452174169",
        "job": job,
        "acquired_at": "2026-12-22T13:00:00Z",
        "expected_release_at": until,
    }


def held(who: dict | None, *, stale: object = False) -> dict:
    """One held resource. ``who`` None = an acquire in progress, or a holder file nobody can parse."""
    return {
        "held": True,
        "via": "scoped" if who else "legacy",
        "holder": who,
        "declared": ["strih-snv"] if who else None,
        "heartbeat_age_s": 9000 if stale else 12,
        "stale": stale,
        "expected_release_at": who["expected_release_at"] if who else None,
        "ttl_s": 1800 if who else None,
    }


def answer(**resources: dict) -> dict:
    """``/rig-lease.json`` with *resources* (``strih_snv=held(...)``) held and every other one free."""
    entries = {atom: {"held": False, **FREE} for atom in ATOMS}
    entries.update({name.replace("_", "-"): entry for name, entry in resources.items()})
    top = next((entry for entry in entries.values() if entry["held"]), None)
    return {
        "schema": 1,
        "now": "2026-12-22T14:00:00Z",
        "held": top is not None,
        "holder": top["holder"] if top else None,
        "heartbeat_age_s": top["heartbeat_age_s"] if top else None,
        "stale": top["stale"] if top else None,
        "expected_release_at": top["expected_release_at"] if top else None,
        "ttl_s": top["ttl_s"] if top else None,
        "lease_model": 2,
        "reason": None,
        "declared_hold_s": None,
        "overdue": None,
        "resources": entries,
        "groups": {"all": list(ATOMS)},
        "holders": [],
        "queue": [],
        "bookings": [],
        "asks": [],
    }


class LeaseServer:
    """What it answers is changed between two reads: ``body`` (bytes), ``status``, ``delay_s``."""

    def __init__(self) -> None:
        self.status = 200
        self.delay_s = 0.0
        self.drip_s = 0.0  # one byte at a time: every single read is quick, the whole is not
        self.body = b""
        self.reads = 0
        self.show(answer())
        server = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, format, *args):  # noqa: A002 - stdlib signature
                return

            def do_GET(self):  # noqa: N802 - stdlib naming
                server.reads += 1
                time.sleep(server.delay_s)
                try:
                    self.send_response(server.status)
                    self.send_header("content-type", "application/json")
                    self.send_header("content-length", str(len(server.body)))
                    self.end_headers()
                    if not server.drip_s:
                        self.wfile.write(server.body)
                        return
                    for i in range(len(server.body)):
                        self.wfile.write(server.body[i : i + 1])
                        self.wfile.flush()
                        time.sleep(server.drip_s)
                except (BrokenPipeError, ConnectionResetError):
                    return  # the reader gave up: that is what the slow tests want

        self._server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self._server.daemon_threads = True
        self.url = f"http://127.0.0.1:{self._server.server_address[1]}/rig-lease.json"
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)
        self._thread.start()

    def show(self, document: object) -> None:
        self.body = json.dumps(document).encode()

    def stop(self) -> None:
        self._server.shutdown()
        self._server.server_close()
        self._thread.join(timeout=10)
