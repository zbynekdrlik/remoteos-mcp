---
paths:
  - "install-linux.sh"
  - "install.sh"
  - "install.ps1"
  - "uninstall.ps1"
  - "installers/**"
  - "scripts/build_installers.py"
  - "src/remoteos/selfupgrade.py"
  - "tests/test_selfupgrade.py"
  - "src/remoteos/updater.py"
  - "src/remoteos/ro_window.py"
  - "tests/test_ro_window.py"
  - "tests_ro_root/**"
  - "tests/test_updater.py"
  - "tests_windows/test_install_ps1_updater.py"
  - "uninstall-linux.sh"
  - "tests/test_installer_*.py"
  - "tests/installer_harness.py"
  - "tests/linux_installer_harness.py"
  - "tests/fake_linux_tools.py"
  - "tests/fake_pip.py"
  - "tests_windows/test_install_ps1_key.py"
  - "tests_windows/test_install_ps1_wheelhouse.py"
  - "tests_windows/test_install_ps1_upgrade_task.py"
  - "tests_windows/test_install_ps1_enroll.py"
  - "tests_windows/test_uninstall_ps1.py"
  - "homeassistant/**"
  - "src/remoteos/ha_app.py"
  - "tests/test_ha_app.py"
  - "tests_ha_app/**"
---

# One-liner installers (install-linux.sh / install.sh / install.ps1) — gotchas

The live-deploy procedure lives in the `/remoteos-install` skill. This file covers the code.

The full text of this rule is in `.claude/rules-reference/installers.md`, which is not loaded automatically: before you change this area, grep that file for the topic, or take the line number from the index, and read that section there.

## Index of the full text (line number: section)

