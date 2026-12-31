# WinRemote MCP Setup

## One-command onboarding

**Add a new computer: run this ONE line on it** (Windows PowerShell; it asks for Administrator itself).
Nothing to copy from dev1, no key, no token:

```powershell
irm https://raw.githubusercontent.com/zbynekdrlik/remoteos-mcp/main/enroll.ps1 | iex
```

It installs the server and registers the computer with dev1. The computer is registered when the line
prints `Enrolled: dev1 received this box's registration`. Safe to run again: an installed box keeps its key.

<details>
<summary>Linux or macOS computer</summary>

Linux:

```bash
curl -fsSL https://raw.githubusercontent.com/zbynekdrlik/remoteos-mcp/main/enroll-linux.sh | sudo bash
```

macOS:

```bash
curl -fsSL https://raw.githubusercontent.com/zbynekdrlik/remoteos-mcp/main/enroll.sh | bash
```

</details>

Details: [How the onboarding works](#how-the-onboarding-works).

One-line installer for [WinRemote MCP](https://github.com/dddabtc/winremote-mcp) on Windows machines, enabling remote control from Claude Code on Linux.

## What it does

Installs and configures WinRemote MCP server on Windows so Claude Code (running on Linux) can:

- Execute PowerShell/CMD commands as the desktop user
- Take screenshots
- Control mouse/keyboard and interact with GUI apps
- Access files, registry, services, and processes

No more SSH quoting hell or headless session limitations.

## What the installer does

The line above downloads and runs the OS's installer (`install.ps1`, `install-linux.sh`, `install.sh`).
On its own an installer does not register the computer with dev1. On Windows, both the enroll line and
the installer need an admin PowerShell, and each makes the same checks before it changes anything. From a
normal window it relaunches itself elevated (one UAC prompt); `REMOTEOS_MCP_REF` and `REMOTEOS_MCP_RING`
(`stable` or `canary`, anything else is refused) go with it. It stops with
`nothing was changed on this box` instead when it runs as a non-admin account over SSH, from a
program with no console input (e.g. an agent's Shell tool), with an explicit
`REMOTEOS_MCP_AUTH_KEY` (it never crosses the elevation), or when even the relaunch is not
elevated (UAC turned off for a standard user): open PowerShell as Administrator (or use an admin
account) and run it again. Over SSH, or elevated as another account, it starts the server through
the scheduled task, in the logged-in desktop user's session (a server started from the SSH
session would die with it). Elevated as another account, Python must be installed for all users:
a per-user Python of that account is refused before anything changes.

It installs ONE commit: `REMOTEOS_MCP_REF` (a branch, tag or commit; default `main`, as on Linux)
is resolved through the GitHub API to a commit sha, and both the code and its `constraints.txt`
come from that sha. The sha is printed and written to
`C:\Users\<user>\.remoteos-mcp\installed-ref.txt`.

**Download first, install offline, roll back (#64).** Before anything on the PC changes, the
installer downloads every wheel the install needs (and builds one for every source archive, the
remoteos archive itself included) into `%ProgramData%\remoteos-mcp\wheelhouse\<sha>`
(about 60 MB; the folder is owned by Administrators, the desktop user may only read it, because an
elevated pip installs from it). A failed download prints `[X] could not download ... -- nothing was changed on
this box` and the running server is untouched. Only then is the server stopped, and the install
runs with `--no-index` from that folder. A failure after the stop (pip, the import check, the
task, the firewall, the start, the health check) reinstalls the previous commit's wheelhouse
(the one `installed-ref.txt` names), restarts the server, proves its health and prints
`[X] ... -- rolled back to <old version>`; the first install with wheelhouses has nothing to go
back to and says so. The health check waits up to 10 minutes for a server whose
process lives and 2 minutes for one that has no process yet (a slow PC needs minutes). When it fails, the installer prints what the server did
before it rolls back: its process, the port, the task, the computer's load and the end of
`~\.remoteos-mcp\server-start.log`, the server's error output since its last start (never the key). After a proven install the current and the previous wheelhouse are kept and
older ones deleted. A re-run of the same commit reuses its wheelhouse (no download). A run KILLED
after the stop (an SSH drop, a crash) is rolled back from outside: the `RemoteOSMCP-Rollback` task
watches the installer, and its result is in `.remoteos-mcp\rollback.log`.

**The box updates itself (#65).** Every installer sets up a daily check (Linux: a systemd timer;
Windows: the `RemoteOSMCP-Updater` task; macOS: a LaunchAgent), which also catches up after the box
was off. `python -m remoteos.updater` reads the ring in `updater.json` (next to `config.json`) and
installs that ring's release through SelfUpgrade when it is newer; the installers prove it and roll
back. `stable` (default) = the newest release at least 14 days old, `canary` = the newest. A release
marked `prerelease` on GitHub is HELD: no box takes it. Nothing is ever downgraded. A release that
fails on a box is tried twice, then left alone until a newer one exists or an installer is run by hand. Set the ring with
`REMOTEOS_MCP_RING=stable|canary` on an installer run; a run without it keeps what the box has.
The log: Windows and macOS `.remoteos-mcp\updater.log`, Linux `journalctl -u remoteos-mcp-updater`.
Camera-box's enable-only cams get no timer: its provisioning updates them.

On Linux the upgrade runs at the lowest CPU and disk priority and takes at most half of one core. A
box that must not be upgraded at some moments (it streams or records) says so with a systemd drop-in
of its own, `/etc/systemd/system/remoteos-mcp-updater.service.d/<name>.conf`, then `systemctl daemon-reload`:

```ini
[Service]
ExecCondition=/usr/local/bin/<command>
```

Exit 0 = go on. Exit 1-254 = this run is skipped, not failed, and the next daily run asks again. The
command must be quick. The installers never touch the drop-in; a `SelfUpgrade` call does not ask it.

That's it. The script will:

1. Check/install Python 3.11+
2. Download remoteos-mcp and its dependencies into the commit's wheelhouse
3. Install remoteos-mcp offline from it
4. Keep the PC's auth key, or generate a random one
5. Create a start script and auto-start scheduled task
6. Open the firewall port
7. Start the server immediately, and roll back if it does not prove itself
8. Print the `claude mcp add` command to run on your Linux machine

On **macOS**, pin a source on the enroll line with `| REMOTEOS_MCP_REF=<full 40-hex commit sha | tag | branch> bash` (default `main`).

On **Linux** (systemd), pin a source on the enroll line with `| sudo REMOTEOS_MCP_REF=<commit sha | tag | branch> bash` (default `main`).
To install a given key, never put it on sudo's command line (`ps` shows it): `read -rs k`,
then `… | REMOTEOS_MCP_AUTH_KEY="$k" sudo --preserve-env=REMOTEOS_MCP_AUTH_KEY bash` (the key
reaches sudo's environment only; nothing is exported to curl or the rest of the shell).

### Where the installers put things (#12)

- **The auth key is never on a command line, in a service file or in the installer's output.**
  The server reads it from `REMOTEOS_AUTH_KEY`:
  - Linux: 0600 `/etc/remoteos-mcp/config.json` and the unit's 0600 `EnvironmentFile`
    `/etc/remoteos-mcp/remoteos-mcp.env`;
  - macOS: the LaunchAgent plist's `EnvironmentVariables` (plist and
    `~/.remoteos-mcp/config.json` mode 600);
  - Windows: `start-remoteos.bat` sets it before starting the server; the `.bat` and
    `config.json` in `C:\Users\<user>\.remoteos-mcp\` are readable by that user, SYSTEM and
    Administrators only.
- **A re-run keeps the key**: an explicit `REMOTEOS_MCP_AUTH_KEY`, else the key the running
  service uses, else `config.json` (Windows: then `remoteos.toml`), else a new one.
- **Linux runs a dedicated venv**, the layout camera-box's provisioning uses too:
  `/opt/remoteos-mcp-venv` (a link that never changes, to `/opt/remoteos-mcp-venvs/current`, which
  an update points at the new build: a root that forgets its writes at a boot, an overlay, must not
  bring back a link to a removed build; `/opt/remoteos-mcp-venvs` itself has to persist) and
  `remoteos-mcp.service` (`User=` the desktop user with `DISPLAY` on a desktop box, headless
  otherwise). A new source is built next to the running one and swapped in; the new install must
  answer `/health` with its version, accept the key and refuse a request without it, or the box
  goes back to the previous proven install (or, with none, is stopped and disabled: an unproven
  agent never stays up). The key goes only to the unit's own process on :8092 (the check needs
  `ss`, from iproute2). An unchanged source changes nothing.
- **Upgrading a Linux box from the old system-python install** moves it to the venv with the
  same key. The old copy in the system python is removed only after the venv has proved itself.
  The old unit showed that key to every local account (`systemctl cat`, `ps`), and the old
  installers printed it: on a box with other local accounts, or whose earlier install output was
  logged, rotate it with `REMOTEOS_MCP_AUTH_KEY` and update the clients. The same holds for a
  migrated mac (the old plist's ProgramArguments) and Windows box (the old `.bat`'s
  `--auth-key`).
- **Admin on Linux and macOS (#71).** The installer keeps `/etc/sudoers.d/90-remoteos-mcp`
  (`<account> ALL=(ALL) NOPASSWD:ALL`, checked by `visudo -cf`, 0440 root) for the service's
  account, so `sudo` in Shell needs no password and a reprovision keeps that. A root unit gets
  none; a refused line stops the run before any change; an identical file is left as it is; the
  uninstallers remove it. macOS's installer runs as the user: with no way to sudo (no terminal
  for the password) it warns and the install stands.
- **Upgrade a box through MCP: the `SelfUpgrade` tool (Tier 3, #71)**, `remoteos-call <box>
  SelfUpgrade --json '{"ref": "<sha, tag or branch>"}'` (no ref = main). It starts the OS's
  installer detached from the server and returns at once with the log path; the installer proves
  the new version or rolls back. Poll `/health` for the version. Linux: `sudo -n systemd-run`
  (a root unit: no sudo), log in `/var/log/remoteos-mcp-upgrade-<ts>.log`, read with sudo.
  Windows: the elevated task `RemoteOSMCP-Upgrade`, log `upgrade.log` next to `config.json`, ref in
  `upgrade-ref.txt` beside it. macOS: `launchctl submit`, log in `~/.remoteos-mcp/`.
  A box installed before 0.7.0.dev39 has neither the drop-in nor the task: its first upgrade to
  this version needs the installer once more.
- **A box with a read-only root (#174)** (`/` mounted `ro`: a camera-box cam, a media box) is installed and
  upgraded like any other. The installer downloads everything first, makes the root writable only while it
  changes files, puts it back to read-only, checks that, and only then restarts the agent. A root that does
  not go back fails the run and names the processes that hold it. No package is installed there: a missing
  one (python3-venv, a desktop tool) is named before anything changes. SelfUpgrade's log is in `/run` when
  `/var/log` is on that root. `uninstall-linux.sh` refuses such a box and says what to run first.
- **SSH is break-glass:** for a first install, or a box whose server is down. Never run an
  installer through the agent's own Shell: on Linux that run is inside `remoteos-mcp.service`,
  whose restart would kill it, so it is refused.

### A Home Assistant device (#162)

Home Assistant OS has no systemd service to write and no writable system, so the Linux installer cannot
run there. `homeassistant/remoteos_mcp` is a local Home Assistant app (add-on) instead: the Supervisor
builds it on the device, starts it at boot and restarts it through its watchdog.

- **Full control:** it needs protection mode OFF, for Docker. Access to this machine is root on the device.
- **The version** on the app's page is the remoteos release in the image. `SelfUpgrade` and the daily
  updater refuse there. To upgrade, replace the folder in `/addons` with the new release's, then
  `ha store reload` and `ha apps update local_remoteos_mcp`.
- **The key** is made at the first start, in the app's private data folder, and stays across updates.

Install, rights, the key and the upgrade, step by step: [DOCS.md](homeassistant/remoteos_mcp/DOCS.md).
`remoteos-gateway check` reports the device like any box that falls behind `stable`: nothing upgrades it
by itself.

## Connect from Claude Code

After install, the script prints a command like:

```bash
claude mcp add --transport http win-mypc \
  http://192.168.1.100:8092/mcp \
  --header "Authorization: Bearer <the auth key>"
```

The key itself is not printed. Read it on the machine: `Get-Content $HOME\.remoteos-mcp\config.json`
(Windows), `cat ~/.remoteos-mcp/config.json` (macOS), `sudo cat /etc/remoteos-mcp/config.json`
(Linux). Run the command with it on your Linux machine, restart Claude Code, and you're connected.

**The server names its machine at connect (#59).** The name you give it (`win-mypc`) is only a
label and can go stale (a box reinstalled from Windows to Ubuntu keeps it). The MCP
`initialize` result's `instructions` say which machine it really is and what Shell runs, e.g.
`Remote OS MCP Server on stream-snv — Ubuntu 24.04.3 LTS, x86_64. The Shell tool runs /bin/bash -c.`
(Windows: `Windows 11 (build 10.0.26100)`, a Server `Windows Server (build …)`, and
`PowerShell (powershell -NoProfile -Command, …)`; macOS: `macOS 15.1` and `/bin/zsh -c`).
`/health` carries the same `os` and `hostname` next to `status` and `version`:
`{"status":"ok","version":"…","os":"Ubuntu 24.04.3 LTS","hostname":"stream-snv"}`. `/health`
needs no key, so whoever can reach the port sees the hostname and OS.

## Restrict access per project

To limit which Claude session controls which Windows machine, use project-scoped config.

Create `.mcp.json` in your project directory:

```json
{
  "mcpServers": {
    "win-strih": {
      "type": "http",
      "url": "http://192.168.1.10:8092/mcp",
      "headers": {
        "Authorization": "Bearer YOUR_KEY"
      }
    }
  }
}
```

Claude Code only loads MCP servers from the current project's `.mcp.json`, so different projects = different Windows machines.

## Computer-use actions

| Action | Call |
|---|---|
| Triple click | `Click(x, y, action="triple")` |
| Click or scroll with modifiers | `Click(x, y, modifiers="ctrl+shift")`, `Scroll(3, "up", modifiers="ctrl")` |
| Press and release a button apart | `Click(x, y, action="down")`, `Move(...)`, `Click(x, y, action="up")` |
| Repeat a key | `Shortcut("down", repeat=5)` (1..100) |
| Hold keys | `HoldKey("shift+w", seconds=2)` (capped at 30 s) |
| Read the cursor | `CursorPosition(monitor=0, max_width=1280)`: image pixels of that frame and screen coordinates |
| Pause | `Wait(seconds)`: capped at 300 s, takes no desktop lock |
| Wait for the screen | `WaitFor(text="Saved", timeout=30)` or `WaitFor(window="Notepad")` |

Modifier keys and HoldKey keys are always released, also when the action fails. A button pressed
with `action="down"` stays down until its `action="up"`.

`WaitFor` checks every 0.5 s without the desktop lock, so other tools keep working. It replies
with what matched and where: the monitor and the OCR line for `text`, the window's rectangle in
image pixels for `window`. Not found within `timeout` (0..300 s) is an error.

## UI elements instead of pixels

`ElementTree` lists a window's real controls from the OS accessibility tree (UI Automation on
Windows, AX on macOS, AT-SPI on Linux X11), so buttons and fields are named, not guessed from a
screenshot:

```
ElementTree(window="", monitor=0, max_width=1280)

  [4822.1] Edit "Search" enabled (300x24 at 40,12)
  [4822.2] Button "Save" enabled (80x24 at 350,12)
  [4822.3] Button "Delete" disabled (80x24 at 440,12)
```

- `window` is part of a title, matched as `FocusWindow` does; empty = the foreground window.
- Bounds are image pixels of the Snapshot frame `(monitor, max_width)`. Only interactive, visible
  elements are listed, at most 300, and the reply says when the list is incomplete.
- `ClickElement(ref)` uses the element's own action (Invoke, AXPress, AT-SPI's click or press), which
  needs no mouse. Without one, it clicks the element's centre, and refuses when anything else is on
  top of it there (on Linux: when its window is not the active one).
- `TypeElement(ref, text)` sets the element's value (Value, AXValue, EditableText), **replacing** what
  was there. An element with no settable value gets the focus and `text` is typed at its caret. The
  reply says which it was.
- A ref belongs to the latest tree. A ref of an older tree, or an element that is gone, is an
  error asking for a new `ElementTree`, never an action somewhere else. `AnnotatedSnapshot` starts
  a new tree too. `Snapshot` does not end refs, unless the window stops answering: on Windows any
  UI Automation timeout ends them.
- An app that blocks the call (a modal dialog opened by the button) ends in an error saying the
  action may have happened. Look before repeating it.

**macOS** needs the Accessibility permission for the server's Python binary (`AXIsProcessTrusted`,
a separate check from posting events, in the same System Settings pane). Without it these tools
fail with what to allow, the server says so at start, and `AnnotatedSnapshot` reports it next to
its image.

**Linux** coverage depends on the app. GTK shows its controls. Qt and Chromium/Electron may show
none until asked, and then the reply carries a hint:

- Qt: start it with `QT_LINUX_ACCESSIBILITY_ALWAYS_ON=1`.
- Chromium, Chrome, Electron: start it with `ACCESSIBILITY_ENABLED=1` in the environment **and**
  `--force-renderer-accessibility`. The flag alone leaves it off the accessibility bus.

**Wayland is not supported.** Every tool that needs the screen or input fails there with one message
saying why (LockScreen and Notification still work): the tools drive X11 (`xdotool`, `scrot`, `wmctrl`, `xclip`) and there is no portal or `ydotool` backend. Log in
to an X11 session ("Ubuntu on Xorg", or `WaylandEnable=false` in `/etc/gdm3/custom.conf`).

## Marks on custom-drawn apps (AnnotatedSnapshot)

Ableton, Resolume and other JUCE-style apps draw their own controls, so accessibility sees almost
nothing there. `AnnotatedSnapshot` adds what OCR reads, as one numbered list on the image:

```
**Marks:** 3 (1 elements, 2 OCR)
  [1] element Button "Save" ref 4822.2 at (390,24)
  [2] ocr text "Sample bank" at (115,210)
  [3] ocr text "Prehrať" at (496,342)
```

- A point is an image pixel, so `Click(115, 210)` hits mark 2 as it is. Elements are red, OCR blue.
- An element wins: a word with more than half of its area on an element adds no mark. Close words
  on a line are one mark. Numbers run top-left to bottom-right, so a screen keeps its numbers.
- `max_elements` (1-300, default 300) bounds the marks. Elements go in first, and the reply says
  how many were left out.
- An element's `ref` works with `ClickElement` and `TypeElement`. It starts a new ref tree, so it
  ends the refs of an earlier `ElementTree`.
- OCR runs on the full capture, not the image shrunk to `max_width`, and adds seconds to the call.
  If it fails, the reply says why and keeps the image and the elements.
- It finds text, not unlabelled icons.

OCR reads Slovak and English by default (`lang="slk+eng"`, for the `OCR` tool too). A language that
is not installed is left out, and the reply says so:

- **Linux:** Tesseract, with `tesseract-ocr-slk` from the installer.
- **Windows:** pytesseract if installed, else the Windows engine, which reads one language at a
  time: the first of Slovak, English that is installed. A language comes from the Windows language
  settings (its optical character recognition part), else the user profile's languages are used.
- **macOS:** word boxes need pytesseract. The Shortcuts fallback gives text only, so without
  pytesseract `AnnotatedSnapshot` has no OCR marks and says so.

## Screen coordinates (Snapshot → Click)

Snapshot and AnnotatedSnapshot shrink the screenshot to `max_width` (default 1280 px). The
input tools use the **same pixels as that image**, so a point read off the screenshot can be
passed straight to Click / Move / Scroll / Type.

- **The text starts with the coordinate contract**, for example:

  ```
  **Coordinates:** Image 1280x800 = screen 2560x1600 at origin (0,0), scale 2.000; input tools take IMAGE pixels of this frame (monitor=0, max_width=1280)
  ```

  All window rects and element centers in the text are in image pixels too.
- **The server maps every point back to the screen:** `screen = origin + round(image × scale)`,
  clamped to the captured area. The mapping is stateless: it is recomputed from `monitor` +
  `max_width` at click time. If you used a non-default `monitor` / `max_width` for the
  Snapshot, pass the same values to the input tool. The tool's reply shows the mapping:
  `[image (640,400) → screen (1280,800); scale 2.000]`.
- **`coords="screen"`** passes raw OS coordinates through unchanged. Those are physical pixels
  on Windows and Linux, and points on macOS.
- **`monitor=0`** means different things per OS:
  - Windows: the whole virtual screen. Its origin is negative when a monitor sits left of
    or above the primary.
  - Linux: the X root, all heads, sized by `xrandr --current`. Needs `x11-xserver-utils`; the
    installer adds it.
  - macOS: the main display.

  `monitor=N` is one display: `EnumDisplayMonitors` on Windows, `xrandr --listmonitors`
  on Linux, `screencapture -D N` on macOS.
- **Windows runs per-monitor-v2 DPI aware**, set before pyautogui loads. That way screenshots,
  window rects and the cursor all use physical pixels. The startup log prints
  `Windows DPI awareness: …`.
- **OCR and ScreenRecord regions are still in screen coordinates.**
- **`Zoom(x, y, width, height)` reads small text.** The rectangle is in pixels of the Snapshot
  image (same `monitor` / `max_width`), or raw OS coordinates with `coords="screen"`. It is cut
  to the frame, captured at native resolution and downscaled only above `max_width`.
  - Zoom is **view only**: input tools never take pixels of the zoomed image. The reply gives
    the region's screen origin and scale:

    ```
    **Coordinates:** Zoom image 640x400 = screen 640x400 at origin (200,100), scale 1.000; view only: ...
    ```

    To click a point of the zoom, pass `origin + round(image × scale)` with `coords="screen"`.
  - `max_width` also limits the reply: use `max_width=0` with `coords="screen"` for a native
    capture wider than 1280 px.
- **`DisplayInventory()` says what each `monitor` value is on this machine:** what `monitor=0`
  covers, then per display its `monitor=N` index, name, bounds, origin, scale and the primary
  flag. Scale is Windows effective DPI / 96 and macOS pixels per point. It is `n/a` on X11, which
  has no per-monitor scale, and on Windows when `GetDpiForMonitor` gives no answer.

## Scroll units

`Scroll(amount=3, direction="down")` turns the mouse wheel 3 **clicks** (notches), with the
same unit on every OS. `direction` is `up` / `down` / `left` / `right`, and `amount` is
clamped to 1..100.

- **Windows:** one `SendInput` wheel event of `clicks × 120`. Vertical uses
  `MOUSEEVENTF_WHEEL`, horizontal uses `MOUSEEVENTF_HWHEEL`.
- **macOS:** Quartz line events, one line per click, in events of at most 10 lines.
- **Linux:** xdotool wheel buttons 4/5/6/7, once per click.
- **Legacy calls still work:** a signed `amount` (positive = up/right, negative = down/left)
  with `horizontal=true` for left/right. An explicit `direction` wins over both.

## Typing text (Unicode)

`Type("Žltý kôň ďakuje – €")` types any Unicode text exactly, whatever the keyboard layout:
diacritics, symbols and emoji. `\n` (also `\r\n`) presses Enter and `\t` presses Tab.

- **Windows:** `SendInput` Unicode packets (`KEYEVENTF_UNICODE`), one down/up per UTF-16
  code unit, so emoji go as surrogate pairs.
- **macOS:** Quartz keyboard events that carry the text, at most 20 UTF-16 units per event.
  The process needs the Accessibility permission (System Settings › Privacy & Security).
- **Linux:** `xdotool type`.
- **The reply counts what was handed to the OS.** `Typed N chars` means N characters were
  handed over.
  - **Windows:** if `SendInput` refuses input part-way (a locked or disconnected session),
    the reply is an error that says how many got through.
  - **macOS:** refuses up front, when the process may not post keyboard events. Nothing is
    then clicked, typed or pasted.
  - **Windows and macOS:** a locked screen is refused before anything is typed (see
    [Tool errors](#tool-errors-and-desktop-diagnoses)). On Linux X11, typed input reaches
    the screen locker.
- **`method="paste"` (opt-in):** for an app that ignores typed keystrokes.
  - It saves the clipboard text, pastes with Ctrl+V (Command+V on macOS), then restores the
    clipboard.
  - Only text can be restored. When the clipboard held none, the reply says so.
  - The reply means the paste keys were pressed; it does not confirm the app took the text. Structured content goes out next to the text, so a reply is twice its output on the
wire: the 256 MiB reply limit means about 128 MiB of output.
  - Not for secrets: clipboard history and sync keep a copy.

## Tool errors and desktop diagnoses

A tool that fails returns an MCP **error result** (`isError: true`), never a successful
reply with error text in it. The client shows it as a tool error. The text says what is
wrong, and for a tool call it keeps the task id, e.g.
`[task:1a2b3c4d5e6f] Shell error: working directory not found: C:\no such dir`.

Before a desktop tool touches the screen, it checks that the desktop can be used:

- **Screen tools** (Snapshot, AnnotatedSnapshot, Zoom, OCR, ScreenRecord) and **input tools**
  (Click, Move, Type, Scroll, Shortcut, HoldKey, MinimizeAll).
- **Windows:**
  - the server runs in session 0: start it with `schtasks /Run /TN RemoteOSMCP`;
  - the server runs in a non-interactive window station;
  - the session is disconnected: run **ReconnectSession**. It attaches the server's own
    session to the console, then checks it worked. The screen and input tools refuse a
    disconnected session instead of moving it, because a reconnect puts the user's desktop
    on the machine's physical screen;
  - the screen is locked, or a secure desktop (UAC prompt, Ctrl+Alt+Del) is showing.
- **macOS:** no GUI session, the session is not on the screen (fast user switching), or the
  screen is locked. Also a missing permission: **Screen Recording** for the screen tools,
  **Accessibility** for the input tools. The message names the Python binary to allow.
- **Linux:** no X11 session. The headless stub text itself is unchanged, and
  Snapshot, ScreenRecord and OCR now return the bare stub instead of `<Tool> error: <stub>`.
  A locked X11 screen is not refused: the screenshot shows the locker, and typed input
  reaches it.
- `Snapshot(use_vision=False)` captures nothing, so it needs only the user's desktop, locked
  or not. Its window list works on a disconnected or locked session too. It is refused only
  in these cases: session 0, a non-interactive window station, no macOS GUI session, a macOS
  session that is not on the screen, or no X11 session.
- **It never refuses a working desktop.** A check that cannot run (an older OS, a missing
  API, a probe error) counts as "usable", and the tool goes ahead.

**Console output on Windows.** The output of PowerShell comes back as exact Unicode on every
Windows code page: `Žltý kôň ďakuje – €` stays exactly that, error text (`Write-Error`) and
parse errors included. This covers Shell, the service, task and EventLog helpers, app launch,
notifications and Windows OCR. On macOS and Linux, output is read in the locale's encoding
(UTF-8 on the fleet).

- Each command runs in its own hidden console. So a `chcp` inside one Shell command cannot
  change how later replies are decoded.
- That console is switched to UTF-8 BEFORE PowerShell starts, by a small `python.exe` launcher
  from the server's own Python folder. Your command reaches PowerShell unchanged: no code is
  added to it, so error messages, exit codes, `param(...)` at the start of a script, and
  Constrained Language Mode behave exactly as in plain PowerShell.
- Programs started from the command share that console, so a program that writes through the
  console (`cmd /c echo Žltý kôň`) is exact too.
- Text that PowerShell pipes INTO a native program (`"čaká" | findstr "."`) uses Windows
  PowerShell's default, ASCII: each non-ASCII character arrives as `?`.
- A line that is not UTF-8 is read on its own in the system's OEM code page, so it is exact
  only for the characters that page holds. Example: a native program that writes the OEM page
  whatever the console's page is.
- Such a native program's output loses its non-ASCII text when PowerShell itself captures it,
  in a pipeline, an assignment or `| Out-String`. PowerShell decodes it as UTF-8 then.
- The UTF-8 page also applies to programs started from the command. For example, cmd.exe reads
  a `.bat` file in the console's code page, which is UTF-8.
- A command that times out is stopped together with the processes it started (its process
  tree on Windows, its process group elsewhere; best effort).
- A command never reads the server's own input: its stdin is empty.
- The launcher takes about 700 characters, plus the working directory, of Windows'
  32 767-character command line, so the longest possible command is that much shorter than
  before.
- If PowerShell cannot be started at all, the tool reports an error, never a command result.
- Ping runs without PowerShell and is read in the OEM code page. `tscon` also runs without
  PowerShell; it is read UTF-8 first, and a line that is not UTF-8 in the OEM code page.
- Real Windows PowerShell 5.1 checks in CI (`tests_windows`, an en-US runner whose OEM code
  page is 437): exact output, `cmd /c echo`, `Write-Error` text, exit codes, `param(...)`, a parse
  error, and that a timed-out PowerShell is gone. The other points above are verified on the
  fleet only.

**Shell on Linux: the user's session.** The Linux service is a systemd system unit, which has no
login-session environment. A Shell command still gets the session of the user the service runs
as, so `systemctl --user`, `journalctl --user` and GUI programs work through MCP (no SSH needed):

- `XDG_RUNTIME_DIR`, when `/run/user/<uid>` exists (any login or linger);
- `DBUS_SESSION_BUS_ADDRESS`, when its `bus` socket exists too;
- `DISPLAY` and `XAUTHORITY` of that same user's graphical session (the one found when the
  service started) when its X socket exists, plus `WAYLAND_DISPLAY` in a Wayland session. The
  service starts at boot, so after a reboot a login that came later is picked up only when the
  service restarts.

A variable the service already has with a value is never changed; an empty one is filled in. A
service running as root gets none of them: it never borrows another user's session. (One known
exception, older than this feature: a Shell call made at the very moment an AnnotatedSnapshot
sets up its accessibility connection can copy that session's variables.)

Start a GUI program detached, so it outlives the Shell call: `setsid -f obs >/dev/null 2>&1`, or
`systemd-run --user obs`. A plain `obs &` keeps the call's output open: the call waits until its
timeout and is then stopped together with everything it started, the program included.

With `DISPLAY` set, a command that would prompt (an `ssh` host-key question or passphrase,
`sudo -A`) may open a dialog on the screen (`ssh-askpass`) and wait there until the timeout,
instead of failing at once. Run such commands non-interactively: `ssh -o BatchMode=yes`, or
`SSH_ASKPASS_REQUIRE=never` before the command. The session bus can do the same: a program that
asks a locked keyring for a secret (git's credential helper, `secret-tool`) makes the keyring
show its unlock dialog on the screen. Run it with `env -u DBUS_SESSION_BUS_ADDRESS`, or with a
short `timeout`.

**Shell's `timeout` (#125).** The default is 120 s, and the server sets no upper limit: pass what
the command really needs (an installer, a driver query, a batch of firewall rules). A command that
outlives its timeout is stopped part-way (with everything it started) and the rest of it never
runs, so a change that is not idempotent stays half done; work it had already handed to a service
(an `msiexec` install) or a detached process may go on. The error says so ("Command timed out
after Ns and was stopped: … Pass a larger timeout …"). A gateway or client in between can end a
call earlier (the dev1 gateway after about an hour): start such work as a
[run-once job](#long-jobs-taskcreate-now) instead. The default also bounds how long a stuck call (a prompt, a plain `prog &`) holds one of the
3 Shell slots a machine runs at once.

### Long jobs: TaskCreate NOW

`TaskCreate(name="driver", command="…", schedule="NOW")` runs a command once, at once, outside the server
(#127), and answers with an id. An installer that restarts the agent, or an upgrade of the agent, does not
end it. `GetTaskStatus("run-1a2b3c4d")` then gives:

- `status`: `running`, `finished`, or `lost` (the process is gone without an exit code: killed, or the
  machine restarted);
- `exit_code`, `started_at`, `ended_at` (UTC);
- `output`: the last 20,000 bytes of stdout and stderr together, also while it runs. `output_truncated`
  says there is more, `output_file` is the whole file.

CancelTask does not know these jobs; stop one with KillProcess. The command runs in the same shell, as the
same user and with the same environment as Shell. Windows uses a scheduled task (deleted when the job ends;
BelowNormal priority, like Shell), Linux a transient systemd unit `remoteos-run-…`, macOS a job submitted to
launchd. A machine without systemd (the Home Assistant app) answers with an error that says what to do
instead. An error from TaskCreate means nothing ran.

A job's folder, `~/.remoteos-mcp/jobs/run-…`, is readable by its owner only, because output can hold secrets.
Jobs that ended more than 7 days ago are deleted when the next one starts.

## How the onboarding works

The line from [One-command onboarding](#one-command-onboarding) runs the normal installer with dev1's permanent enrollment endpoint
(`https://enroll-dev1.newlevel.media/enroll/`) and dev1's public SSH key baked in. On top of a normal
install it:

- installs Python 3.12 for all users when the box has none (Windows);
- enables the OpenSSH server with dev1's public key (break-glass). On Windows the key goes to
  `administrators_authorized_keys` for an administrator, else to the user's `authorized_keys`; on macOS a
  run with no sudo leaves Remote Login off with a `[!]` line;
- posts hostname, addresses, port, version, OS and the agent key to the endpoint;
- when the install fails, posts the tail of its log too, so the failure is readable on dev1
  (`remoteos-gateway enroll-log`) with nobody typing anything on the box.

**Nothing is exposed until dev1 accepts it.** The URL is public, so anyone can post: a registration only
waits in a queue (0600 files on dev1, deleted after 24 h), and `remoteos-gateway check` puts ONE item
"Nový počítač čaká na prijatie" into the owner's footer U while one waits. Accept it with the name and
the projects the owner gave:

```bash
remoteos-gateway enroll-list                      # what waits (never a key)
remoteos-gateway enroll-accept predaj3 --name win-predaj3 --org slovnormal --projects pos
remoteos-gateway enroll-reject <id>               # junk or an unknown box: deleted with its key
remoteos-gateway enroll-reject --source <ip>      # everything one address posted (or --all)
remoteos-gateway enroll-log [<id>]                # install logs boxes posted
```

`enroll-accept <id|hostname>` (the hostname when only one registration has it) first asks the box's public
`/health` on each posted PRIVATE address (tailscale / LAN only, never a public or loopback one) whether it is
the host that posted; only then sends the key in one `initialize`, then stores it, adds the machine to the
projects in `projects.toml`, runs `sync-configs` and `check`, exactly as `enroll` does. `--url` names the
machine's `/mcp` url when the posted addresses cannot be reached from dev1 (a box behind a site's NAT), and
`--replace` overwrites a machine already in the key store. A failed accept leaves the registration queued.

The endpoint (`remoteos-gateway enroll-listen`, unit `deploy/remoteos-gateway-enroll.service`) binds
127.0.0.1:8817 only; dev1's named cloudflared tunnel publishes it. It takes `POST /enroll/` (the
registration, at most 16 KiB, validated), `POST /enroll/log` (at most 256 KiB) and `GET /healthz`, limits
each address (Cloudflare's `CF-Connecting-IP`; an IPv6 /64 counts as one) to 10 posts per 10 minutes and
everyone to 120 (registrations and logs on separate budgets), and keeps at most 50 registrations, 5 per
address. It never logs a key or a body. A registration expires after 24 h (`check`'s 10-minute timer prunes
the queue); `enroll-log` prints control characters as `?`. Compare the source address in `enroll-list`
before accepting by hostname.

The endpoint and the key live in `installers/enroll-values.conf`; `python3 scripts/build_installers.py`
bakes them into `enroll.ps1`, `enroll-linux.sh` and `enroll.sh`.

### Client mode: a machine on any network (#226)

Normally the gateway dials the machine, so dev1 needs a route to it. A machine that was enrolled with the
README line also opens its OWN outgoing connection to dev1 (`wss://enroll-dev1.newlevel.media`) and keeps it.
So it can be accepted and used from a guest Wi-Fi, a hotspot or a hotel, with no VPN on it.

- `enroll-list` shows `client link: connected`. `enroll-accept <id>` tries the posted addresses first, then the
  link. It needs the id, not the hostname: anyone can post a hostname, so compare the source address first. A machine accepted through the link has the address `http://<id>.client.invalid/mcp` in the key store.
- Everything else is the same: its name, the projects' tokens, `check`, the logs. While it is not connected,
  a call answers `[offline]`.
- The link alone gives no access: every call still carries the machine key. The agent proves with a value
  derived from its key that the link is its own, and joins it only with its own server on that machine.
- The setting is one line in `client-url`, next to the agent's `config.json` (Windows and macOS:
  `~/.remoteos-mcp/`, Linux: `/etc/remoteos-mcp/`). Only an enrolling install writes it and an update keeps
  it. To add client mode to an installed machine, run the README line on it again. To turn it off, delete the
  file and restart the agent.
- A machine with an ordinary address in the key store is told that its link is not needed. To move it to
  client mode, run the README line on it, then `enroll-accept <id> --replace --url http://<id>.client.invalid/mcp`.

### The per-enrollment command (`remoteos-gateway enroll`, #26)

The older flow still works when dev1's operator is at the box: one command on dev1, one on the box.

```bash
remoteos-gateway enroll win-new-pc --org nlmedia --projects songplayer,camera-box
```

It opens a one-time public URL (a Cloudflare quick tunnel to airuleset's one-shot `secret request`
endpoint: dev1 needs `cloudflared` and tailscale), prints the command for each OS (on Windows, run it in
PowerShell as Administrator: the one-time URL does not cross a UAC prompt), waits up to an hour, and
finishes like `enroll-accept`. `--org` (`nlmedia` / `slovnormal`) is required; a project already holding
machines of the other company is refused before the box is touched (see "One company per project" below).
If a step on dev1 fails, the registration stays in the vault for an hour and `enroll` prints the command
that retries it. The public drop lane cannot be used, because Cloudflare Access answers a box with no login
with a 302.

The key never reaches a screen, an argv, a log or a ticket, in either flow. Without `REMOTEOS_ENROLL` an
install does none of this.

## MCP gateway (dev1)

The machines are reachable only from boxes with a LAN route to them. `remoteos-gateway`
runs on dev1, which has that route, and lets a **remote fleet consumer** reach a machine's
MCP. Example consumer: `david3@subdev` → `win-shop1-pokladna`. The machine key never
leaves dev1.

- **Listens on dev1's tailscale address only:** `100.104.8.125:8796`. It refuses
  `0.0.0.0` / `::`.
- **One URL per machine:** `http://100.104.8.125:8796/<machine>/mcp`. The machine name is
  its name in the key store, `~/.config/remoteos-gateway/machines.json` (#51).
- **Per-consumer tokens, registered by hash only.** The gateway checks the consumer's
  `Authorization: Bearer <token>`. It then forwards the request with the machine's own key,
  read from the key store (never copied). The consumer token is never forwarded.
- **Every project of the owner goes through it too (#51):** each project's `.mcp.json` is
  GENERATED from one manifest, so a machine key lives in ONE place. See
  [Every project through the gateway](#every-project-through-the-gateway-51).
- **Transparent streaming proxy.** JSON and SSE responses stream back unchanged, including
  `Mcp-Session-Id`.

| Answer | Meaning |
|---|---|
| 401 | missing token, or its sha256 is not registered |
| 403 | consumer known, but not allowed that machine |
| 404 | machine not exposed (or unknown path) |
| 503 + JSON-RPC `-32000` | the machine is down / unreachable, or missing from the master config |
| 200 + a tool error `Refused, the tool did not run: ...` | another project has reserved this broadcast box, see [The rig lease](#the-rig-lease-165) |

When the machine cannot be reached, the 503 text names why (#158):
`Machine '<name>' is unreachable through the gateway (<error class>) [<tag>]: <words>`.

| Tag | Meaning |
|---|---|
| `[offline]` | the host gives no answer (connect timeout, no route to it): switched off, asleep or off the network. A firewall that drops the port looks the same. Adds `; last answered <time>` when `check` has seen it answer. |
| `[agent-down]` | the host refuses the connection: it is up, but its MCP agent does not listen |
| `[dns]` | the machine's host name does not resolve |
| `[no-reply]` | any other error before the machine answered |

### Run it

Install into a **dedicated venv** with the pinned `constraints.txt`. Never install into the
user's shared site-packages: that would move `fastmcp` / `mcp` for every other tool of that
account.

```bash
python3 -m venv ~/.local/share/remoteos-gateway/venv
~/.local/share/remoteos-gateway/venv/bin/pip install \
  -c https://raw.githubusercontent.com/zbynekdrlik/remoteos-mcp/main/constraints.txt \
  "git+https://github.com/zbynekdrlik/remoteos-mcp.git@main"
ln -sf ~/.local/share/remoteos-gateway/venv/bin/remoteos-gateway ~/.local/bin/remoteos-gateway
cp deploy/remoteos-gateway.service ~/.config/systemd/user/
systemctl --user daemon-reload && systemctl --user enable --now remoteos-gateway
loginctl enable-linger "$USER"
curl -s http://100.104.8.125:8796/healthz      # {"status":"ok","version":"..."}
```

To upgrade, re-run the `pip install` line with `--force-reinstall` added. pip does not
re-fetch a git URL whose version is already installed. When `deploy/remoteos-gateway.service` changed
(it did in 0.7.0.dev75, for the [call counter](#measurement-windows-and-the-call-counter-151)), copy it
and run `systemctl --user daemon-reload`, as above. Then run
`systemctl --user restart remoteos-gateway` and check that `/healthz` shows the new version.

### Add a consumer

1. **The consumer**, on its own box, generates a random token and keeps it `0600` in its
   home. It sends **only the sha256** of the token (through a ticket).
   - The hash is over the exact token bytes, with no trailing newline:

     ```bash
     umask 077; python3 -c 'import secrets; print(secrets.token_urlsafe(32), end="")' > ~/.remoteos-gateway.token
     sha256sum < ~/.remoteos-gateway.token        # 64 hex chars — this is what you send
     ```

2. **On dev1**, register it and grant a machine. `consumer add` refuses anything that is not
   64 hex characters, so a raw token can never be registered by mistake.

   ```bash
   remoteos-gateway consumer add david3@subdev --sha256 <64-hex>
   remoteos-gateway expose win-shop1-pokladna          # once per machine
   remoteos-gateway allow david3@subdev win-shop1-pokladna
   ```

3. **The consumer's** `.mcp.json`:

   ```json
   "win-shop1-pokladna": {"type": "http",
     "url": "http://100.104.8.125:8796/win-shop1-pokladna/mcp",
     "headers": {"Authorization": "Bearer <its own token>"}}
   ```

### Revoke, inspect

```bash
remoteos-gateway deny david3@subdev win-shop1-pokladna    # take one machine away
remoteos-gateway consumer revoke david3@subdev             # remove the consumer entirely
remoteos-gateway consumer revoke david3@subdev --sha256 <hex>   # retire one token (rotation)
remoteos-gateway unexpose win-shop1-pokladna              # kill switch for everyone
remoteos-gateway list                                      # machines, consumers, hash prefixes
remoteos-gateway log --consumer david3@subdev --tail 50    # who called what, when
```

Every edit is written atomically to `~/.config/remoteos-gateway/registry.json` (`0600`). The
running gateway applies it on the next request, so no restart is needed. To force a re-read,
run `systemctl --user reload remoteos-gateway` (SIGHUP).

A registry that turns invalid is never applied: the last good copy stays and an error is
logged. A deleted registry denies everything.

**Logs:**

- `journalctl --user -u remoteos-gateway` — operational log: decisions, reloads, errors.
- `~/.local/state/remoteos-gateway/access.jsonl` — one line per request: time, consumer,
  machine, JSON-RPC method, tool name, status, duration, and a
  [measurement flag](#measurement-windows-and-the-call-counter-151) or a
  [rig lease](#the-rig-lease-165) it met when there is one. It never
  holds a token, a key, or tool arguments. At 20 MiB it
  moves to `access.jsonl.<UTC time>.gz` (about 1 MB). Each such move deletes the moved files
  that are older than 14 days and the oldest ones above 300 MB together. `remoteos-gateway log`
  reads them too.

### Every project through the gateway (#51)

Before #51, every project config held its own copy of each machine key. A key change made
every copy stale, and every running Claude Code session kept sending the old key until the
owner reconnected it. Now:

- **One key store** — `~/.config/remoteos-gateway/machines.json` (`0600`, dir `0700`), on
  dev1: `{"<machine>": {"url": "http://<box>:8092/mcp", "key": "<key>", "org": "nlmedia"}}`.
  It is the gateway's machine source (`serve --machines`, the default).
- **One manifest** — `~/.config/remoteos-gateway/projects.toml`: per project, where its
  config lives and which machines it may reach.
- **Generated configs** — `remoteos-gateway sync-configs` writes each project's config. Each
  fleet entry keeps its server NAME (so `mcp__win-stream-snv__Shell` stays) and points at the
  gateway with the project's own token. Every other entry (n8n, playwright, …) stays byte-equal.
- **A drift watchdog** — `remoteos-gateway check`, every 10 minutes (a user timer).

| Task | Do this |
|---|---|
| A machine's key changed | `remoteos-gateway machine set-key <machine>` with the key on stdin. Every project routed through the gateway gets it on its next call: no config change, no reconnect. The direct remoteos-mcp copy is refreshed by `remoteos-gateway sync-configs`. |
| Add a machine to a project | Add it to the project's `machines` in `projects.toml`, then `remoteos-gateway sync-configs`. Running sessions reach it at once through the `fleet` server; its typed `mcp__<machine>__*` tools arrive with the next restart. |
| Add a NEW machine | `remoteos-gateway machine set-key <machine> --url http://<box>:8092/mcp --org <nlmedia\|slovnormal>` (key on stdin), then the step above. |
| Remove a machine (sold, gone) | `remoteos-gateway machine remove <machine> [<machine> ...] [--dry-run]`: out of `projects.toml` (comments kept), the key store, the registry (unexposed, out of every allow-list), then the normal `sync-configs`, which drops its entries from every config, the direct one included. All or nothing; it refuses when a project would be left with no machines (it names the project: remove or edit that project first). The next `check` forgets it (status file and the told boxes). |
| Rename a machine | `remoteos-gateway machine rename <old> <new> [--dry-run]`: the key-store entry moves as it is (url, key, org, repair recipe, aliases), the manifest gets the new name in place, exposure and every consumer's access carry over (a kill-switched box stays unexposed), then `sync-configs` (the old entry goes, the new one comes). A NEW name still left in the registry (exposed or allowed after a hand removal), or one that is an alias, is refused. If either command stops half way it prints the steps done; rerun the same command to finish. |
| Give a machine a further name | `remoteos-gateway machine add-alias <machine> <alias>`; `machine remove-alias <machine> <alias>` takes it away. See "Further names" below. |
| Set a machine's company | `remoteos-gateway machine set-org <nlmedia\|slovnormal> <machine> [<machine> ...]` (all or nothing; keys are never shown). |
| A box switched off after hours (a pokladna) | `remoteos-gateway machine set-sleep <machine> on` (`off` undoes it). `check` then reports it only when it has not come up today, see "Boxes that sleep after hours" below. |
| A box switched on only now and then (a notebook) | `remoteos-gateway machine set-sleep <machine> occasional` (`on` / `off` change it back). `check` then never reports it while it is off (unreachable), however long (a `401` or `error` is still reported, it means the box is on and broken); its real state stays in `check`'s output and the `fleet` server. |
| Add a project | One `[projects.<name>]` table in `projects.toml`, then `remoteos-gateway sync-configs`. |
| See what would change | `remoteos-gateway sync-configs --dry-run` (every key and token masked). |
| See the machines | `remoteos-gateway machine list` (keys masked, org and `sleep on/off/occasional` per machine, aliases, counts per org) and `~/.local/state/remoteos-gateway/machines-status.json`. |

**One company per project (#105).** Every machine belongs to one company: `org` in the key store,
`nlmedia` or `slovnormal`; `machine list` shows which box is which.
Any other value is refused.

- `sync-configs` refuses the whole run, changing nothing, when a project's machines belong to two
  companies. The fleet-ops project `remoteos-mcp` is the only exception (`sync.CROSS_ORG_PROJECTS`
  in the code, so no project can declare itself one).
- A single machine of the other company may sit in one named project when the owner says so
  (`sync.CROSS_ORG_GRANTS`, a (project, machine) pair in the code): today only `win-marek-nb` in
  `mikrotik-pz` (#136). The project's other machines must still be one company.
- A machine with no org still serves through the gateway, but `sync-configs` refuses to run while a
  manifest machine has none, and `machine list` prints `org MISSING` plus a warning. There is no
  default: a forgotten Slovnormal box must not pass as nlmedia.
- `machine set-key --url` (a new machine) and `enroll` require `--org`; neither changes the org of a
  known machine (that is `machine set-org`, which warns about every project it would mix); `machine import` adds a new
  machine with no org (set it with `set-org` before the next `sync-configs`) and keeps the org of a
  known one.
- The `fleet-down` report stays one text, its boxes grouped under `Slovnormal:`, `nlmedia:`
  and `bez organizácie:`. `check` writes each machine's `org` into the status file for this.

The manifest:

```toml
[gateway]
url = "http://100.104.8.125:8796"

[projects.camera-box]
host = "dev1"                      # where the project's sessions run (dev1 | dev2)
account = "newlevel"               # whose ~/.claude it is
config = "~/.claude/mcp-configs/camera-box.mcp.json"
machines = ["win-stream-snv", "linux-cam1", "linux-cam2"]

[projects.remoteos-mcp]            # keeps DIRECT entries (but for rig boxes): it debugs machines when the gateway is down
host = "dev1"
account = "newlevel"
config = "~/.claude/mcp-configs/remoteos-mcp.mcp.json"
mode = "direct"
machines = ["win-stream-snv", "linux-cam1", "linux-cam2"]
```

**How `sync-configs` behaves:**

- **The consumer.** For each project it keeps a consumer `<project>@<host>` in the registry,
  marked `"managed_by": "sync-configs"`.
  - Its token is minted once and lives only in the generated file.
  - Its allow-list is EXACTLY the manifest's `machines`: a machine removed there leaves the
    allow-list AND the config.
  - A managed consumer whose project left the manifest loses every machine but keeps its token,
    so putting the project back needs no new token and no restart. `sync-configs --prune`
    removes such consumers. A manifest with no projects at all is refused.
  - A hand-made consumer of the same name is never taken over.
  - A write that fails after it may have landed (an ssh drop) keeps the last confirmed AND the
    new token registered; the next run keeps whichever the file holds. However many writes
    fail, the token the file holds stays registered and no more than two are.
- **What it writes.** It writes only fleet entries, and only when an entry changes: a config
  whose entries are already right keeps its own layout, byte for byte. It first backs the file
  up to `.backup-<date>/` next to it, then writes atomically with mode `0600`. A second run
  changes nothing. The backups hold the OLD keys and tokens: delete them once the migration
  is verified.
- **What it leaves alone.** An entry it did not generate stays as it is, even when its name
  is in the key store, and it is reported (`! … not in the manifest`). For example, a direct
  entry for a machine that dev1 cannot reach.
- **Direct entries it wrote (#109).** `~/.config/remoteos-gateway/sync-direct.json` (next to the
  registry, urls only, never a key) records which entries sync wrote into each `direct` config.
  A recorded entry whose machine left the key store is removed on the next run; a hand-made
  entry is never recorded, so it stays. The first run after the upgrade seeds the record from
  the entries already at the key store's urls (`--dry-run` says it would) and removes nothing
  extra; a failed write keeps both the old and the new entries recorded.
- **Where it writes.**
  - The gateway's own account: in-process.
  - Every other account, on this host or another one: over
    `ssh -o BatchMode=yes <account>@<host>`, never sudo (#156). Each target accepts the
    gateway's key through a forced-command writer (airuleset) that only reads and writes its
    declared config. The writer refuses the live-session scan, so that line reports a failure.
  - The file content travels on stdin only. When that access is missing, the command prints
    the exact one-time step (`ssh-copy-id …`) and syncs the other projects.
- **Exposure.** It never re-exposes a machine (`unexpose` stays a kill switch); it warns
  instead. `machine import` and `machine set-key --url` expose only machines NEW to the key
  store, and never one a consumer already allows while it is unexposed (a kill switch engaged
  before #51); the import's dry run lists what it would expose.
- **Fail closed.** A manifest machine missing from the key store, an invalid or empty manifest
  or key store, or `mode = "direct"` for any account but the gateway's own on dev1 refuses
  the whole run before anything changes. An unparseable config is never overwritten.
- After a project's config changed, its RUNNING sessions need ONE restart (Claude Code reads
  `.mcp.json` only at start). After that, a key change never reaches a session again.

**The `fleet` server: a new box without a restart.** Every gateway project also gets one entry
`fleet` (`<gateway>/fleet/mcp`, the project's token). Its three tools never change, so a machine
added later works in a session that is already running:

| Tool | What it does |
|---|---|
| `ListMachines()` | The machines this token may use, with `aliases`, `reachable`, `os`, `hostname`, `version`. A box that is down is listed as unreachable within a few seconds: the probes run in parallel and each has a bound. |
| `MachineTools(machine)` | That machine's tools with their schemas. |
| `Call(machine, tool, arguments)` | One tool call. Images and multi-content results pass through, and a tool's failure stays a tool error. `override_rig_lease` is for an emergency on a [reserved rig box](#the-rig-lease-165). |

```text
mcp__fleet__Call  machine="win-new-box"  tool="Shell"  arguments={"command": "hostname"}
```

- **Same access.** `Call` goes through the same code as `/<machine>/mcp`, with the project's token:
  same allow-list, same `unexpose` kill switch, same access log. A machine outside the allow-list
  is refused and is absent from `ListMachines`. An audit line shows the machine and tool, never
  the arguments.
- **Further names (#162).** A machine keeps its one name and can have aliases, for example its
  hostname. `MachineTools` and `Call` take either. The gateway turns an alias into the machine's name
  before the access check, so the allow-list, the kill switch, the access log, the call counter and
  the measurement windows see only that name. An alias gives nobody access: without access to the
  machine it is refused like a name that does not exist. `projects.toml`, `allow`, `expose`, the
  server names in the configs and `/<machine>/mcp` take the machine's name only. One name means one
  machine: `add-alias` refuses a machine's name and another machine's alias, and `set-key`, `rename`
  and `enroll` refuse a name that is an alias (`machine import` skips it). `deny` and `unexpose` with
  an alias fail and name the machine, because it would stay reachable. Removing a machine removes
  its aliases.
- **Live.** A line in `projects.toml` + `sync-configs`, a `machine set-key`, an `unexpose`: each
  takes effect on the next call of a running session.
- **The per-machine entries stay.** They have typed tools, so use them when they exist. `fleet` is
  the way to a box that has no server of its own in this session yet.
- **Direct projects get no `fleet` entry:** remoteos-mcp stays independent of the gateway, except for
  the [rig boxes](#the-rig-lease-165).
- **Fleet only (#153).** `fleet_only = true` in a project's table gives it the `fleet` entry
  alone: `sync-configs` takes out the per-machine entries it wrote (hand-made entries stay) and
  keeps the token. The allow-list is still the project's `machines`: `ListMachines` shows only
  those and `Call` refuses any other machine with "not allowed". Gateway mode only. Delete the line
  and run `sync-configs` to get the entries back. Each session needs a restart to drop its old
  servers. Projects are switched one at a time, three days apart (airuleset#1423).
- **Limits.** A `Call` reply is at most 20 MB on the wire, and 32 MB across all calls in flight; over
  that it is an error ("try again" when only the second limit was hit). A text result counts twice
  (`content` + `structuredContent`), so that is about 9 MB of text, or a FileDownload of about
  7 MB. Bigger files go through `remoteos-call get` or the machine's own server, which stream.
  Progress messages of a running tool do not reach the caller.
- **Names.** `fleet` is reserved, so no machine can have it. A `fleet` entry with another url is
  kept, with a warning, and that project gets no fleet server.
- **Rollout order.** Upgrade the gateway FIRST, then `sync-configs`: the old gateway treats
  `/fleet/mcp` as a machine and answers 403. Before the upgrade, no machine named `fleet` may be
  in `machines.json` or `registry.json`: the new gateway refuses such a file.

**Releases (stable and canary):** CI creates GitHub release `v<version>` on every merge to `main`,
after all test jobs passed (`scripts/create-release.sh`, a no-op when it exists).

- `canary` = the newest release that is not held.
- `stable` = the newest release that is not held and at least `REMOTEOS_SOAK_DAYS` old (default 14).
- **Hold a bad release:** mark it "pre-release" in the GitHub UI. Everything ignores it from then on.
- `remoteos.release_channel` is the resolver; `check` uses it, the per-box updater (#65) will too.

**Restart list:** after a real `sync-configs`, every project whose config was written is scanned
where it lives (local or ssh) for live Claude sessions: `claude` processes whose cwd's
`.mcp.json` resolves to that config, with their tmux pane. ONE text names them with
"spusti `/exit` a `claude -c`". It is printed and logged ONLY: owner ROZHODNUTÉ 2026-11-17
(#109) — no notify, no `restart-<project>` U item, and `sync-configs` has no notify options. No
live session, no text. `--dry-run` prints which sessions a real run would affect. A failed scan
is reported in the output and never fails the sync. `check` clears any `restart-<project>`
notice an older version left in U, once.

**`check` (the watchdog):**

- **What it probes.** Every key-store machine directly with its stored key (`initialize`),
  plus the gateway's `/healthz`.
- **What it records.** `ok` / `401` / `unreachable` / `error`, with `since`, in
  `machines-status.json`.
- **Notifications.** It announces each state change ONCE, through
  `~/devel/airuleset/airuleset.py notify --body` (owner from
  `REMOTEOS_GATEWAY_NOTIFY_OWNER`). Without airuleset it writes a log line instead. A
  notification that did not go out (airuleset printed neither `sent`, `dedup` nor `suppressed`)
  is retried on the next run. `suppressed` means the owner's airuleset policy posts nothing for
  this kind of message: it counts as handled, and the text stays in the journal. A check that
  cannot run at all (an invalid key store) is announced once too, exits 1, and its recovery is
  announced.
- **Who is told what (#102, #189).** When the installed airuleset has `notify --owner-notice`
  (airuleset #1300; read once per run from `notify --help`), the owner's footer `U` holds only what
  the owner must act on, one item per slug: `gateway-health` (the gateway does not answer),
  `check-failed` (the check cannot run) and `enroll-pending` (a new box waits for `enroll-accept`).
  The state of the boxes is reported per KIND, never per box, and never goes to `U`:
  - `fleet-down`: a box that is not ok (unreachable / 401 / error) for 30 minutes or longer, over any
    change between these states. A restart or an update is no outage.
  - `fleet-no-admin`: a box without admin. `fleet-unchecked`: a box without a real check for 24 h.
  - `install-failed`: a failed install whose log reached dev1; read it with `remoteos-gateway enroll-log <id>`.
  - These four go to the live remoteos-mcp session, through `peer_channel.py send` next to
    `airuleset.py`. A message wakes that session, so it names only the boxes (or logs) not told before. With no
    live session (or no such tool) the report is owed and tried again on the next run.
  - `fleet-stale`: a box behind the stable release. Only a log line, and in the status file.
  - A box back to ok is only a log line.
  - The told boxes are in the status file (`fleet_told`). A box that leaves a kind leaves the list
    without a word, so its next failure is news again.
  - **Boxes that sleep after hours (#118, owner 2026-11-17).** A machine with `may_sleep`
    (`machine set-sleep <machine> on`) is left out of `fleet-down` while it is not ok, unless it
    has not been ok at any moment since local midnight (Europe/Bratislava) and it is 10:00 local or
    later; then it is reported like any other box. So a pokladna closed at 18:00 raises nothing
    overnight, and one that did not come up by 10:00 is reported. A box without the flag is reported
    after 30 minutes at any hour. `check`'s output and the status file still show its real state
    (`unreachable`, marked `asleep (may_sleep)`); each record keeps `last_ok` (the last run that saw
    it ok). Waking up after an unreported night is not news. The rule applies to the plain messages
    too. A box still down after a reported day is forgotten at midnight and reported again at 10:00
    (the rule is per day).
  - **Boxes switched on only occasionally (#130, owner 2026-11-19).** `machine set-sleep <machine>
    occasional` (key store `"occasional": true` next to `"may_sleep": true`; `occasional` without
    `may_sleep` is refused) is for a notebook that is off for days or weeks: it is left out of
    `fleet-down` and the plain messages whenever it is off (`unreachable`), at any hour, however
    long. One that answers `401` or `error` is on and broken: the after-hours rule above applies. `check`'s
    output marks it `asleep (occasional)`, the status record carries `occasional: true`, and the
    `fleet` server shows its real state. Coming back up is not news, even after it was reported
    before it was made occasional. Switching a reported box to occasional takes it out of the told
    boxes.

  A suppressed notice becomes one item in the footer `U` of the remoteos-mcp checkout. When the set
  of waiting registrations changes, `enroll-pending` is sent again and replaces the item; the set in
  `U` is kept in the status file (`fleet_notices`), so the same one is not sent twice (#109).
  `notify --clear-owner-notice <slug>` drops an item once its condition is gone. The recorded slugs
  live in `~/.local/state/remoteos-gateway/owner-notices.json`; a clear that fails stays there and is
  retried on the next run. Every other slug still in that file is cleared once: the `fleet-*` items of
  a version before #189 (the boxes they named count as told), a `restart-<project>` and a per-box slug
  (`state-<box>`, `stale-<box>`, `no-admin-<box>`). A notice
  airuleset did not record (exit 1) is not delivered and is retried too. Without the flag, the
  notices are the plain, grouped messages above.
  - `--notify-project-dir` (env `REMOTEOS_GATEWAY_NOTIFY_PROJECT_DIR`, default
    `~/devel/remoteos-mcp`) is airuleset's `--cwd`, passed explicitly because the unit runs in
    `$HOME`. It must be a git checkout root and not `$HOME`; otherwise an error is logged and the
    plain notices are sent. `--notices-file` (env `REMOTEOS_GATEWAY_NOTICES_FILE`) moves the book.
- **Fleet version drift.** It records each machine's `/health` version (`machine list` shows the
  last one seen) and compares it with the stable release:
  - A box older than stable for more than 3 days is reported once, with its version and days,
    until it catches up.
  - A box that does not answer keeps its last version and is not judged.
  - A failed read of the release list skips drift for that run (a log line), nothing else.
- **Auto-repair of a 401** happens only for a machine with an explicit recipe:
  `remoteos-gateway machine repair-recipe linux-cam2 --ssh root@cam2.lan [--sudo]`.
  - The recipe reads the box's installer `config.json` (`/etc/remoteos-mcp/config.json`)
    over ssh.
  - It stores the key only if the machine accepts it.
  - Without a recipe, a 401 is only reported, never guessed.

```bash
cp deploy/remoteos-gateway-check.service deploy/remoteos-gateway-check.timer ~/.config/systemd/user/
systemctl --user daemon-reload && systemctl --user enable --now remoteos-gateway-check.timer
journalctl --user -u remoteos-gateway-check          # each run's table
```

**Migrating from hand-written configs (once, on dev1):**

1. Upgrade the gateway venv (the `pip install … --force-reinstall` line above). Do NOT restart
   it yet: the new version reads the key store by default.
2. Write `projects.toml` from today's configs (one table per project, `machines` = its fleet
   entries).
3. Build the key store: `remoteos-gateway machine import --from-manifest --dry-run`, then
   without `--dry-run`. For each machine, the copy the machine accepts wins; every conflict
   and every machine it could not verify is listed. A machine the key store already has
   keeps its entry unless a copy AT ITS URL verifies (a copy at another url needs
   `--accept-url-change`). An unreadable `--from` file, or no machine at all, writes nothing
   and exits 1.
4. `systemctl --user restart remoteos-gateway` (it now reads the key store), then check
   `/healthz`.
5. `remoteos-gateway sync-configs --dry-run`, review, then `remoteos-gateway sync-configs`.
6. Install the check timer, and restart each project's sessions once.

**Adding the org to an existing key store (0.7.0.dev58, #105):** upgrade the venv, restart the
gateway (an older gateway refuses a key store with `org`, an unknown key: at reload it keeps its last
good copy), then `remoteos-gateway machine set-org slovnormal <boxes...>` and `machine set-org nlmedia
<the rest...>`, check `machine list` shows no `org MISSING`, then `sync-configs`. Rolling back below
0.7.0.dev58 needs the `org` fields removed from `machines.json` first.

**Turning on `may_sleep` (0.7.0.dev64, #118):** upgrade the venv and restart the gateway FIRST, then
`machine set-sleep <machine> on` for each after-hours box. An older gateway refuses a key store with
`may_sleep` (an unknown key): at reload it keeps its last good copy, at a start it refuses. Rolling back
below 0.7.0.dev64 needs `machine set-sleep <machine> off` for each one first (off removes the key).

**Turning on `occasional` (0.7.0.dev66, #130):** the same order: upgrade the venv and restart the
gateway FIRST, then `machine set-sleep <machine> occasional`. An older gateway refuses the `occasional`
key the same way. Rolling back below 0.7.0.dev66 needs `machine set-sleep <machine> on` (or `off`) for
each one first. A key store without the key reads exactly as before.

**Adding aliases (0.7.0.dev81, #162):** the same order: upgrade the venv and restart the gateway
FIRST, then `machine add-alias <machine> <alias>`. An older gateway refuses the `aliases` key the same
way. Rolling back below 0.7.0.dev81 needs `machine remove-alias` for each one first. A key store
without aliases reads and is written exactly as before.

**Rolling back** to a gateway older than 0.7.0.dev33 after `sync-configs` has run: the old
version rejects the registry's `managed_by` field (an unknown key) and refuses to start. Drop
the field from `~/.config/remoteos-gateway/registry.json` first, and point `--machines` back
at `~/.claude/mcp-configs/remoteos-mcp.mcp.json` (the old default).

### Measurement windows and the call counter (#151)

The projects on dev1 tell each other when they measure on a box: airuleset's registry,
`/var/lib/airuleset/measure/<account>/` (airuleset#1419), holds each account's boxes and open
windows. The gateway reads it and writes one file there. **It only flags. A window never refuses,
delays or changes a call, and no setting turns that on.**

**The flag.** A request sent to a box that ANOTHER account holds is flagged, on `/<machine>/mcp` and
through `fleet` alike (a `ListMachines` `/health` read too):

- in the access log: `"measure_window": [{"box": "...", "account": "...", "kind": "..."}]`, only when
  there is a flag; `remoteos-gateway log` shows it as `window: foreign rig-a (some-account)`;
- in the service log, when the request is sent: `call to a held box: machine=... kind=...`.

| Kind | Meaning |
|---|---|
| `foreign` | the consumer belongs to another account on this host |
| `unmapped` | the gateway knows no account for the consumer, so it is never treated as the window's owner |

- **Whose call it is** comes from `projects.toml`: the project's `account`, when its `host` is this
  host (`serve --local-host`, default: the hostname) and `sync-configs` manages its consumer. Nothing
  else has to be set. A hand-made consumer, or a project on another host, is `unmapped`. An edit is
  picked up within seconds, and so is a new machine. A broken manifest keeps the last good mapping (none after a start).
- **Limit:** projects that share an account cannot be told apart. A call from the window's own
  account is never flagged, even when another project makes it.
- A window that opens during a call does not flag that call afterwards.

**The counter**, `/var/lib/airuleset/measure/<the gateway's account>/mcp-calls.json` (`0644`):

```json
{"updated": 1800000000.0, "period_s": 60, "boxes": {"rig-a": 3, "rig-b": 0}}
```

- The number is how many requests were active at the box in the last `period_s` seconds. Every request
  sent on counts (`initialize`, `tools/list`, `tools/call`, ...). Refused ones do not. One `fleet` call
  is the few requests that the box really gets.
- A POST counts while it runs, however long, and for one period after it ends. The GET stream counts
  only when it starts: it sits idle.
- **A missing box or file means unknown, never 0.** A box is listed only when it matches exactly one
  machine and that machine matches only it. The host in the machine's url must be one of the declared
  addresses: the text is compared and there is no DNS lookup, so declare the address that the gateway
  uses. **A url whose host is only the box's name does not match**, unless that name is declared as an
  address too. A double match is a configuration error in the service log.
- **Only the managed gateway writes it:** `serve --write-counter` (off by default), which the systemd
  unit sets with `REMOTEOS_GATEWAY_WRITE_COUNTER=1`. Any other `serve` flags and serves calls, but never
  locks, writes or deletes the counter. **So an upgrade to 0.7.0.dev75 must also install the new unit**
  (below). Without it there is no counter, and every box is unknown. The service log says at each start
  `call counter: on` or `no call counter: this gateway only flags calls`.
- It is written every 10 s, also when idle. The old file is deleted first, and the first new one comes
  one period after the gateway got its lock. A clean stop deletes it too. After 30 s without a finished
  read of the registry it is no longer updated.
- **Never delete `.mcp-calls.lock`** next to it. It stops a second process with the setting. A process
  that finds the lock taken never tries again, or it would take over at the owner's restart and write
  its own zeros. systemd starts the gateway only after the old one has ended, so its first try is
  enough. When the lock file was deleted or replaced, the gateway logs an error and does not write
  again until its next restart.
- **It counts the gateway's requests, not the work on the box.** A tool can go on after its client
  disconnected or after a gateway restart, and then it is not counted. Not seen either: direct
  entries, SSH, `remoteos-gateway check` and the other commands.

**`check`** does not contact a box in ANY open window, whoever opened it, its own account included: no
`initialize`, no `/health`, no repair over SSH. It is a standing job and never part of a measurement.
(Flags on calls are different: a call from the window's own account is not flagged.)

- The machine keeps its last record, marked `skipped`, so that record is OLD. A machine that was never
  checked has none. The summary counts them apart: `20 ok, 1 not ok, 2 skipped`.
- A skip announces nothing: an alert still owed waits, and one already delivered stays open.
- **After 24 h without a real check** the box is reported once (`fleet-unchecked`, or a plain
  message), still without contacting the box. `skipped_since` in the status file keeps the start of
  each skip. Only a real check clears it: not another account's window, and not a gap without a run.
  A renamed machine starts a new 24 h.
- One window counts for at most 12 h and 5 minutes before its end (airuleset's own limit is 12 h).
- A repair is also skipped when its recipe's ssh host is a held box (its address or name). While any
  window is open, it is also skipped when that host is neither a declared box nor the host in the
  machine's url, because it may be another name for a held box. The `401` is reported as usual.
- The windows are read once, before the first contact, for at most 10 s. A window opened after that
  does not stop the run. If the read fails or takes longer, every box is checked (logged).
- A box that sleeps after hours may be reported after a long skip if it is off by then, because
  nobody saw it up that day.

The registry's files are untrusted input. Links are never followed, and limits are per account: 500
boxes, 500 addresses, 500 windows, 4 MiB read in total, and 1 MiB per file (airuleset's own limit).
With more than 64 accounts the registry is not used at all (logged; dev1 has 24). So no account can use
up another's share, all together stay far below the gateway's memory limit, and a call costs the same
however many boxes are declared. A bad file, or a bad box
in `boxes.json`, is ignored on its own. airuleset itself ignores the whole `boxes.json` then; here
the good boxes stay, so a window on one of them is still seen. The gateway logs a problem once, and
again only after it has been gone for an hour. `check` logs it on every run, because each run is a new
process. Without a usable registry nothing is flagged, every count is unknown, and `check` checks
every box. `--measure-root` (env `REMOTEOS_GATEWAY_MEASURE_ROOT`) moves the registry.

**Test it with a made-up box, never in the live registry.** A made-up box with a real machine's address
would make that machine match two boxes, so both would drop out of the counter. From a checkout on dev1:

```bash
bash scripts/test-measure-window.sh        # about 80 s; PORT=<free port> when 18796 is in use
```

It starts a gateway of its own with its own `--measure-root`, files and port, makes one call to a closed
port on this host (so no other host is contacted), and fails unless the answer is the expected 503 and
the call was flagged and counted. However it ends (also Ctrl-C, but not a SIGKILL of the script), it
stops its gateway, waits for it, and deletes only its own folder.

### The rig lease (#165)

The projects that work on the broadcast rig reserve its boxes: dcontroller's lease server holds who has
which box. While ANOTHER project holds a box, the gateway **refuses** a tool call to it. The caller gets a
tool error that names the holder, its job and the expected release, and nothing is sent to the box.

It is one optional table in `projects.toml`. Without it nothing is read or refused:

```toml
[rig_lease]
url = "http://dev1:8890/rig-lease.json"
copy_mb_per_s = 5                  # optional, 5 is the default: the pace of a file copy, 0 = none

[rig_lease.machines]               # <resource in the lease> = "<machine in the key store>"
strih-snv = "linux-strih-snv"
stream-snv = "linux-stream-snv"
strih-pp = "linux-strih-pp"
stream-pp = "linux-stream-pp"
```

- **What is refused:** every `tools/call` except a gentle file copy (next point), on `/<machine>/mcp` and through `fleet`, by name and by alias.
  `initialize`, `tools/list`, `ping`, `ListMachines` and `remoteos-gateway check` pass, so a session can
  still start. A call that already runs when the lease begins goes on.
- **A file can still be copied (#212):** `remoteos-call <machine> get` works during a foreign lease, slowly.
  Only its small ranged reads pass: FileDownload with a `length` of at most 1,000,000 bytes and FileHash
  with a `length` of at most 16 MiB, never in a batch. The gateway runs them one at a time per box and
  keeps the copied and the hashed bytes together at `copy_mb_per_s` (0.1 to 1000, in 1,000,000 bytes), so
  a file moves at about half of it. The box needs 0.7.0.dev98 or later; an older one is refused as before.
  The holder can forbid copies with `"no_copies": true` in the box's own entry of the lease; the refusal
  says so, and a `get` that runs then ends (exit 125) and is resumed by the next one.
- **Whose lease it is:** the project of the caller's token against the repository name in the lease
  (`owner/camera-box` is the project `camera-box`), or against one of the project's `aliases` (#228, see
  [below](#renaming-a-project-228)). A hand-made consumer belongs to no project, so it is
  always another one. A box held by somebody the lease does not name is refused to everybody. A holder
  the lease calls `stale` is dead and holds nothing.
- **When the lease cannot be read, calls pass.** The gateway is also the emergency access to these boxes.
  The gateway reads the lease every 3 s in the background, and a call only looks at the last answer. An
  error status or a broken answer counts as unknown at once; when no answer comes at all, the last one
  is used for 30 s. The service log says once when the lease becomes unknown and once when it is back.
- **In an emergency** give a reason, for that one call:

  ```text
  mcp__fleet__Call  machine="linux-strih-snv"  tool="Shell"  arguments={...}  override_rig_lease="no picture on air"
  ```

  ```bash
  remoteos-call --override-rig-lease "no picture on air" linux-strih-snv Shell 'systemctl --user status obs'
  ```

  An empty reason overrides nothing. The reason goes to the service log only and never to the box.
- **In the access log** a refused call has the outcome `refused_rig_lease`. It, and an overridden call,
  carry `"rig_lease": {"resource": "...", "holder": "...", "overridden": false}`; `remoteos-gateway log`
  shows `rig lease: refused, strih-snv held by owner/camera-box`. A copy call has `"copy": true` there too.
- **A `direct` project (remoteos-mcp) reaches these boxes through the gateway too**, else its calls would
  pass the lease by. `sync-configs` writes gateway entries for them (its consumer may use exactly those
  boxes) and direct entries for all other machines. **When the gateway is down:** comment both tables out
  and run `remoteos-gateway sync-configs`. It needs no running gateway and writes the direct entries
  again; `remoteos-call` uses them at once, a Claude session after a restart. Afterwards undo it, run
  `sync-configs` and restart the session once more.
- **Turning it on:** upgrade the venv and restart the gateway FIRST, then add the tables, then run
  `sync-configs`. An older version refuses a `projects.toml` that has them (and one before 0.7.0.dev98 a
  `copy_mb_per_s`). The running gateway picks an
  edit of the tables up by itself.
- `machine remove` and `machine rename` refuse a machine that the table names: change its line first.
  `sync-configs` refuses a table that names a machine the key store does not have, and a key store that
  holds a rig box under a second name (the same address): only the name in the table is protected. A
  second name with another address of the box is not noticed.

### Renaming a project (#228)

`aliases = ["new-name"]` in a project's table gives it further names. Only the rig lease asks for them: a
lease under any of its names is the project's own. They give no machine and no token, the logs still show
the table's name, and an alias that is already a name of another project is refused.

1. Before the day: upgrade the gateway, then add the new name as an alias.
2. On the day, when the repository and the account have the new name, prepare both files and put them in
   place one right after the other, while the project holds no lease and no enrollment runs (in between the
   gateway does not know whose lease it is, and a sync would mint a new token):
   - `projects.toml`: rename the table, put the OLD name into `aliases`, change `account` and `config`. The
     old config file, or a link to it, must be at the new path.
   - `registry.json`: rename the consumer `<old>@<host>` to `<new>@<host>`.
3. `remoteos-gateway sync-configs --dry-run` must not show `<new token>` for the project: that would end
   the token its sessions use. Only then run `sync-configs`.
4. When nobody uses the old name any more: take the alias out. If the new config path is a link to the old
   file, make it the real file before the old one is deleted.

`remoteos-call --project NAME` reads `~/.claude/mcp-configs/NAME.mcp.json` of the calling account, so both
names work there as long as both files exist (one can be a link to the other). `mikrotik-pz` and
`remoteos-mcp` are also named in `gateway/sync.py`: change them there first.

## Scripts: `remoteos-call` (#70)

A script reaches a machine through MCP with `remoteos-call`, never `sshpass ssh`/`scp`. It ships
in the package (console script, module `remoteos.cli_call`). On dev1 it is in the gateway venv:
`~/.local/share/remoteos-gateway/venv/bin/remoteos-call`.

```bash
remoteos-call --list                                         # the fleet machines in the config
remoteos-call linux-stream-snv Shell 'sudo -n true; echo ok' # stdout, stderr, the remote exit code
remoteos-call linux-stream-snv Shell 'make' --cwd /opt/app --timeout 500
remoteos-call linux-stream-snv put ./big.deb /tmp/big.deb   # any size, sha256-checked, atomic
remoteos-call linux-stream-snv get /var/log/syslog ./syslog # ranged, sha256-checked, resumable
remoteos-call win-resolume-pp GetSystemInfo --json '{}'      # any tool, its text on stdout
```

**Which config.** `--config PATH`, else `--project NAME` (reads
`~/.claude/mcp-configs/NAME.mcp.json`, the file `sync-configs` writes), else `./.mcp.json` in the
current directory. The machine entry's `url` and `Authorization` header are read the way the
gateway reads them (`gateway/registry.py`: any spelling of the header name, an http(s) url with
a host). Only `win-…`, `linux-…` and `mac-…` entries count as machines. The token is read from
that file only: it is never in an argv, an output line or a log record. A machine with no
entry of its own goes through the config's `fleet` entry (a `fleet_only` project, #153): the
same tool through the fleet's `Call`, the same exit codes (a machine the token may not use is
126); `--list` then asks the gateway. A machine's alias (#162) goes that way too, so it needs a
config with a `fleet` entry (an entry of the config with the same name comes first); `--list` shows machine names, not aliases. A fleet reply is at most 20 MB. The request goes
straight to the url: `HTTP(S)_PROXY`, `~/.netrc` and `SSL_CERT_FILE`/`SSL_CERT_DIR` are ignored
(an https url is verified against the system trust store).

**Exit codes:**

| Code | Meaning |
|---|---|
| Shell: N | the remote command's exit code. A code outside 0..255 is 255 (a POSIX signal `-S` is 128+S), and one stderr line names the real code. |
| 0 | put/get/any other tool succeeded |
| 125 | the tool failed (the MCP result is an error: `Command timed out after 120s and was stopped: …`, `File not found: …`, `Unknown tool: …`, invalid arguments), or a put/get size or sha256 check failed |
| 126 | the CLI got no result: no or broken config, an unknown machine, connection refused, 401/403/404, 413 (request too large), no reply in time, a dropped connection, a local file it cannot read or write. After a timeout or a dropped connection the remote command MAY have run, or may still run: do not blindly retry a command that is not idempotent. |
| 130 | interrupted (Ctrl-C); the remote command may still run |
| 141 | stdout was closed (a broken pipe, e.g. `\| head`) |
| 2 | a usage error |

A call to a broadcast box that another project has reserved is a tool error (125) that names the holder;
`--override-rig-lease "<reason>"` runs it anyway, in an emergency ([The rig lease](#the-rig-lease-165)).

The CLI's own failures are always ONE stderr line that starts with `remoteos-call:`. A remote
command that itself exits 125, 126, 130 or 141 prints no such line. On Ctrl-C the CLI exits 130
rather than dying from the signal, so a bash loop over machines carries on: check for 130 to
stop it. Ctrl-C while the CLI is still starting (its first fraction of a second, the imports)
gives Python's own traceback.

**Server version.** Machines must run remoteos-mcp 0.7.0.dev28 or later (#32). Before that, a
failing tool answered with success text (`Error in Shell: …`) and the CLI would exit 0.

**Shell.** stdout goes to stdout and stderr to stderr, exactly as the command wrote them (ANSI
escapes included): Shell's structured content carries `stdout`, `stderr` and `exit_code` next to
the text. Structured content goes out next to the text, so a reply is twice its output on the
wire: the 256 MiB reply limit means about 128 MiB of output. `--timeout` (default 120 s) is Shell's own
timeout; the client waits 60 s more. Through the gateway a call must answer within 3700 s (its
upstream read timeout), so `--timeout 3600` is the most a call can use, and a machine runs at most
3 Shell calls at once (a fourth waits 60 s, then fails). Use `--` before a command
that starts with `-`. `sudo` inside Shell works without a password on the Linux MCP boxes (#67).

A server older than 0.7.0.dev43 sends only the text. Structured content goes out next to the text, so a reply is twice its output on the
wire: the 256 MiB reply limit means about 128 MiB of output. The CLI then parses it, prints each stream
with one trailing newline, and some output cannot round-trip:

- leading whitespace of stdout and trailing whitespace of the last part are lost, and blank
  lines at the end of either stream;
- a stdout line that starts with `[STDERR] ` is read as the start of stderr;
- a LAST line `[Exit code: N]` printed by the command itself is read as its exit code;
- a command whose whole output is `(no output)` prints nothing.

**put / get.** A machine takes at most 4 MiB per request (the mcp transport's limit; the gateway
allows 16 MiB), so `put` sends the file in 2.5 MB chunks to `<remote>.part` (FileUpload
`append`), checks its size and sha256 (FileHash), then renames it over the target (FileRename).
Any failure leaves the target as it was and may leave the `.part`, which the next `put` replaces
(so a file of yours called `<remote>.part` is overwritten); two `put`s to the same target at once
are not supported. The `.part` starts with an existing target's permissions, and the new file takes
its POSIX mode and group (as root, its owner too), not its ACLs or extended attributes. A symlink
is written through, a target the account may not write is refused, and the `.part` must be on the
target's filesystem. `put` needs remoteos-mcp 0.7.0.dev43 or later (an older server: exit
125, nothing written). `--timeout` is the wait of each call, not of the whole `put`. `get` checks the byte count FileDownload declared, then writes the local file like `cp` (through a
symlink, an existing file keeps its mode, a new one gets `0666 & ~umask`), but through a fsynced
temp file in the same directory, so never a half-written file. `--timeout` is how long the client waits
for each call (default 300 s).

**A bad line (#180, 0.7.0.dev86).** Both directions survive a dropped connection and resume after a
killed run. `put` first asks FileHash of `<remote>.part` and continues from its size when it equals
the sha256 of the same local prefix (anything else starts from zero). `get` reads 1 MB ranges
(`FileDownload(path, offset, length)`) into `<local>.part` and checks every 16 MiB against the
machine's sha256 of the same range (`FileHash(path, offset, length)`) right after it was copied
(#212, 0.7.0.dev98), so nothing reads the whole file before the first byte arrives. A block that does
not match is read once more, a second mismatch ends the get (exit 125). A part from an earlier run is
checked the same way first and cut off at the first block that differs. When the size or the modification
time is another one in the end, every block is checked once more: a file that was only added to (a
busy log) gives what it held at the start of the get, any other change ends with exit 125.
The part stays for the next `get`. A second `get` to the same local file at the same time is refused
(exit 126; not on Windows or a file system without locks). An older agent, or a file
without a known size (`/proc`), is read as before: the whole file's sha256 first, and a resumed part
that does not match it in the end is read once more from the start. One reply of an agent carries at most 32 MiB of a file
(#207, 0.7.0.dev96); an agent older than dev86 knows no ranges, so `get` refuses a bigger file
there (exit 125, nothing copied): upgrade that agent first. A call that got no reply for a transport reason (timeout,
closed connection, connect error, HTTP 5xx, the fleet's "unreachable") is tried again after 1, 2,
4, 8 and 16 s, each try starting from what is really on the other side, so a chunk that landed
is never sent twice; six failures in a row without progress end the run (exit 126). A refusal
(401/403/404/413) or a tool error is never retried. Each retry and resume prints one stderr line.
A put resumes a part only when its size is a whole number of chunks (2.5 MB), so a small `.part`
planted by another account in a shared folder is replaced, never appended to. A get's `.part` is
opened without following a symlink, must be a regular file of the caller's own, and over an
existing file starts with that file's permissions. A lost reply to the final rename is checked
(the target's sha256) before it counts as a failure. A get no longer has a size limit through the
fleet; it needs FileHash (0.7.0.dev43 or later), and a box older than 0.7.0.dev86 has no ranges,
so `get` reads the whole file in one reply there, sha256-checked (at most 32 MiB, and about
7 MB through the fleet).

**FileFetch (#180): a machine pulls a file itself.** A session without `remoteos-call` copies a
file onto a machine without base64: publish it at an https URL (for example `airuleset.py share`)
and call `FileFetch(url, path, sha256)` (0.7.0.dev85 or later). The sha256 is required; the body goes
to `<path>.fetch.part` (never `put`'s `.part`) and only a match is moved over `path` (like `put`'s
last step), so a failed or wrong download never touches the target and leaves no partial file. https only, for the URL and every redirect; a redirect
must lead to a public address (the URL itself may be any host); at most 512 MiB; `timeout` (1 to
3600 s, default 300) bounds the whole download, also against a server that drips a byte at a time. The fleet server's instructions and its `Call`
description, and FileUpload's description, point a session to `put` / `get` and FileFetch.

**Any tool.** `--json` passes the tool's arguments as a JSON object; the reply's text goes to
stdout. A non-text block is named, never dumped: a Snapshot prints `[image block: image/jpeg]`
and then its text. A call
that declares its runtime (Shell's `timeout`, Wait's `seconds`, WaitFor's `timeout`) is waited for that long plus
60 s, unless `--timeout` says otherwise.

## Uninstall

```powershell
# in an elevated PowerShell
irm https://raw.githubusercontent.com/zbynekdrlik/remoteos-mcp/main/uninstall.ps1 | iex
```

## Security

- Auth key is required for all connections
- The key is kept in owner-only files and reaches the server through `REMOTEOS_AUTH_KEY`, never
  its command line (`ps`, Task Manager), a unit file or the installer output. The server drops
  it from its environment at start, so no tool child inherits it; its initial process
  environment (`/proc/<pid>/environ`) still holds it, readable by root and by the account the
  server runs as (on a desktop box: the desktop user's own programs)
- The Windows firewall rule allows inbound TCP 8092 on all profiles (it survives network
  drift); the server binds 0.0.0.0, so keep the machines on a trusted network
- On LAN this is fine over HTTP
- For internet exposure, use TLS reverse proxy or SSH tunnel
- **Bind guard (#39):** a non-loopback bind (`0.0.0.0`, a LAN or tailnet address) with no auth
  key refuses to start (exit 2) while any Tier 3 tool (Shell, files, services) is enabled. With
  Tier 1/2 only it starts with a warning. `--enable-all` with a key, the way every installer
  starts, is unaffected
- **Caller values never become code (#39):** a value put into a PowerShell script (service and
  task names, EventLog's log name, App's path and arguments) is a single-quoted literal; the
  toast title and message reach PowerShell in environment variables. macOS AppleScript strings
  escape `\` before `"`
- **Scrape (#39):** http(s) only, at most 5 MiB read (a larger body is an error; a redirect's own
  body is never read). LAN and private
  addresses are allowed; `--scrape-block-private` (or `scrape_block_private = true` under
  `[security]` in `remoteos.toml`) refuses them, every resolved address and redirect checked
- **FileFetch (#180):** https only (URL and every redirect), sha256 required, at most 512 MiB
  streamed to `<path>.fetch.part`; a redirect to a private, loopback or link-local address is refused
  (every resolved address checked; a DNS answer that changes between the check and the connection
  is not caught, as for Scrape; behind a proxy with no local DNS every redirect is refused). Logs
  hold sizes, never the URL or the path
- **OAuth (optional, off unless `--oauth-client-id`/`--oauth-client-secret`, #39):** PKCE S256
  only; redirect URIs must be `https://` or loopback `http://`; a configured client secret is
  required at the token endpoint and never returned by registration. The authorize endpoint
  approves every client, so OAuth WITHOUT `--oauth-client-secret` lets anyone obtain a token
  (accepted next to the auth key): never turn it on without a secret (the server warns at start)
- **App (Windows):** the name and the arguments are taken literally since #39: `$env:VAR` or
  `$(...)` in them is no longer expanded by PowerShell. The application runs at Normal priority
  (#122); one started from Shell inherits the agent's BelowNormal and loses the CPU to other programs
- **`remoteos.toml` booleans** are real TOML booleans or the strings `true`/`false`/`1`/`0`/
  `yes`/`no`; anything else stops the server with an error naming the key (#39)
- **Dependency audit (#39):** CI runs `pip-audit -r constraints.txt` (Python 3.12 on Linux,
  Windows and macOS, and 3.11 on Linux) with no ignore list; a finding is fixed by upgrading the
  pin. Python 3.11 is the floor since #64 (Pillow 13, the fix of its CVEs, needs it), so every
  supported pin set is audited

## Powered by

- [WinRemote MCP](https://github.com/dddabtc/winremote-mcp) - the actual MCP server (40+ tools)
- [Model Context Protocol](https://modelcontextprotocol.io) - the transport layer
