"""The gateway ASGI app — per-consumer auth in front of a transparent streaming proxy.

Routes:

- ``GET /healthz`` — unauthenticated, ``{"status": "ok", "version": ...}`` only.
- ``GET|POST|DELETE /{machine}/mcp`` — the MCP streamable-HTTP endpoint of *machine*.
- ``/fleet/mcp`` — the fleet server (``fleet.py``): every machine this token may use, through the
  same token, allow-list and kill switch. ``fleet`` is a reserved machine name.

Decision order for ``/{machine}/mcp`` (the design's numbered order, plus two guards):

0. *machine* is not a syntactically valid name (``[A-Za-z0-9][A-Za-z0-9._-]*``) → **404**,
   before auth — a pure function of the URL, so it leaks nothing, and the raw value never
   reaches a log line
1. bearer token missing, or its sha256 matches no registered consumer → **401**
2. consumer known, *machine* not in its allow-list                    → **403**
3. machine allowed but not exposed (the ``unexpose`` kill switch)      → **404**
4. request body over ``MAX_BODY_BYTES``                                → **413**
5. otherwise proxy: the consumer's ``Authorization`` is REPLACED by the machine key from the
   key store (#51) and the upstream response (JSON or ``text/event-stream``) is streamed
   back byte-for-byte with its headers (``Mcp-Session-Id`` included).

Upstream unreachable (connect error / timeout / any transport error before headers) → **503**
with a JSON-RPC ``-32000`` error naming the machine, so an MCP client stays connected. The one
exception is a pooled keep-alive connection the machine closed as the request arrived: that
request is sent once more on a fresh connection first (``Gateway._send_upstream``).

Measurement windows (#151, ``measure.py``) change nothing above: a request that is sent on to a box
another account holds is only FLAGGED, in the access log and the service log, and counted.

The rig lease (#165, ``rig_lease.py``) does refuse: right before step 5, a ``tools/call`` to a broadcast
box that ANOTHER project holds is answered with a tool error naming the holder (HTTP 200, so the agent
reads it), and nothing is sent to the box. Every other request passes, and so does a small ranged read of a
file copy, which waits for its turn (#212, ``Gateway._copy_turn``). An override header with a reason
(``rig_override.py``) lets that one call through; the header itself never goes to a machine.
"""

from __future__ import annotations

import asyncio
import datetime as _dt
import functools
import json
import logging
import signal
import time
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager, nullcontext
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import httpx2
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse, Response, StreamingResponse
from starlette.routing import Route
from starlette.types import Receive, Scope, Send

from remoteos import __version__
from remoteos.gateway.accesslog import AccessLog
from remoteos.gateway.client_transport import client_mounts
from remoteos.gateway.fleet import FLEET_MCP_PATH, FleetEndpoint
from remoteos.gateway.measure import Measurement
from remoteos.gateway.registry import LiveConfig, Registry, is_valid_machine_name
from remoteos.gateway.rig_lease import RigLease, copy_size
from remoteos.gateway.rig_override import OVERRIDE_HEADER, decode_reason
from remoteos.gateway.unreachable import cause_of, describe

logger = logging.getLogger("remoteos.gateway")

# connect/pool: a machine that is down must fail fast into the 503 path.
# read: between bytes, and a running tool sends none. 3700 s = a Shell call of one hour (the longest
#   run a script is meant to ask for), its 60 s client margin (taskmanager.declared_runtime) and
#   40 s more (#67). It is a stated bound on a real operation, and a hung machine still cannot
#   hold a connection forever.
UPSTREAM_TIMEOUT = httpx2.Timeout(connect=10.0, read=3700.0, write=60.0, pool=10.0)
# Only a POST can be a tool call. Anything else (the idle GET stream) keeps the old bound, so a box
# that vanished holds a slot of the fleet's shared pool for 10 minutes, not an hour.
UPSTREAM_IDLE_TIMEOUT = httpx2.Timeout(connect=10.0, read=600.0, write=60.0, pool=10.0)

