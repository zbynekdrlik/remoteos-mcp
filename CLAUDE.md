# remoteos-mcp — Project Instructions

## Project overview

Python MCP server for remote OS control across Windows, macOS, and Linux machines.
Package: `remoteos-mcp` (forked from dddabtc/winremote-mcp, MIT). GitHub: zbynekdrlik/remoteos-mcp.

## Playbook router

| Topic | Where to look |
|---|---|
| Install / upgrade / redeploy on any machine | `/remoteos-install` skill |
| Per-box updater (rings, schedulers per OS), Windows rollback trap, ProgramData wheelhouse | `.claude/rules/installers.md` (auto-loads on its `paths:`) + README "The box updates itself" |
| Installer code (generated parts incl. the enroll wrappers + `installers/enroll-values.conf`, Linux venv layout + swap/rollback, the sudoers drop-in, the key never in a unit/argv/output, key precedence, macOS preflight/rollback, the fake-box tests) and `SelfUpgrade` | `.claude/rules/installers.md` (auto-loads on its `paths:`) |
| The Home Assistant app (a device with Home Assistant OS): version pin, key, rights, upgrade, the real-container tests | `.claude/rules/installers.md` (auto-loads on its `paths:`) + `homeassistant/remoteos_mcp/DOCS.md` |
| A new Slovnormal shop PC (pokladňa): every step, including RustDesk, old remote access, optimization, screen, notifications and tips, preinstalled apps, OneDrive, Edge shortcuts, taskbar pins, keyboard, background, browser pop-ups, rename, password and automatic sign-in | `/slovnormal-shop-pc` skill (do ALL its steps without being asked) |
| The shop PC scripts (`set-autologon.sh`, `autologon.ps1`, `run-settings.sh`, `settings-lib.ps1`, `optimize.ps1`, `keyboard.ps1`, `background.ps1`, `cleanup.ps1`): the result contract, allowed notification sites, app removal, why taskbar pins are NOT VERIFIED, the fake-cmdlet tests | `.claude/rules/shop-pc-scripts.md` (auto-loads on its `paths:`) |
| The shop PC OneDrive uninstall (`onedrive.ps1`): its limits, what a timed-out call does to the uninstaller, the first snapshot in later runs, links, owners | `.claude/rules/shop-pc-onedrive.md` (auto-loads on its `paths:`) |
| `.mcp.json` setup, restore after clone, add new machine | `/remoteos-mcp-config` skill |
| Linux X11 desktop provider (session detection, xdotool/scrot backends, deploy/test) | `.claude/skills/linux-desktop` |
| One-command onboarding: the README line (`enroll.ps1` / `enroll-linux.sh` / `enroll.sh`), `enroll-listen` + its queue + `enroll-accept` (#101), the older `remoteos-gateway enroll` quick tunnel, `REMOTEOS_ENROLL` in the installers | `.claude/rules/gateway.md` + `.claude/rules/installers.md` + README "One-command onboarding" |
| MCP gateway on dev1 (`remoteos-gateway`, per-consumer tokens, streaming proxy, rollout; #51 key store, `projects.toml`, `sync-configs` + `sync-direct.json`, `machine remove`/`rename` (#109), aliases (#162), `check` watchdog, the `fleet` server, measurement windows, the call counter and the machines `check` skips (#151), the rig lease that refuses calls to a reserved broadcast box (#165) except a paced file copy (#212)) | `.claude/rules/gateway.md` (auto-loads on its `paths:`) + README "MCP gateway (dev1)" |
| Client mode (#226): a machine's own outgoing link (`client_link.py`), `client_listen.py` in `enroll-listen`, the `*.client.invalid` transport | `.claude/rules/gateway.md` + README "Client mode: a machine on any network" |
| Releases: the CI release job, stable/canary resolver (`release_channel.py`), the hold switch, version drift in `check` | `.claude/rules/gateway.md` + README "MCP gateway (dev1)" |
| Script client `remoteos-call` (config resolution, Shell reply parsing, exit codes 125/126, HTTP status hook, the real-stack tests) | `.claude/rules/cli-call.md` (auto-loads on its `paths:`) + README "Scripts: `remoteos-call`" |
| ElementTree on macOS (AX) and Linux (AT-SPI): shared walk and refs, press and text rules, the Qt/Chromium hints, the real Xvfb run; Windows UIA is `.claude/rules/uia.md` | `.claude/rules/accessibility-providers.md` (auto-loads on its `paths:`) + README "UI elements instead of pixels" |
| Screen coordinates: Snapshot frame, scale/origin, image→screen input mapping, Zoom, DisplayInventory, Windows DPI order, Retina | `.claude/rules/coordinates.md` (auto-loads on its `paths:`) + README "Screen coordinates" |
| Marks on custom-drawn apps: OCR word boxes, languages, the element + word merge in AnnotatedSnapshot | `.claude/rules/marks.md` (auto-loads on its `paths:`) + README "Marks on custom-drawn apps" |
| Mouse wheel / Scroll: clicks + direction, Windows SendInput, Quartz wheel2 sign, xdotool 4-7 | `.claude/rules/scroll.md` (auto-loads on its `paths:`) + README "Scroll units" |
| Computer-use actions: triple click, `modifiers`, mouse down/up, `repeat`, HoldKey, CursorPosition, Wait cap, WaitFor (`input_keys.held_keys`, per-OS key tables, macOS flags) | `.claude/rules/input-actions.md` (auto-loads on its `paths:`) + README "Computer-use actions" |
| Typing text / Type: Unicode keystrokes (SendInput `KEYEVENTF_UNICODE`, Quartz Unicode string), delivered count, `method="paste"` | `.claude/rules/typing.md` (auto-loads on its `paths:`) + README "Typing text (Unicode)" |
| Where the server lives (`app.py`, `tools/*`, `__main__.py`, the golden `tools/list`), server start flags (`uvicorn_config`, payload-free `--debug`, stdio stdout), the announced machine identity (`identity.py`: `initialize` instructions + `/health` os/hostname), Shell `cwd`, the Linux Shell session env (`shell_env`, `systemctl --user`), FileUpload, task states | `.claude/rules/server-startup.md` (auto-loads on its `paths:`) |
| Tool failures as MCP errors (`ToolError`, `@reports_errors`, `[task:<id>]`), desktop `diagnose()` preflight (locked / secure desktop / session 0 / macOS permissions) | `.claude/rules/tool-errors.md` (auto-loads on its `paths:`) + README "Tool errors and desktop diagnoses" |
| UI elements: `ElementTree` / `ClickElement` / `TypeElement`, the `uiautomation` worker thread (COM apartment, restart on a hang), refs, the pure walk | `.claude/rules/uia.md` (auto-loads on its `paths:`) + README "UI elements instead of pixels" |
| Starting a child and decoding its output: the PowerShell console trampoline (`powershell_argv`), `run_child` + the timeout tree kill, `decode_output` (per-line OEM fallback), its own console, Ping's OEM read, the Windows system language, the real-PowerShell `tests_windows` job | `.claude/rules/child-output.md` (auto-loads on its `paths:`) + README "Console output on Windows" |
| Security boundaries: caller values into PowerShell (`ps_literal`) / AppleScript, toast text via env, Scrape cap + redirects + private block, FileFetch (https, public redirects, `.fetch.part`, read1), bind guard, OAuth, TOML booleans, pip-audit slices | `.claude/rules/security.md` (auto-loads on its `paths:`) + README "Security" |
| Which MCP server belongs to which project | memory: `reference_mcp_project_mapping.md` |
| SSH credentials for managed machines | memory: `reference_ssh_credentials.md` |

## Always-apply rules

- **Never run ad-hoc `pip install` to upgrade.** Always use the OS-appropriate one-liner installer.
- **Never commit `.mcp.json`** — it contains bearer tokens. Symlink from `~/.claude/mcp-configs/`.
- **Deploy policy:** `python3 airuleset.py push` is not used here; after source changes push to git, then upgrade each target through MCP: the `SelfUpgrade` tool (`remoteos-call <box> SelfUpgrade`). SSH is break-glass only (a first install, a box whose server is down).
- **`install-linux.sh`, `install.ps1` and `uninstall.ps1` are generated:** edit `installers/<name>/`, then run `python3 scripts/build_installers.py`; a test proves the committed files match.
- **A version bump changes two files:** `pyproject.toml` and `homeassistant/remoteos_mcp/config.yaml` (a test compares them).
- **Local tests run in a dedicated venv**, never the user site-packages (on dev1 its fastmcp is broken and `.venv-test` is stale): `python3 -m venv <scratch>/venv && <scratch>/venv/bin/pip install -c constraints.txt -e '.[test,dev]'`, then `<scratch>/venv/bin/pytest` and `ruff check src/ tests/`.