- 7: Generated parts (#71)
- 17: Admin: the sudoers drop-in (#71, owner decision on #67)
- 33: The Home Assistant app (#162): `homeassistant/remoteos_mcp`
  - 35: A local app, built by the Supervisor from its folder only.
  - 38: The pin is `version` in config.yaml, and it is always pyproject's version: bump both in the bump commit
  - 43: **The key:** `/data/auth_key`, handed over as `REMOTEOS_AUTH_KEY` by `exec` in `run.sh`, as on Linux.
  - 46: **`MARKER`** (`/etc/remoteos-mcp/home-assistant-app`, `src/remoteos/ha_app.py`) makes SelfUpgrade and the updater refuse and adds "app…
  - 48: The rights in config.yaml are pinned by a test: a new one needs a reason there and in DOCS.md.
  - 50: Python's alpine image: no s6-overlay, so the Supervisor's default `init: true` stays.
  - 52: The watchdog and the protection mode are settings of the installed app, not of config.yaml: both are set by hand once after the install.
  - 54: uvicorn raises SIGTERM again after its shutdown: exit code 143, which the Supervisor shows as a failed app.
  - 56: The Supervisor API: `$SUPERVISOR_SOCKET` (since Supervisor 2026.11), no token.
  - 58: `tests_ha_app` runs the real image (Docker, port 8092) and reports the idle memory in the job's summary: 83 MB plus 6 MB in the kernel at…
- 61: SelfUpgrade (#71): `src/remoteos/selfupgrade.py`
- 85: The updater (#65): `src/remoteos/updater.py`
- 114: The key, on every OS (#12, since 0.7.0.dev32)
  - 116: The key is never in a unit, a plist's ProgramArguments, a command line, an argv or the installer's output.
  - 127: **One key precedence:** explicit `REMOTEOS_MCP_AUTH_KEY` (validated: 1-128 `[A-Za-z0-9]`, else refused BEFORE anything changes), else the…
  - 135: The server drops `REMOTEOS_AUTH_KEY` (and `REMOTEOS_OAUTH_CLIENT_SECRET`) from `os.environ` at the start of `cli()`
  - 138: Never `sudo VAR=<secret> bash`:
  - 142: The server side of "the key never in a child's environment" starts at the #12 merge.
  - 146: Never put the key into an argv on the way either.
  - 160: Windows keys come from `RandomNumberGenerator` (rejection sampling, no modulo bias), never `Get-Random` (no CSPRNG; `-Count 32` drew 32…
  - 162: PowerShell: `-cmatch '^[A-Za-z0-9]+\z'`, never `$` (it matches before a trailing newline); compare keys with `-cne` / `-ceq`, never the…
  - 164: Do not spell out a 62-character `[A-Za-z0-9]` set: `block-sensitive-staging.sh` reads it as a secret.
- 169: Linux: the venv layout (camera-box's, #12)
  - 171: **Layout:** `/opt/remoteos-mcp-venv` is what the unit runs.
  - 187: The unit is camera-box's shape
  - 209: **A pending switch** (`/etc/remoteos-mcp/.switch-pending`): written after `arm`, holding the unit's `systemctl show -p InvocationID…
  - 222: Reading what runs polls like the proof (review round 10).
  - 227: PROVEN (`check_running_install`, review round 6)
  - 234: **Order (keep it):** 1. Validate the inputs (`REMOTEOS_MCP_REF` default `main`, empty = `main` as camera-box reads it; MODE / USER /…
  - 329: Unset every name that ever holds the key before using it
  - 333: The script is not sourceable
  - 336: Checks never write the venv:
  - 338: Never rename a venv directory in place to "swap" it
  - 340: `uninstall-linux.sh` removes the link (or directory), the store, the unit, `/etc/remoteos-mcp` and a system-python copy…
- 343: macOS: the system-python install block
- 371: Windows
  - 373: `install.ps1` stays ASCII-only (#12, PR #55).
  - 382: Never truncate or discard pip output (`| Out-Null`): capture it, check `$LASTEXITCODE`, print the whole output on failure.
  - 384: The key is resolved BEFORE step 2: step 2 deletes the old winremote config, and an invalid explicit key must be refused first.
  - 386: One commit per run (#12):
  - 394: Download first, install offline, roll back (#64).
  - 488: **The `shell` CI job** runs `shellcheck install-linux.sh install.sh uninstall*.sh` and the macOS installer tests under the `bash:3.2`…
  - 491: The elevation gate (#57) is the first thing after the banner, before any change
- 547: Enrollment (#26): `REMOTEOS_ENROLL`, `REMOTEOS_ENROLL_SSH_KEY`
- 573: Tests
  - 575: **Linux:** `tests/linux_installer_harness.py` (`linux_box`) + `tests/fake_linux_tools.py`. - The venvs are REAL (`python -m venv…
  - 590: **macOS:** `tests/test_installer_macos_key.py` and the block's `tests/test_installer_preflight_rollback.py` (fake_pip, two site dirs…
  - 593: **Windows:** `tests_windows/test_install_ps1_key.py` loads install.ps1's own functions (AST, `FunctionDefinitionAst`, dot-sourced in a…
  - 598: **Windows ACL tests (#64):** `FileSystemAccessRule` refuses a mask above FullControl (a GENERIC_WRITE ACE cannot be built through it, and…
  - 603: Static checks find the first code line
  - 607: A Linux box too old for `SelfUpgrade` (before dev39) upgrades over MCP too, no SSH.

<!-- rules-split abfef8f6 600ce467 28edfec8 9ce6bc9e b6dd0e19 eca6d7c3 6be86df8 8f4eda62 d26c8511 4740fb8b 0347d265 c2ba360c 31313865 4aca6eed 6a261ce9 b9011b13 8b1a2bca d380e734 0cb9badc 4f802f63 400735c5 6280217a d13ba594 -->

## Newest sections, in full

## Linux: a read-only root (#174)

- `35-window.sh` is the only part that mounts; its contract is camera-box's `ro-window.md`: inside the
  window only file writes, the root's mode is READ back (never mount's exit code), a window that does not
  close starts nothing and names the holders. A new step that writes to `/` calls `open_window` first
  (nothing on a rw root); a new step that starts a unit comes after `close_window` (`enable_now` +
  `start_enabled` for `enable --now`).
- Up to four windows: the build, the switch, a rollback, what follows the proof (one more to enroll).
  Everything from the network is before them: `fetch_wheels` runs `pip wheel` in a throwaway venv in
  `WORK_DIR`, the window's pip is `--no-index --no-deps`.
- **A deleted file that a process still has open or mapped makes `remount,ro` fail**, whoever deleted it.
  So `prune_builds` keeps a build in use (`build_in_use`; on every box, the updater that started the run
  counts too), and a rollback stops the failed new agent before it deletes that agent's build.
- `open_window` looks at the root's mode, not at `WINDOW`: camera-box's window may end inside ours.
- A rollback whose window does not close is owed (`ROLLBACK_OWED`): on_exit tries the close once more and only
  then restarts and proves the old agent. A failed close is no upgrade attempt for the updater's limit of two.
- `RESTARTED` empty = the old agent never stopped: a switch whose window does not close leaves it running.
- `make_work_dir` picks the work directory by free space (120 MB; a run uses 83): a cam's `/tmp` is a 100 MB
  tmpfs, `/var/cache` has 512. `/run` is left out: it is `noexec` there, and nobody tried a venv on it.
- `/run/remoteos-mcp-install.window` marks an open window. A rw root with the mark is a window that a
  SIGKILL or a busy root left open: the next installer run closes it, and so does every updater run, before it
  reads the releases. The mode is read under the install lock, and the updater takes
  that lock for its own window (`ro_window.py`, only for the attempt record), so neither takes the other's
  window for a rw root. A run inside camera-box's own rw window sees a rw root and remounts nothing.
- On such a root SIGPIPE is ignored for the whole run: at its default a lost console would end bash with the
  window open.
- **Tests:** the fake box models the kernel's refusal and reports every write made while the root reads ro
  (`make_root_read_only`, `written_while_ro`). `tests_ro_root/` runs the installer on a real tmpfs root: its
  `run.sh` needs root (CI's `test` job: sudo), so plain `pytest` does not collect it. `mount -o remount`
  merges fstab's options for `/`, which is why run.sh hides the machine's fstab.

## Windows

[… the earlier parts of this section are in the reference file]

- **The `shell` CI job** runs `shellcheck install-linux.sh install.sh uninstall*.sh` and the
  macOS installer tests under the `bash:3.2` container (the command above). Keep all bash
  installers shellcheck-clean (ubuntu-latest's shellcheck).
- **The elevation gate (#57) is the first thing after the banner, before any change**:
  `Get-RemoteOSElevationAction -IsAdmin -Interactive -ExplicitKey -Relaunched` (pure) → proceed |
  relaunch | fail; `Test-RemoteOSInteractiveSession` (no `SSH_CONNECTION`/`SSH_CLIENT`, session
  != 0, and `[Console]::IsInputRedirected` false: the agent's own Shell tool runs in the desktop
  session with stdin NUL, and nobody would click its UAC prompt) feeds it. Static tests pin the
  call, and the exit at the end of the fail and relaunch branches, before the first
  state-changing line of the script's flow (winget / curl.exe / the Python installer count).
  - relaunch = `Invoke-RemoteOSElevatedRelaunch` (the command itself is the pure
    `Get-RemoteOSRelaunchCommand`, run for real in tests_windows): `Start-Process powershell
    -Verb RunAs -PassThru` + `WaitForExit()`, never `-Wait` (5.1's `-Wait` also waits for every
    descendant, and the elevated run leaves the server running). Only `Start-Process` is in the
    try (a refused UAC, or no process object → `$null` → "nothing was changed"). The
    elevated window runs the installer as a CHILD powershell and then `Read-Host`s, because an
    `exit` inside the installer would close the window before the person reads it. The command
    goes over as `-EncodedCommand` (no quoting). An explicit key is never relaunched: the
    elevated process gets a fresh environment, and an argv or a file would expose the key.
  - Elevation does NOT pass the caller's environment: anything the elevated run needs (the
    resolved ref, `REMOTEOS_MCP_RELAUNCHED=1`) is set inside the encoded command. A relaunched
    run that is still not elevated (UAC off for a standard user: RunAs gives the same token, no
    prompt) fails instead of relaunching again; it also does not pause at exit.
  - The gate's inputs are `[Parameter(Mandatory)]` and static tests pin the call-site arguments
    (`-InputRedirected ([Console]::IsInputRedirected)`, `-Relaunched $relaunched`): a dropped
    `[bool]` argument would silently read as `$false` (review round 2 mutants).
  - **Every exit after the gate is `Exit-RemoteOSInstaller -Code <n> -Pause $pauseOnExit`**
    (never a bare `return`: it exits 0, and the relaunch forwarded that as success; never a bare
    `exit`; a static test). Its `Read-Host` is in a try: under `-NonInteractive` it throws, and the
    health loop's catch-all would swallow that and go on.
    `$pauseOnExit` = interactive, no `$PSCommandPath` (piped), not relaunched: `exit` inside
    `irm | iex` closes the person's console, so it waits for Enter first. Tests that bound a
    failure block read it up to its closing brace.
  - After the gate, the scheduled-task and firewall `catch` blocks exit 1: the run is
    elevated, so a failure is real.
  - **The desktop user's profile comes from its SID, never from its name (#167).**
    `Get-RemoteOSProfilePath` = `Get-RemoteOSAccount` (NTAccount -> SID) -> `HKLM:\...\ProfileList\<SID>`
    `ProfileImagePath`, env vars expanded, the folder must exist, else `$null`. Never `C:\Users\<name>`
    (a renamed account or a `.DOMAIN`/`.000` folder misses it) and never the running admin's
    `$env:USERPROFILE` as a fallback: config.json, the start script and `PYTHONUSERBASE` then land in
    the admin's profile while the task runs as the desktop user, and `/health` never answers (a real
    notebook, 10.12.2026). `$env:USERPROFILE` only when the desktop user IS the running user; no
    profile = `[X]`, exit 1, before any change (static order test + real-PowerShell tests with an
    HKCU ProfileList of their own via `-ProfileListRoot`). `uninstall.ps1` does the same with the same
    functions (`installers/install-ps1/05-shared.ps1`, built into both files): its old guess deleted the
    running admin's folder. With nobody at the console it takes the account of the `RemoteOSMCP` task, or stops;
    only the installer still takes the running user then. `tests_windows/test_uninstall_ps1.py` runs it whole.
  - `start-remoteos.bat` sends the server's stderr to `server-start.log`, or to `nul` when a program the old
    server started still holds that file: cmd SKIPS a line whose redirection fails, so the server would never
    start again (#230). A function the health proof calls must also be in the rollback trap's list.
  - `$startDirect` = interactive AND `$env:USERNAME -ieq $desktopUser`. Otherwise (SSH, session
    0, or elevated as ANOTHER account: a standard user typed an admin's password at UAC, so a
    direct start would run as that admin, pass the health check, and hide that the task's user
    may not reach this run's per-user Python; `Test-RemoteOSPythonReachable` refuses such a
    Python, or a missing one this run would install per-user, BEFORE any change): never
    `Start-Process wscript` (it dies with the SSH
    session); `schtasks /End` + `schtasks /Run /TN RemoteOSMCP` under `$ErrorActionPreference =
    "Continue"` (5.1 turns native stderr under `2>&1` into a terminating error with `Stop`), then
    the health loop also requires `Get-RemoteOSListenerSessionId -Port` != 0 (session 0 = exit 1,
    `$null` = keep polling; still `$null` at the end = "the session could not be read", not "did
    not respond").

## Enrollment (#26): `REMOTEOS_ENROLL`, `REMOTEOS_ENROLL_SSH_KEY`

- Unset = none of this runs: no sshd, no POST, no machine-wide Python. Tests pin it per OS.
- **Read and removed from the environment with the other secrets, before the first child.** The URL's
  token is its receiver's only auth, like a key. Judged before anything changes (`enroll_url_ok`,
  `ssh_key_ok`, the PowerShell twins): a public key line with options (`command=`) or a second line
  is refused, and a quote in the URL could rewrite curl's config.
- **After the proof, last, the registration before SSH** (SSH is break-glass; a box dev1 reaches over MCP
  can have it repaired). A failure exits 1 and leaves the proven install up, no rollback.
  Windows: `Exit-RemoteOSEnrollmentFailure`, because `Exit-RemoteOSInstaller` after the stop is
  reserved for the rollback path (a static test). Linux: `enable-only` is refused, nothing would be proven.
- **The POST:** bash: the URL through `curl -K /dev/fd/5`, the body on stdin, so neither is in an argv;
  `-q`, `--proto =https`, a named agent. The box's proxy stays usable. PowerShell: `Invoke-RestMethod`
  in-process with bytes. Three tries. **Only the body `ok` counts:** `curl -f` takes a 3xx as success, and
  a 302 is what Cloudflare Access answers. A lost 200 then a retry fails on the box while dev1 goes on, so
  the message says to check dev1.
- **The UAC relaunch never carries it:** `-ExplicitKey ([bool]$explicitKey -or [bool]$enrollUrl)`, the same
  reason as an explicit key: an argv or a file would expose the token. The command says "as Administrator".
- **Windows Python:** `Install-RemoteOSMachinePython` runs before `Test-RemoteOSPythonReachable`: an
  all-users Python is reachable by the desktop user. `Start-Process -Wait` (the installer leaves no
  descendant), exit 0 or 3010, and `python312.dll` must exist, else `[X]`. `$python` is the full path.
- **`administrators_authorized_keys` is ignored by sshd unless only Administrators and SYSTEM reach it:**
  `icacls /inheritance:r`. No BOM in either key file.
- macOS: no sudo = Remote Login stays off with a `[!]`, the box still enrolls.
- Not proven by CI: the OpenSSH capability, the real Python installers and a fresh Windows box.

## Tests

- **Linux:** `tests/linux_installer_harness.py` (`linux_box`) + `tests/fake_linux_tools.py`.
  - The venvs are REAL (`python -m venv --without-pip`) with a stub `pip` package that runs
    `tests/fake_pip.py` against the venv's own site-packages, so the installer's version and
    import checks run against real files, under its `env -i`.
  - The fake systemd is stateful: `daemon-reload` loads the unit; `start`/`restart` "run" it (the
    version its ExecStart python has, the key from `--auth-key` or the EnvironmentFile);
    `start` on an active unit loads nothing new. The fake curl answers the tarball, `/health`
    and `/mcp` (Bearer from `-H @-`) from that state.
  - Every shim and a logging shim for each common command record their argv (`box.argvs()`):
    that is what the "never in an argv" checks read. `box.snapshot()` (inode + mtime + bytes)
    proves "nothing changed".
  - The same harness runs the pre-dev32 installer (system pip via fake_pip, git ls-remote), so a
    RED test fails for the right reason.
  - Fixture keys look like secrets: append `# airuleset:secret-ok <reason>` to the `git add`
    and the `git commit`.
- **macOS:** `tests/test_installer_macos_key.py` and the block's
  `tests/test_installer_preflight_rollback.py` (fake_pip, two site dirs, signals, a lost
  console). `installer_harness.log_every_command` records argv there.
- **Windows:** `tests_windows/test_install_ps1_key.py` loads install.ps1's own functions (AST,
  `FunctionDefinitionAst`, dot-sourced in a `foreach` statement, not `ForEach-Object`, so they
  land in the script scope) into powershell.exe 5.1, plus one real cmd.exe run of the generated
  `.bat`. Probe them locally with pwsh 7 (`.claude/rules/child-output.md` describes the
  tarball) through a python driver; ACL and cmd stay Windows-only.
- **Windows ACL tests (#64):** `FileSystemAccessRule` refuses a mask above FullControl (a
  GENERIC_WRITE ACE cannot be built through it, and PowerShell refuses the enum cast): build such
  an ACL through SDDL (`SetSecurityDescriptorSddlForm(... + '(A;OICI;GW;;;BU)', 'Access')`).
  Junctions: `New-Item -ItemType Junction` (5.1, no admin); the same tests use `SymbolicLink`
  under pwsh on Linux (`$IsLinux`), so the link cases also run in the local pwsh probe.
- **Static checks find the first code line** (`_find_first_code_line`). It skips `#` and
  `Write-Host` lines, but NOT bash `echo` lines. Keep `pip install … remoteos-mcp` and
  `pip uninstall … remoteos-mcp` out of `echo` text.

- **A Linux box too old for `SelfUpgrade` (before dev39) upgrades over MCP too, no SSH.** The installer refuses to run inside `remoteos-mcp.service`, but a transient unit is outside it: through `Shell`, `sudo -n systemd-run --unit=remoteos-upgrade --collect --setenv=REMOTEOS_MCP_REF=<sha> --setenv=HOME=/root bash -c 'curl -fsSL https://raw.githubusercontent.com/zbynekdrlik/remoteos-mcp/<sha>/install-linux.sh | bash'`, then poll `/health`. Needs the passwordless sudo of `/etc/sudoers.d/90-remoteos-mcp`. Done on strih-pp and stream-pp, dev20 to dev49.