# keepalive_expiry: well under the machines' uvicorn timeout_keep_alive (5 s, its default). With
# the httpx2 default of 5 s too, a connection idle for just under 5 s was reused at the very
# moment the machine closed it, and the request died unanswered (#25 reopened). The two pool caps
# are httpx2's defaults, spelled out because a bare Limits() would make them unlimited.
UPSTREAM_LIMITS = httpx2.Limits(max_connections=100, max_keepalive_connections=20, keepalive_expiry=2.0)

# The ONE retry goes through a second client that keeps no idle connection, so it always dials a
# fresh one. Through the main pool it could be handed the NEXT stale connection to the same
# machine: a machine that restarts kills every pooled connection to it at once.
UPSTREAM_RETRY_LIMITS = httpx2.Limits(max_connections=100, max_keepalive_connections=0)

# Failures that mean "the pooled connection was already dead" — see Gateway._send_upstream.
# Timeouts are deliberately absent: a ReadTimeout means the machine may be RUNNING the call.
_STALE_CONNECTION_ERRORS = (httpx2.RemoteProtocolError, httpx2.ReadError, httpx2.WriteError)

# JSON-RPC messages are small. The largest legitimate body is a FileUpload tool call carrying
# base64 content generated by a model, which stays far below this. The cap bounds memory: the
# body is held once and parsed once (method + tool name), well inside the unit's MemoryMax.
MAX_BODY_BYTES = 16 * 1024 * 1024

_HOP_BY_HOP = frozenset(
    {
        b"connection",
        b"keep-alive",
        b"proxy-authenticate",
        b"proxy-authorization",
        b"te",
        b"trailer",
        b"trailers",
        b"transfer-encoding",
        b"upgrade",
    }
)
# Never forwarded upstream: the consumer's own credential, values httpx recomputes,
# client-controlled forwarding headers (the machine sees dev1 as the client, nothing else), and the
# rig lease's override, which is for the gateway only.
_STRIP_REQUEST = _HOP_BY_HOP | {
    b"host",
    b"authorization",
    b"content-length",
    b"forwarded",
    b"x-forwarded-for",
    b"x-forwarded-host",
    b"x-forwarded-port",
    b"x-forwarded-proto",
    b"x-real-ip",
    OVERRIDE_HEADER.encode("ascii"),
}
_STRIP_RESPONSE = _HOP_BY_HOP


def _connection_tokens(raw_headers: list[tuple[bytes, bytes]]) -> set[bytes]:
    """Header names listed in ``Connection:`` — hop-by-hop per RFC 9110 §7.6.1."""
    tokens: set[bytes] = set()
    for name, value in raw_headers:
        if name.lower() == b"connection":
            tokens.update(t.strip().lower() for t in value.split(b",") if t.strip())
    return tokens


def forward_request_headers(
    raw_headers: list[tuple[bytes, bytes]], authorization: str | None
) -> list[tuple[bytes, bytes]]:
    """Consumer headers minus hop-by-hop/credential ones, plus the machine's ``Authorization``."""
    drop = _STRIP_REQUEST | _connection_tokens(raw_headers)
    headers = [(name.lower(), value) for name, value in raw_headers if name.lower() not in drop]
    if authorization is not None:
        headers.append((b"authorization", authorization.encode("latin-1")))
    return headers


def forward_response_headers(raw_headers: list[tuple[bytes, bytes]]) -> list[tuple[bytes, bytes]]:
    """Upstream headers minus hop-by-hop ones. The body is relayed raw, so length/encoding hold."""
    drop = _STRIP_RESPONSE | _connection_tokens(raw_headers)
    return [(name.lower(), value) for name, value in raw_headers if name.lower() not in drop]


