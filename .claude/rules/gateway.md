---
paths:
  - "src/remoteos/gateway/**"
  - "tests/test_gateway*.py"
  - "tests/gateway_harness.py"
  - "tests/conftest.py"
  - "tests/fleet_harness.py"
  - "tests/measure_harness.py"
  - "tests/rig_lease_harness.py"
  - "tests/test_measure_registry.py"
  - "tests/test_measure_window_script.py"
  - "scripts/test-measure-window.sh"
  - "src/remoteos/release_channel.py"
  - "tests/test_release_channel.py"
  - "scripts/create-release.sh"
  - "deploy/remoteos-gateway*"
  - "installers/enroll-*/**"
  - "installers/enroll-values.conf"
  - "enroll.ps1"
  - "enroll-linux.sh"
  - "enroll.sh"
  - "src/remoteos/client_link.py"
  - "src/remoteos/client_proof.py"
  - "tests/test_client_mode.py"
  - "tests/test_enroll_wrappers.py"
  - "tests_windows/test_enroll_ps1.py"
---

# remoteos-gateway (dev1 MCP gateway, #25) — gotchas

The full text of this rule is in `.claude/rules-reference/gateway.md`, which is not loaded automatically: before you change this area, grep that file for the topic, or take the line number from the index, and read that section there.

## Index of the full text (line number: section)