def bearer_token(header_value: str | None) -> str | None:
    if not header_value:
        return None
    scheme, _, token = header_value.strip().partition(" ")
    token = token.strip()
    if scheme.lower() != "bearer" or not token:
        return None
    return token


@dataclass
class RpcSummary:
    """What the gateway may know about a request body: method + tool name and the byte count of a gentle
    copy, never params."""

    method: str | None = None
    tool: str | None = None
    request_id: Any = None
    call_ids: tuple[Any, ...] = ()  # the id of every ``tools/call`` in the body (#165)
    batch: bool = False
    copy_bytes: int | None = None  # this ONE call is a gentle copy of so many bytes (#212); never in a batch


def summarize_rpc(body: bytes) -> RpcSummary:
    if not body:
        return RpcSummary()
    try:
        message = json.loads(body)
    except (ValueError, UnicodeDecodeError):
        return RpcSummary(method="<non-json>")
    if isinstance(message, dict):
        return _summarize_one(message)
    if isinstance(message, list):  # JSON-RPC batch (older MCP protocol revisions)
        parts = [_summarize_one(m) for m in message if isinstance(m, dict)]
        methods = [p.method for p in parts if p.method]
        tools = [p.tool for p in parts if p.tool]
        return RpcSummary(
            method="batch:" + ",".join(methods) if methods else "batch",
            tool=",".join(tools) or None,
            call_ids=tuple(call_id for p in parts for call_id in p.call_ids),
            batch=True,
        )
    return RpcSummary(method="<non-object>")


def _summarize_one(message: dict) -> RpcSummary:
    method = message.get("method")
    method = method if isinstance(method, str) else None
    tool = copy_bytes = None
    if method == "tools/call":
        params = message.get("params")
        if isinstance(params, dict) and isinstance(params.get("name"), str):
            tool = params["name"]
            copy_bytes = copy_size(tool, params.get("arguments"))
    request_id = message.get("id")
    if not isinstance(request_id, (str, int)) or isinstance(request_id, bool):
        request_id = None
    call_ids = (request_id,) if method == "tools/call" else ()
    return RpcSummary(method=method, tool=tool, request_id=request_id, call_ids=call_ids, copy_bytes=copy_bytes)


def jsonrpc_error(status_code: int, message: str, request_id: Any = None) -> JSONResponse:
    return JSONResponse(
        {"jsonrpc": "2.0", "id": request_id, "error": {"code": -32000, "message": message}},
        status_code=status_code,
    )


def tool_refusal(rpc: RpcSummary, text: str) -> JSONResponse:
    """A tool result with ``isError`` for every ``tools/call`` of *rpc*: the agent reads it like any
    failed tool, where a bare HTTP error would be a broken server to its client."""
    result = {"content": [{"type": "text", "text": text}], "isError": True}
    replies = [{"jsonrpc": "2.0", "id": call_id, "result": result} for call_id in rpc.call_ids]
    return JSONResponse(replies if rpc.batch else replies[0])


# Outcomes that are normal operation; every other outcome is logged at WARNING.
_QUIET_OUTCOMES = frozenset({"ok", "client_disconnect"})


@dataclass
class _Entry:
    """One request's access-log record, filled in as the request progresses."""

    machine: str
    http_method: str
    started: float
    started_at: str = ""
    consumer: str | None = None
    rpc_method: str | None = None
    tool: str | None = None
    status: int | None = None
    outcome: str = "client_disconnect"  # overwritten by every path that knows better
    recorded: bool = False
    windows: list[dict[str, str]] = field(default_factory=list)  # the measurement flags (#151)
    rig_lease: dict[str, Any] | None = None  # the other project's hold this call met (#165)
    end_call: Callable[[], None] = lambda: None  # the request to the box is over (#151's counter)
    end_copy: Callable[[], None] = lambda: None  # and so is its turn as a gentle copy (#212)


class _ConnectionTrace:
    """httpcore ``trace`` extension: did this attempt open a NEW connection to the machine?

    httpcore emits ``connection.connect_tcp.started`` (``connect_unix_socket`` for a socket
    path) only when it dials; a request served from the pool emits no connect event.
    """

    def __init__(self) -> None:
        self.opened_connection = False

    async def __call__(self, event_name: str, info: dict) -> None:
        if event_name.startswith("connection.connect_"):
            self.opened_connection = True


class _UpstreamResponse(StreamingResponse):
    """A StreamingResponse that ALWAYS closes the upstream stream and writes the log line.

    Starlette runs ``background`` only on a clean finish; wrapping ``__call__`` covers the
    client-disconnect and error paths too.
    """

    def __init__(self, upstream: httpx2.Response, body: AsyncIterator[bytes], on_done) -> None:
        super().__init__(body, status_code=upstream.status_code)
        self.raw_headers = forward_response_headers(upstream.headers.raw)
        self._upstream = upstream
        self._on_done = on_done

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        try:
            await super().__call__(scope, receive, send)
        finally:
            self._on_done()
            await self._upstream.aclose()


class Gateway:
    def __init__(
        self,
        config: LiveConfig,
        access_log: AccessLog,
        client: httpx2.AsyncClient,
        retry_client: httpx2.AsyncClient | None = None,
        measurement: Measurement | None = None,
        status_file: Path | None = None,
        rig_lease: RigLease | None = None,
    ) -> None:
        self.measurement = measurement
        self.rig_lease = rig_lease
        # check's machines-status.json: only read to say when an unreachable box last answered (#158)
        self.status_file = status_file
        self.config = config
        self.access_log = access_log
        self.client = client
        # Only for the one stale-connection retry. Defaults to *client* (an injected test client
        # has no pool to be stale).
        self.retry_client = retry_client or client

    async def aclose(self) -> None:
        await self.client.aclose()
        if self.retry_client is not self.client:
            await self.retry_client.aclose()

    def begin(self, machine: str, http_method: str) -> _Entry:
        return _Entry(
            machine=machine,
            http_method=http_method,
            started=time.monotonic(),
            started_at=_dt.datetime.now(_dt.timezone.utc).isoformat(timespec="milliseconds"),
        )

    def identify(self, authorization: str | None, registry: Registry) -> str | None:
        """The consumer an ``Authorization`` header value belongs to."""
        token = bearer_token(authorization)
        return registry.authenticate(token) if token else None

    def authenticate(self, request: Request, entry: _Entry, registry: Registry) -> JSONResponse | None:
        """Step 1: fills in ``entry.consumer``, or returns the 401."""
        consumer = self.identify(request.headers.get("authorization"), registry)
        if consumer is None:
            token = bearer_token(request.headers.get("authorization"))
            outcome = "denied_unknown_token" if token else "denied_missing_token"
            return self._deny(entry, 401, outcome, {"error": "Unauthorized"})
        entry.consumer = consumer
        return None

    async def read_rpc(self, request: Request, entry: _Entry) -> tuple[bytes, RpcSummary] | JSONResponse:
        """Step 4: the body and what the log may know of it, or the 413."""
        body = await _read_body(request)
        if body is None:
            return self._deny(
                entry, 413, "payload_too_large", {"error": f"Payload Too Large (max {MAX_BODY_BYTES} bytes)"}
            )
        rpc = summarize_rpc(body)
        entry.rpc_method, entry.tool = rpc.method, rpc.tool
        return body, rpc

    def finish(self, entry: _Entry, status: int | None, outcome: str) -> None:
        entry.status, entry.outcome = status, outcome
        self._record(entry)

    def contact(self, entry: _Entry, machine: str, url: str, registry: Registry, *, running: bool) -> None:
        """A request of *entry*'s consumer is about to be sent to *machine*: the ONE place where such a
        request is counted, and flagged when another account holds the box (#151). It never refuses."""
        if self.measurement is None:
            return
        flags, entry.end_call = self.measurement.contact(entry.consumer, registry, url, running=running)
        for flag in flags:
            if flag not in entry.windows:
                entry.windows.append(flag)
            logger.warning(
                "call to a held box: machine=%r consumer=%s rpc=%r tool=%r box=%s account=%s kind=%s",
                machine,
                entry.consumer,
                entry.rpc_method,
                entry.tool,
                flag["box"],
                flag["account"],
                flag["kind"],
            )

    def rig_lease_refusal(
        self, entry: _Entry, rpc: RpcSummary, registry: Registry, override: str | None
    ) -> JSONResponse | None:
        """The answer to a tool call for a box that another project holds (#165), or None: send it on,
        also because *override* (the header) gives a reason. That reason is in the service log only.
        A gentle copy (#212) is let through too, with ``copy`` in the entry: it still needs its turn.
        Both paths come through here, ``/<machine>/mcp`` and the fleet server's ``Call``."""
        if self.rig_lease is None or not rpc.call_ids:
            return None
        hold = self.rig_lease.held_against(entry.consumer, registry, entry.machine)
        if hold is None:
            return None
        reason = decode_reason(override)
        entry.rig_lease = {"resource": hold.resource, "holder": hold.holder, "overridden": reason is not None}
        if reason is not None:
            logger.warning(
                "rig lease OVERRIDDEN: machine=%r consumer=%s tool=%r box=%s holder=%s reason: %s",
                entry.machine,
                entry.consumer,
                entry.tool,
                hold.resource,
                hold.holder,
                reason,
            )
            return None
        if rpc.copy_bytes is not None and self.rig_lease.lets_copy(hold):
            entry.rig_lease["copy"] = True
            return None
        self.finish(entry, 200, "refused_rig_lease")
        return tool_refusal(rpc, self.rig_lease.refusal(hold))

    async def _copy_turn(self, request: Request, entry: _Entry, size: int) -> bool:
        """Wait for the box's turn for a gentle copy; False = the client left meanwhile. A client that
        leaves ends no running handler, so it is watched here: a call for nobody must not take a turn."""

        async def turn() -> None:
            entry.end_copy = await self.rig_lease.copy_turn(entry.machine, size)

        waiting = asyncio.ensure_future(turn())
        leaving = asyncio.ensure_future(_client_left(request))
        try:
            await asyncio.wait({waiting, leaving}, return_when=asyncio.FIRST_COMPLETED)
            if waiting.done():
                waiting.result()
                return True
            return False
        except BaseException:  # cancelled: the fleet's caller left. No await here: anyio cancels each one again.
            self._record(entry)
            raise
        finally:
            waiting.cancel()  # gives a turn back that it is just getting
            leaving.cancel()

    def record_refusal(self, consumer: str, machine: str, tool: str, status: int, outcome: str) -> None:
        """A fleet tool refused a machine: the same audit line a refused ``/<machine>/mcp`` gets."""
        entry = self.begin(machine if is_valid_machine_name(machine) else "<invalid>", "POST")
        entry.consumer, entry.rpc_method, entry.tool = consumer, "tools/call", tool
        self.finish(entry, status, outcome)

    async def handle(self, request: Request) -> Response:
        entry = self.begin(request.path_params["machine"], request.method)
        if not is_valid_machine_name(entry.machine):
            # Unauthenticated input: refused before auth, and only ever logged via %r.
            return self._deny(entry, 404, "denied_bad_machine_name", {"error": "Not Found"})
        registry, machines = self.config.snapshot()

        denied = self.authenticate(request, entry, registry)
        if denied is not None:
            return denied
        consumer = entry.consumer

        if entry.machine not in registry.consumers[consumer].machines:
            return self._deny(
                entry, 403, "denied_not_allowed", {"error": "Forbidden: consumer is not allowed this machine"}
            )
        if entry.machine not in registry.exposed:
            return self._deny(entry, 404, "denied_unexposed", {"error": "Not Found"})

        read = await self.read_rpc(request, entry)
        if isinstance(read, JSONResponse):
            return read
        body, rpc = read

        upstream = machines.get(entry.machine)
        if upstream is None:
            logger.error(
                "machine %r is exposed and allowed for %r but missing from the machine source %s",
                entry.machine,
                consumer,
                self.config.machines_path,
            )
            entry.status, entry.outcome = 503, "upstream_not_configured"
            self._record(entry)
            return jsonrpc_error(503, f"Machine '{entry.machine}' is not configured on the gateway", rpc.request_id)

        override = request.headers.get(OVERRIDE_HEADER)
        refused = self.rig_lease_refusal(entry, rpc, registry, override)
        if refused is None and entry.rig_lease is not None and entry.rig_lease.get("copy"):
            if not await self._copy_turn(request, entry, rpc.copy_bytes):
                self._record(entry)
                return Response(status_code=499)  # nobody reads it
            refused = self.rig_lease_refusal(entry, rpc, registry, override)  # the lease may be another one now
        if refused is not None:
            return refused

        url = upstream.url
        if request.url.query:
            url = f"{url}?{request.url.query}"
        headers = forward_request_headers(request.headers.raw, upstream.authorization)

        def build_request(trace: _ConnectionTrace | None) -> httpx2.Request:
            return httpx2.Request(
                request.method,
                url,
                headers=headers,
                content=body or None,
                extensions=upstream_extensions(request.method, trace),
            )

        logger.debug(
            "forwarding consumer=%s machine=%r %s rpc=%r tool=%r body=%dB",
            consumer,
            entry.machine,
            request.method,
            rpc.method,
            rpc.tool,
            len(body),
        )
        # Only a POST can be running something; the GET stream is idle (measure.py).
        self.contact(entry, entry.machine, upstream.url, registry, running=request.method == "POST")
        try:
            upstream_response = await self._send_upstream(build_request, entry)
        except httpx2.RequestError as exc:
            logger.warning(
                "machine %r unreachable [%s] (consumer=%s rpc=%r tool=%r): %s: %s",
                entry.machine,
                cause_of(exc),
                consumer,
                rpc.method,
                rpc.tool,
                type(exc).__name__,
                exc,
            )
            entry.status, entry.outcome = 503, "upstream_unreachable"
            self._record(entry)
            return jsonrpc_error(503, describe(entry.machine, upstream.url, exc, self.status_file), rpc.request_id)
        except BaseException as exc:  # e.g. cancelled before the headers: the box had the request
            if not isinstance(exc, asyncio.CancelledError):
                entry.outcome = "gateway_error"
            self._record(entry)  # with its flag, and it ends the call in the counter (#151)
            raise

        entry.status = upstream_response.status_code
        return _UpstreamResponse(
            upstream_response,
            self._relay(upstream_response, entry),
            on_done=functools.partial(self._record, entry),
        )

    async def _send_upstream(
        self, build_request: Callable[[_ConnectionTrace | None], httpx2.Request], entry: _Entry
    ) -> httpx2.Response:
        """Send the request; if a stale pooled connection killed it, send it ONCE more.

        ``client.send(stream=True)`` returns as soon as the response headers are in, so anything
        it raises happened before the machine answered. The retry is limited to the stale
        keep-alive case: a stale-connection error class, on an attempt that REUSED a pooled
        connection. Never retried: a failure on a connection dialled for this very request (the
        machine accepted the request and then dropped it — it may have run it), a connect error,
        a timeout, and anything after the headers (mid-stream, see ``_relay``).

        Why the retry cannot run a tool twice rests on two properties of the machines (remoteos
        on fastmcp/uvicorn), not on anything the gateway can observe:

        1. uvicorn closes an idle connection when its ``timeout_keep_alive`` fires and discards
           whatever request bytes race in, so the request never reached MCP.
        2. A machine answers ``tools/call`` as SSE (``serve`` runs streamable-http with
           ``stateless_http=True`` and fastmcp's ``json_response`` left at its default False),
           so the 200 + headers go out while the tool runs. A failure DURING a tool call is
           therefore post-headers and lands in ``_relay``, never here. A machine started with
           ``json_response`` on (e.g. ``FASTMCP_JSON_RESPONSE=1``) would break this property:
           a reset on a reused connection mid-tool could then run that tool twice.

        h11 also maps a malformed response to ``RemoteProtocolError``; uvicorn does not produce
        one, so on these machines that class before headers means the peer closed.

        The retry goes through ``retry_client``, which keeps no idle connection: it always
        dials, even when the main pool holds further stale connections to the same machine.
        """
        trace = _ConnectionTrace()
        try:
            return await self.client.send(build_request(trace), stream=True)
        except _STALE_CONNECTION_ERRORS as exc:
            if trace.opened_connection:
                raise
            logger.info(
                "machine %r closed a pooled connection before answering (consumer=%s rpc=%r tool=%r): %s: %s"
                " — retrying once on a fresh connection",
                entry.machine,
                entry.consumer,
                entry.rpc_method,
                entry.tool,
                type(exc).__name__,
                exc,
            )
        return await self.retry_client.send(build_request(None), stream=True)

    async def _relay(self, upstream_response: httpx2.Response, entry: _Entry) -> AsyncIterator[bytes]:
        try:
            async for chunk in upstream_response.aiter_raw():
                yield chunk
        except httpx2.RequestError as exc:
            entry.outcome = "upstream_stream_error"
            logger.warning(
                "machine %r stream broke mid-response (consumer=%s rpc=%r): %s: %s",
                entry.machine,
                entry.consumer,
                entry.rpc_method,
                type(exc).__name__,
                exc,
            )
            # Re-raise: the server then aborts the connection, so the consumer sees a broken
            # response instead of a well-formed end of stream that looks like success.
            raise
        if entry.status in (401, 403):
            # The MACHINE rejected the key from the key store (stale/rotated key). The status
            # is relayed unchanged; the outcome makes it distinguishable from our own 401/403.
            entry.outcome = "upstream_denied"
        else:
            entry.outcome = "ok"

    def _deny(self, entry: _Entry, status: int, outcome: str, payload: dict) -> JSONResponse:
        entry.status, entry.outcome = status, outcome
        self._record(entry)
        return JSONResponse(payload, status_code=status)

    def _record(self, entry: _Entry) -> None:
        if entry.recorded:
            return
        entry.recorded = True
        entry.end_call()
        entry.end_copy()
        duration_ms = round((time.monotonic() - entry.started) * 1000, 1)
        self.access_log.write(
            {
                "ts": entry.started_at,
                "consumer": entry.consumer,
                "machine": entry.machine,
                "http_method": entry.http_method,
                "rpc_method": entry.rpc_method,
                "tool": entry.tool,
                "status": entry.status,
                "outcome": entry.outcome,
                "duration_ms": duration_ms,
                **({"measure_window": entry.windows} if entry.windows else {}),
                **({"rig_lease": entry.rig_lease} if entry.rig_lease else {}),
            }
        )
        level = logging.INFO if entry.outcome in _QUIET_OUTCOMES else logging.WARNING
        logger.log(
            level,
            "%s machine=%r consumer=%s rpc=%r tool=%r status=%s outcome=%s duration_ms=%.1f",
            entry.http_method,
            entry.machine,
            entry.consumer,
            entry.rpc_method,
            entry.tool,
            entry.status,
            entry.outcome,
            duration_ms,
        )