- 5: HTTP client is `httpx2`, not `httpx`.
- 12: `httpx2.ASGITransport` buffers the whole response body.
- 16: uvicorn advertises ASGI spec_version 2.3.
- 21: Upstream keep-alive (#25 reopened).
- 37: `UPSTREAM_TIMEOUT.read` = 3700 s (#67):
- 43: Why a box is unreachable (#158, `unreachable.py`):
- 52: **Decision order:** malformed machine name → 404 (before auth, so the raw value never reaches a log), then 401 → 403 → 404 (the design…
- 57: Consumer-supplied strings
- 60: Never log or forward the consumer token, the machine key, or tool arguments.
- 64: **Fail closed.** A deleted registry is an empty registry (deny all).
- 67: **Test fixtures:** `block-sensitive-staging.sh` flags `TOKEN = ...` in tests even though the values come from `secrets.token_hex`.
- 70: Rollout (dev1, owner account):
- 79: **Unit hardening:** only `NoNewPrivileges`, `RestrictAddressFamilies` and `MemoryMax` are enforced for a `--user` unit on dev1.…
- 85: Every project through the gateway (#51): key store, manifest, sync-configs, check
  - 87: **Modules:** `keystore.py` (machines.json I/O, `set_key`, the import), `manifest.py` (projects.toml), `sync.py` (the generator)…
  - 93: The key-store shape lives in `registry.py`
  - 100: `fileops.py` is stdlib-only, py3.8+, with no package imports:
  - 118: **What sync owns:** an entry whose url is one sync writes (`<gateway>/<name>/mcp`, or in direct mode the key store's url), or sync's…
  - 137: A lone surrogate escape (`\ud800`) anywhere in a config
  - 139: Byte-equal non-fleet entries:
  - 145: Token order (no window with an unknown token):
  - 152: `managed_by: "sync-configs"`
  - 157: Exposure is a kill switch sync never undoes:
  - 159: Import never downgrades the key store:
  - 166: `consumer add` / `allow` refuse a sync-managed consumer
  - 168: Org per machine (#105, owner 2026-11-17: Slovnormal apart from nlmedia):
  - 195: `edit_keystore` saves only when the content changed:
  - 197: **`check`:** - `notified: false` survives a failed notification, so the next run retries it. - **`airuleset.py notify --body` exits 0 even…
  - 223: Owner notices (`owner_notice.py`, #102, airuleset #1300):
  - 269: Version drift (`drift.py`, #63, resolver `remoteos/release_channel.py`):
  - 290: No admin (`no_admin.py`, #57):
  - 293: Boxes that sleep after hours (`sleep_rule.py`, #118, owner 2026-11-17):
  - 324: Restart list (`live_sessions.py` + `session_scan.py`, #66; print-only since #109):
  - 343: Fleet server (`fleet.py`, #51 Phase 2):
  - 385: Aliases (#162, owner 2026-12-09: no rename):
  - 402: Dry run = one choke point:
  - 405: Import writes no empty key store
  - 423: **Tests:** `tests/fleet_harness.py`. - `FakeFleetMachine` is a REAL `ThreadingHTTPServer` on 127.0.0.1, so CLI commands that run their own…
- 431: Remove / rename (#109): `cli_machine_edit.py`, `manifest.remove_machines` / `rename_machine`
  - 433: Order: validate everything first (key store names, manifest edit computed with `dry_run=True`, the registry rename on a loaded copy), then…
  - 437: Resumable, never half-silent:
  - 452: `remove` = `Registry.forget_machine` (unexpose + out of EVERY allow-list, hand-made ones too: only narrows); refuses when a project would…
  - 454: `rename` = `Registry.rename_machine`: exposure follows (a kill-switched OLD stays unexposed as NEW), every consumer's OLD becomes NEW in…
  - 459: `manifest._edit_machines` edits TEXT in reverse order: a value alone on its line (+ its comma and trailing comment) loses the line; inline…
  - 463: A dry run edits nothing, not even `.projects.lock` (`_manifest_lock` is a nullcontext): registry changes on a loaded copy, the sync dry on…
  - 465: Fault tests use REAL failures: a lock file mode 000 (`locked_out`), a read-only config dir.
  - 466: `check` needs nothing: its status and fleet notices come from the key store, so the next run forgets the box…
  - 468: Tests (`tests/test_gateway_machine_remove.py`) never touch a live machine: temp copies only.
- 470: Measurement windows (#151): `measure_registry.py`, `measure.py`, `counter_file.py`, `bounded.py`, `unchecked.py`, `check.hold_machines`
  - 472: **Flag only.** Refusing, delaying or changing a call because of a window needs the owner's direct OK (airuleset#1419).
  - 474: Two different rules (decided on #151):
  - 477: airuleset owns the registry format (`cli_measure.py`).
  - 481: **One place:** `Gateway.contact` flags and counts.
  - 484: A POST is `begin` + `entry.end_call`. `_record` ends it on every path, also when the call is cancelled before the headers: one missed end…
  - 487: **Consumer -> account** is the manifest's `account`, only for a `managed_by` consumer of a project whose `host` is this host.
  - 490: **Untrusted files:** open relative to the parent folder with `O_NOFOLLOW | O_NONBLOCK`, then check `S_ISREG`.
  - 494: Limits and logged problems are per account, never only overall:
  - 501: A call must never do work per declared box:
  - 506: `--measure-root` is a `click.Path` with NO checks (`readable=False` too): click would refuse to start the gateway, and every command, on an…
  - 508: A machine with several boxes is flagged for each held one but never counted.
  - 510: File work that can hang = `bounded.py`, never `asyncio.to_thread`.
  - 516: Only the managed gateway writes the counter (`counter_file.py`):
  - 526: The counter never claims history it does not have:
  - 529: `check`: a skipped machine is in `status["machines"]` but not in `checked`.
  - 531: A skipped box is part of a fleet kind only if it was TOLD (`fleet_told`)
  - 535: A window limit per file does not protect the watchdog:
  - 538: A repair logs in to its recipe's ssh host, which may be another box than the url's.
  - 540: **Tests:** the registry's default path is absolute, and a gateway started with the setting deletes and writes its file there.
  - 545: A script that starts a background process proves its clean-up:
- 552: Enrollment (#26): `enroll.py`, `cli_enroll.py`, `manifest.add_machine`
  - 554: The public drop lane cannot take a box's POST.
  - 558: `cloudflared tunnel --config <empty file>`, always:
  - 560: A quick tunnel's name resolves ~10 s after the log prints it, and an earlier lookup is cached negative:
  - 563: The endpoint is airuleset's `vault_server.py`, never a receiver here:
  - 566: Whoever holds the URL can post first
  - 569: `enroll-finish` stores the key and exposes a new machine before it edits the manifest, so a retry needs `--replace` (the printed line…
  - 571: TERM and HUP raise `SystemExit` while the tunnel is up (`_exit_on_signals`): python's default skips `finally`, and the public tunnel…
  - 573: `add_machine` edits TEXT (comments are the owner's), through `fileops` (lock, dated backup, a symlink stays one), and writes only when the…
  - 575: Tests: the child of the fake `secret exec` is a real process, so a monkeypatch does not reach `enroll-finish`: machines on 127.0.0.1 go…
  - 578: Enroll a box behind the sites' NAT with `--url`.
- 580: Permanent enrollment (#101): `enroll_listen.py`, `enroll_queue.py`, `cli_enroll_queue.py`, `installers/enroll-*`
  - 582: The README shows ONE install command (#139):
  - 585: One fixed README line per OS
  - 590: The values are PUBLIC constants (the endpoint only queues), so enroll.ps1 relaunches itself for UAC (`-EncodedCommand`, the ref and the…
  - 595: enroll.ps1 makes install.ps1's checks itself (#141)
  - 599: A failed install posts its log tail
  - 602: **The listener** binds loopback only (`_loopback_only`), `proxy_headers=False`; the poster is `CF-Connecting-IP` only when the peer is…
  - 610: **The queue:** one 0600 file per registration (temp + rename), 0700 dirs, 24 h expiry (the key goes with the file), a repost of the same…
  - 617: **`enroll-accept`** = `finish_registration` (shared with `enroll-finish`) with `check_hostname`: the public `/health` of each candidate…
  - 625: The PowerShell relaunch command ends `$enrollCode = $LASTEXITCODE; try { Read-Host } catch {}; exit $enrollCode`: a window's exit code is…
  - 627: **The owner notice** is the one fleet kind in U (#189), `enroll-pending`, built from `status["enroll_pending"]` (`[[id, hostname]]`, written by…
  - 630: **The public hostname** (`enroll-dev1.newlevel.media` -> a named tunnel -> 127.0.0.1:8817) is an account-level Cloudflare change…
  - 633: Tests: `test_gateway_enroll_listen.py` (real HTTP through uvicorn + the real command as a child), `test_gateway_enroll_accept.py`…

<!-- rules-split 80602c99 3fd50175 9ce6bc9e 94715c5b be2bf57b e66e480f 98b484a1 cc56ddc9 e45fd616 9d6b2056 b4d798ab 8b560f03 672fcce2 22bd4b31 15598938 fc7dad46 59b4d453 f42ebf91 5fae2f3d ed845952 3ccc8003 254e1f69 feb4cb08 39fe0418 04d57c98 675dfcc8 d645b386 22b9324f d16143d1 e28c1703 f9d112af -->

## Newest sections, in full

## Measurement windows (#151): `measure_registry.py`, `measure.py`, `counter_file.py`, `bounded.py`, `unchecked.py`, `check.hold_machines`

[… the earlier parts of this section are in the reference file]

- **A window limit per file does not protect the watchdog:** windows are renewed. `status["skipped_since"]`
  (`unchecked.py`) does. It is apart from `machines` (a never-checked box has no record), only a real
  check removes an entry, and after 24 h `fleet-unchecked` is reported without contacting the box.
- **A repair logs in to its recipe's ssh host, which may be another box than the url's.** `hold_machines`
  blocks a held box (address or name) and, while any window is open, every host it cannot place.
- **Tests:** the registry's default path is absolute, and a gateway started with the setting deletes and
  writes its file there. `conftest` and `hermetic_child_env` both set `REMOTEOS_GATEWAY_MEASURE_ROOT`, and a new child
  process must set it too. `measure_harness.Clock` moves the wall and the monotonic clock separately, and
  a jump of over 30 s needs a `refresh()` before a `write()`. To try it by hand on dev1, run
  `scripts/test-measure-window.sh`, never a `serve` on the live registry.
- **A script that starts a background process proves its clean-up:** `function &` starts a shell, and `$!`
  is that shell, so stopping it left the gateway running (second review, R3). Use an array,
  set the traps before the first start, ask `jobs -rp` (a PID can be reused), and wait. A signal can come
  between `&` and saving the PID, so the clean-up uses `$!`. `tests/test_measure_window_script.py` checks
  every PID and the process group after success, failure, a used port and Ctrl-C. When you run anything
  by hand, look for what it left, too, and never use a broad `pkill -f`.

## Enrollment (#26): `enroll.py`, `cli_enroll.py`, `manifest.add_machine`

- **The public drop lane cannot take a box's POST.** `drop-dev1` sits behind Cloudflare Access: only
  `/healthz` has a bypass, so `POST /<token>/` gets a 302 from the edge, valid token or not (measured
  2026-10-31). Hence `secret request --private` (binds tailscale) + a quick tunnel. Python's default
  user agent also gets 403 from Cloudflare: name one (`USER_AGENT`).
- **`cloudflared tunnel --config <empty file>`, always:** with `~/.cloudflared/config.yml` present (dev1
  has spinbike's) a quick tunnel answers 404 to everything, from that file's catch-all.
- **A quick tunnel's name resolves ~10 s after the log prints it, and an earlier lookup is cached
  negative:** `Tunnel.wait_for_host` sleeps `DNS_SETTLE_S` before its first probe, and a URL is printed
  only after `/healthz` answered 204 through it. `GET /` is 501 there: not a route.
- **The endpoint is airuleset's `vault_server.py`, never a receiver here:** a third credential endpoint
  would need its hardening. It stores the raw body, so the installer's JSON is one vault value and
  reaches `enroll-finish` on stdin through `secret exec --stdin` (the key is in no argv and no env).
- **Whoever holds the URL can post first** (the vault's stated threat model): the name and projects
  come from dev1's command line, the body picks neither. The key goes only to private/tailscale IPv4
  literals (`_private_ipv4`), never a public or loopback one; `--url` is the operator's override.
- `enroll-finish` stores the key and exposes a new machine before it edits the manifest, so a retry
  needs `--replace` (the printed line carries it) and still finds the machine exposed.
- TERM and HUP raise `SystemExit` while the tunnel is up (`_exit_on_signals`): python's default skips
  `finally`, and the public tunnel outlived the run.
- `add_machine` edits TEXT (comments are the owner's), through `fileops` (lock, dated backup, a
  symlink stays one), and writes only when the result parses to the same manifest plus that machine.
- Tests: the child of the fake `secret exec` is a real process, so a monkeypatch does not reach
  `enroll-finish`: machines on 127.0.0.1 go through `--url`.

- **Enroll a box behind the sites' NAT with `--url`.** A box posts the addresses it sees: strih-pp is 10.77.8.202 on its own NIC and 10.76.8.202 from dev1, so the posted address is unreachable and the finish fails (live, #26). The registration stays in the vault for an hour: rerun the printed finish command with `--url http://<name>.lan:8092/mcp`. A name must start with `win-`, `linux-` or `mac-`.

## Permanent enrollment (#101): `enroll_listen.py`, `enroll_queue.py`, `cli_enroll_queue.py`, `installers/enroll-*`

- **The README shows ONE install command (#139):** the `enroll.ps1` line at the top; Linux and macOS are in a closed
  block, and no plain `install.*` one-liner is in it (it installs but never registers the box; the owner ran it once
  and waited half an hour). `tests/test_readme_onboarding.py` pins this. Plain installs: the `remoteos-install` skill.
- **One fixed README line per OS** (`enroll.ps1`, `enroll-linux.sh`, `enroll.sh`, generated; the endpoint +
  dev1's public SSH key come from `installers/enroll-values.conf` through `@@NAME@@` placeholders, a
  missing value fails the build). They run the normal installer with `REMOTEOS_ENROLL` = the permanent
  URL, so the installers' enrollment code (#26) is unchanged: the URL must keep passing `enroll_url_ok` /
  `Test-RemoteOSEnrollUrl` (one path segment + `/`: `/enroll/`) and the listener must answer exactly `ok`.
- The values are PUBLIC constants (the endpoint only queues), so enroll.ps1 relaunches itself for UAC
  (`-EncodedCommand`, the ref and the checked ring inside) — unlike #26's one-time URL, which never crosses the elevation.
  The installer runs as a CHILD powershell (`-File`: no pause, its `exit` cannot end the wrapper); a
  piped wrapper never `exit`s (it would close the person's console). The bash child gets `</dev/null`:
  the rest of the piped script must not reach it.
- **enroll.ps1 makes install.ps1's checks itself (#141)**: it relaunches before install.ps1 runs, so without them
  it dropped the key and the ring, and with UAC off a standard user got window after window. `05-gate.ps1` holds exact
  copies of three functions (one file is downloaded; `test_enroll_wrappers.py` compares them). An explicit key means
  no relaunch. `REMOTEOS_MCP_RELAUNCHED` ends the chain. The key leaves the environment first, and only the installer child gets it.
- **A failed install posts its log tail** (`POST /enroll/log`, text, `X-Remoteos-Host/Os/Exit` headers,
  no JSON escaping in bash/PS); the server validates the headers (`log_meta`) and keeps the newest
  `MAX_LOGS`. `enroll-log` reads them. `check` tells the live session of each failed one once (`install-failed`, #230). PowerShell: a reply with no text content type is `byte[]`.
- **The listener** binds loopback only (`_loopback_only`), `proxy_headers=False`; the poster is
  `CF-Connecting-IP` only when the peer is loopback (cloudflared). Caps: 16 KiB registration / 256 KiB
  log, enforced while streaming (a missing or lying Content-Length too; `isascii()` before `isdigit()`),
  per-poster + global sliding window keyed by `source_group` (IPv4 address, IPv6 /64: one host holds a
  /64), registrations and logs on SEPARATE limiters, `MAX_PENDING` + `MAX_PER_SOURCE` in the queue
  (review round 1: 5 addresses filled the queue for 24 h). `enroll-reject --source <ip>` / `--all` clean
  a flood. No `--log-level debug` (uvicorn would log bodies). Errors name the field
  (`parse_registration`), never the value.
- **The queue:** one 0600 file per registration (temp + rename), 0700 dirs, 24 h expiry (the key goes
  with the file), a repost of the same hostname + key is the same entry, ids are 8 hex checked before
  any path, every file is re-validated on read (a tampered one is skipped). The folders are listed
  with `os.scandir`, never `Path.glob` (it answers "none" for a mode-000 folder): an unreadable queue
  RAISES, so `check` keeps the last list instead of clearing the notice. Expiry runs inside `pending()`,
  so `check`'s 10-minute timer is the expiry clock. `enroll-log` prints control characters as `?`
  (`printable`): the text is anyone's, an ESC sequence could rewrite the operator's screen.
- **`enroll-accept`** = `finish_registration` (shared with `enroll-finish`) with `check_hostname`: the
  public `/health` of each candidate must report the posted hostname (short names compared,
  case-insensitive; a server that reports none does NOT match) BEFORE the key is sent there. Candidates
  are private/tailscale only (`candidate_urls`), `--url` the override. A failure BEFORE the key is
  stored keeps the entry; `after_store` drops it once the key store + manifest hold the machine (the
  retry is then `sync-configs`/`check`), so the closing `check` no longer lists it. **`ctx.invoke`
  fills a parameter's DEFAULT, never its envvar**: `finish_registration` passes `enroll_dir` (and
  `releases_url`) itself, else the check read dev1's real queue from the tests.
- The PowerShell relaunch command ends `$enrollCode = $LASTEXITCODE; try { Read-Host } catch {}; exit
  $enrollCode`: a window's exit code is its LAST statement's, and the Read-Host made every failure a 0.
- **The owner notice** is the one fleet kind in U (#189), `enroll-pending`, built from `status["enroll_pending"]`
  (`[[id, hostname]]`, written by `check` from the queue; an unreadable queue keeps the last list, never
  clears). ONE item, only a changed id set re-sends, an empty queue clears it.
- **The public hostname** (`enroll-dev1.newlevel.media` -> a named tunnel -> 127.0.0.1:8817) is an
  account-level Cloudflare change: airuleset's (#1241), never minted from this project. No Access app
  covers `*.newlevel.media` (checked 2026-11-17), so the hostname needs no Access bypass.
- Tests: `test_gateway_enroll_listen.py` (real HTTP through uvicorn + the real command as a child),
  `test_gateway_enroll_accept.py`, `test_enroll_wrappers.py` (the generated bash wrappers piped into bash
  with a fake curl; also under bash 3.2 in the shell job), `tests_windows/test_enroll_ps1.py`.

## Rig lease (#165): `rig_lease.py`, `rig_override.py`, `[rig_lease]` in `projects.toml`

- **This one refuses (owner, 22.12.2026); measurement windows still only flag.** One place:
  `Gateway.rig_lease_refusal`, next to `contact`, before anything is sent or counted. The fleet's `Call`
  meets it inside `handle`, so never add a second check in `fleet.py` or `remoteos-call`.
- **Unknown = pass, always.** An error status or a broken answer is unknown at once, no answer keeps the
  last one for 30 s. Never make a doubt refuse: the gateway is the emergency access to these boxes. The one
  exception is the lease's own word: `held` with no readable holder refuses everybody.
- The box's own `resources.<name>` entry decides, never the top-level `holder` (one of several). The format
  is dcontroller's (`rig/lease/rig_lease_state.py`); `degraded_view` has no `resources` at all.
- **The one exception is a gentle copy (#212, owner 27.12.2026):** `copy_size` knows the two calls of
  `remoteos-call get`; both sizes are pinned equal to the client's and the agent's by a test. A `length` that is not a small int
  means the whole file at full disk speed: never widen this to another tool or to an unranged call.
- A copy's turn (`RigLease.copy_turn`) ends in `_record`, like `end_call`, and after `COPY_TURN_S` at the latest. Starlette
  does not cancel a handler whose client left, so `Gateway._copy_turn` watches `receive()`; the fleet's path IS
  cancelled, and anyio cancels every further `await` there, so clean up without one. The lease is asked again after the wait.
- The refusal's text must not start with `Machine '<name>'`: `remoteos-call` reads that as the gateway's own
  refusal (126). It is a tool error (125) on both paths.
- **The poll uses the bare `AsyncHTTPTransport`:** an `httpx2` client logs every request at INFO, one line
  every 3 s for good.
- **A project's `aliases` (#228) are for a rename** and count only in `Hold.belongs_to`: never use them for access.
- **A direct project is mixed:** `Manifest.routed(project)` says which machines go through the gateway, and
  sync, the allow-list and the withdrawal all use it. Never test `mode` for "has a consumer".
- `machine remove` / `rename` refuse a machine the table names, and sync refuses a table that names an unknown
  machine or a box with a second key store name at the same address: each would drop a box's protection without a word.
- Deploy order: install -> restart the gateway -> add the table -> `sync-configs`. An older version refuses a
  manifest with the table.

## Client mode (#226): `client_link.py` (agent), `client_listen.py` (in `enroll-listen`), `client_transport.py`

- **One WebSocket per connection, on purpose:** no stream ids or windows of our own on the internet-facing side.
- **Every httpx2 client that talks to a machine needs `mounts=client_mounts()`.** Without it `.client.invalid`
  does not resolve: the machine looks like `[dns]`, and nothing is sent.
- **A unix socket, never a loopback port:** any account on dev1 could take a free port and get the machine key.
  Its path has a limit of 107 characters, so tests use a short folder.
- "Not connected" is raised OUTSIDE the `except` block, so a refused socket is not in the exception chain:
  `unreachable.py` would call it `[agent-down]`.
- **No connection through a link is ever reused**, so the gateway's stale-connection retry never applies: the
  machine may have run the call when only the way back broke, and a second send would run a Shell command twice.
- **No pong deadline on a data connection** (on a slow network the pong waits behind the data). A dead machine is
  found by its silence, on the control link and on each data connection (`ALIVE_S` / `SILENT_S`).
- The proof is a secret like the key: it is static, and whoever links with it gets the next call with the key.
- Over a link the `/health` hostname check proves nothing (the poster answers it), so accept takes the id only.
- The agent waits until its own server listens before it links, else the first call after a start fails.
- `enroll-listen` is the process that holds the links: deploy a change there by restarting
  `remoteos-gateway-enroll`, and the gateway for `client_transport.py`. The links come back by themselves.
- The agent verifies TLS with `truststore`: a new Windows loads a root certificate only when its own check needs one.