async def _read_body(request: Request) -> bytes | None:
    """The request body, or None when it exceeds ``MAX_BODY_BYTES``."""
    declared = request.headers.get("content-length", "")
    if declared.isdigit() and int(declared) > MAX_BODY_BYTES:
        return None
    chunks: list[bytes] = []
    size = 0
    async for chunk in request.stream():
        size += len(chunk)
        if size > MAX_BODY_BYTES:
            return None
        chunks.append(chunk)
    return b"".join(chunks)


async def _client_left(request: Request) -> None:
    """Returns when the client of *request*, whose body is read, is gone."""
    while (await request.receive())["type"] != "http.disconnect":
        pass


async def healthz(request: Request) -> JSONResponse:
    return JSONResponse({"status": "ok", "version": __version__})


def upstream_extensions(method: str, trace: _ConnectionTrace | None) -> dict:
    """The request's trace hook and, for anything but a POST, its shorter read timeout."""
    extensions: dict = {} if method == "POST" else {"timeout": UPSTREAM_IDLE_TIMEOUT.as_dict()}
    if trace is not None:
        extensions["trace"] = trace
    return extensions


def _upstream_client(limits: httpx2.Limits) -> httpx2.AsyncClient:
    return httpx2.AsyncClient(
        timeout=UPSTREAM_TIMEOUT,
        limits=limits,
        trust_env=False,
        follow_redirects=False,
        mounts=client_mounts(limits),  # machines in client mode (#226)
    )


def create_app(
    config: LiveConfig,
    access_log: AccessLog,
    *,
    upstream_client: httpx2.AsyncClient | None = None,
    measurement: Measurement | None = None,
    status_file: Path | None = None,
    rig_lease: RigLease | None = None,
) -> Starlette:
    """Build the gateway app. Tests inject *upstream_client* (an in-process transport), which
    then also carries the stale-connection retry. Without *measurement* nothing is flagged or counted,
    without *rig_lease* no call is refused for one."""
    if upstream_client is not None:
        gateway = Gateway(
            config,
            access_log,
            upstream_client,
            measurement=measurement,
            status_file=status_file,
            rig_lease=rig_lease,
        )
    else:
        gateway = Gateway(
            config,
            access_log,
            _upstream_client(UPSTREAM_LIMITS),
            retry_client=_upstream_client(UPSTREAM_RETRY_LIMITS),
            measurement=measurement,
            status_file=status_file,
            rig_lease=rig_lease,
        )

    fleet = FleetEndpoint(gateway)

    @asynccontextmanager
    async def lifespan(app: Starlette):
        loop = asyncio.get_running_loop()
        sighup = getattr(signal, "SIGHUP", None)
        installed = False
        if sighup is not None:
            try:
                loop.add_signal_handler(sighup, _on_sighup, config)
                installed = True
            except (NotImplementedError, RuntimeError) as exc:
                logger.warning("SIGHUP reload unavailable (%s) — file-change reload still active", exc)
        logger.info("remoteos-gateway v%s started (SIGHUP reload %s)", __version__, "on" if installed else "off")
        try:
            async with (
                measurement.lifespan() if measurement is not None else nullcontext(),
                rig_lease.lifespan() if rig_lease is not None else nullcontext(),
                fleet.lifespan(),
            ):
                yield
        finally:
            if installed:
                loop.remove_signal_handler(sighup)
            await gateway.aclose()
            logger.info("remoteos-gateway stopped")

    routes = [
        Route("/healthz", healthz, methods=["GET"]),
        Route(FLEET_MCP_PATH, fleet),  # before the machine route: "fleet" is no machine name
        Route("/{machine}/mcp", gateway.handle, methods=["GET", "POST", "DELETE"]),
    ]
    app = Starlette(routes=routes, lifespan=lifespan)
    app.state.gateway = gateway
    app.state.fleet = fleet
    return app


def _on_sighup(config: LiveConfig) -> None:
    logger.info("SIGHUP received — reloading registry and machine source")
    config.reload(force=True)
