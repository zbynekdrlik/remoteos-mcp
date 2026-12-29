---
paths:
  - ".claude/skills/slovnormal-shop-pc/*"
  - "tests/test_shop_pc_wrapper.py"
  - "tests/test_shop_pc_settings.py"
  - "tests_windows/shop_pc_harness.py"
  - "tests_windows/test_shop_pc_*.py"
---

# The shop PC scripts (#141, #148): gotchas

- **The repo is public: nothing about a customer goes in these files.** The account and the address are parameters.
- **A password by variable name = `/proc/$$/environ`, never `${!name}`.** Indirect expansion also reaches
  bash's parameters (`-`, `1`, `RANDOM`) and the script's own variables: `unlock` sent a literal `-` as the new
  password, with exit 0. A name regex alone does not stop that, so the name must also end in `_SUCASNE` / `_NOVE`. /proc holds the environment from before the first assignment.
- **The result contract.** autologon.ps1 sets its state to UNKNOWN before each call that changes something,
  and reports a change before its next read. Its last line is `RESULT: OK <mode>`, `RESULT: REFUSED` (only: THIS run
  changed nothing; after a refused lock another run may be changing the PC) or `RESULT: FAILED`. A failed release of the
  lock makes the exit code 1: after OK that is UNKNOWN, after FAILED or REFUSED the result stands. The wrapper takes only a line that matches the exit code; anything else is
  `state UNKNOWN` (exit 3). Keep both sides in step.
- **Every end of the wrapper goes through `on_exit`:** without a planned code it is 2 before sending and 3 after,
  never 1 (that is the PC's own answer). ssh runs in the background + `wait`, so a signal stops it first. SIGPIPE is
  ignored, so a closed output becomes an error. `run-settings.sh` works the same way and keeps the output in a file.
- **Both scripts start with `#!/bin/bash`, never `#!/usr/bin/env bash`.** ubuntu-26.04 has the Rust coreutils: their
  `env` gives bash `/dev/null` in place of a closed stdout, so every write works and a lost result exits 0. Their
  `cat` does the same, so the output is printed with bash's `printf`. A test through `bash script` skips `env`:
  run the script itself. To reproduce: `docker run --rm --network none ubuntu:26.04` and `script >&-`. `set +xv` comes first: an inherited trace prints the values.
- **A run knows only its own changes.** An earlier run can have ended between the change and the store. So with the
  sign-in on, the script asks Windows whether it accepts the stored secret (`CheckStored`, once per run).
- **One run at a time:** `Global\remoteos-shop-pc-account` is held from the first line to the result, `check` too,
  and released in a `finally`. Without it, a `check` after UNKNOWN reported the old state and OK while the first run
  still changed the password. A refused run reads nothing and never says "nothing was changed". Any account can make a
  `Global\` name first, so one that already exists must belong to Administrators/SYSTEM alone. An
  abandoned lock is taken over before anything is read, but it only exists while a third process has it open: Windows
  removes a killed run's mutex with its last handle. So a missing `NOTE` proves nothing. `check` prints only `now`: its
  own first read always matches. Only a check recorded right before the run tells whether the password changed. A
  run that has not started yet has no lock: the skill's 2 minutes are a margin, not proof.
- **`Get-SignInState` is on, possibly or off:** our account with a domain that is not this computer is `possibly` (an
  old computer name). It is `off` only when Windows resolves `domain\user` to another SID. `possibly` counts as on. The lookup is
  made once per name, so a domain that stops answering cannot change the answer within a run.
- **`END` is the last stdin line:** base64 cut at a 4-character boundary still decodes, so without `END` a cut
  transfer could set half a password.
- **No password goes to a cmdlet or function as text:** module logging (event 4103) records the arguments,
  `ConvertTo-SecureString`'s too. Use .NET calls and `AppendChar`. `test_no_password_reaches_the_powershell_event_log`
  checks it, with a control that does leak.
- **ssh:** `HostKeyAlias` + its own known_hosts + `ControlPath=none` (a shared connection skips the key
  check) + `env -i` (no `SendEnv`). The test reads the real client's view with `ssh -G`, which never connects.
- **`Set-LocalUser` gives no number for "last administrator" (1322)**, only an `InvalidOperationException` with
  a localized text, and uses that type for other refusals too. Without the number, `Test-LastAdministrator` accepts
  it only when the account is an administrator. Measured on windows-latest only: Windows refuses "User may not change
  password" on an administrator account, also with another one enabled. A test sets it before the account joins the group.
- **A script block sees the variables of the function that runs it, and names ignore case:** with a `$Name`
  parameter in `Invoke-Apply`, the caller's `$name` in the block was the label. It takes `$Label` / `$Work`.
- **Settings scripts = `settings-lib.ps1` + one script, joined by `run-settings.sh`:** snapshot, apply, read back, exit
  1. `run-settings.sh` takes only a result line that matches the exit code; anything else is UNKNOWN (3).
  Each choice has the script of its name (`keyboard.ps1` and `background.ps1` were one file until it came too close
  to the limit). Windows takes 32 767 characters for the whole command, so a test builds the real one
  (`powershell_argv` + `list2cmdline`, the longest python.exe path) and wants 3 000 spare: split, never raise it. A new setting that can be just a registry value goes in `$values`.
- **Folders and files in ProgramData only through `Get-ProtectedFolder` / `Save-ProtectedFile`.** The folder is made
  with its rights in one call. One that is already there must have them, checked on an open handle that blocks a
  swap. It is never taken over: a handle opened before keeps its rights. The names are new on purpose, because the
  first desktop script took an existing folder over. A file gets its own owner and rights too.
- **A stopped run removes only the files in `$made`** (its own, before any change) and says "no setting was changed".
- **Spotlight = HKCU and SPI together** (`Get-PictureKind`; folders below the real LocalAppData and Windows folders,
  `MicrosoftWindows.Client.CBS_*`). Measured on two Windows 10 22H2 PCs: the path in HKCU `Control Panel\Desktop`
  `WallPaper`, and an absent `BackgroundType`, so 3 is no required sign. NOT measured with Spotlight on:
  `SPI_GETDESKWALLPAPER`, `IDesktopWallpaper`, Windows 11 and other builds. So HKCU must be in such a folder, and
  SPI too, or empty, or exactly `Themes\TranscodedWallpaper`. Only SPI in the folder, or an ordinary SPI picture =
  the strict checks. `EnabledState` can be a leftover. With Spotlight, the API's answers are only kept. A
  slideshow from such a folder looks the same, and links are not resolved. A refusal about the background names the two kinds, never
  a path. Case and 8.3 names are the same path (`GetFullPath` expands them).
- **A background snapshot is a copy of the file, not its path.** Windows overwrites `Transcoded*` too, and nothing
  proves that such a file belongs to a missing picture: that is refused. A COM method
  passes an `int[]` as a SAFEARRAY, so `GetMonitorRECT` takes a struct, and `IDesktopWallpaper` must list its
  methods in order.
- **Two sources that disagree = `mode: uncertain`**, unless it is a recognised Spotlight (`Test-SamePicture`, so two
  spellings of one path agree). `exactPictureMayNotBeRestorable` covers `spotlight`, `uncertain` and any picture that
  was not copied. A missing picture from SPI or the API stops the run; one missing only in HKCU is a WARNING.
- **keyboard.ps1 / background.ps1:** the Slovak language is never MOVED to first place (that could change the display language). The
  screen size comes from `GetDeviceCaps(118/117)`: `Screen.Bounds` is scaled in a process that is not DPI-aware.
  With an image set, `BackgroundType` is 0 (1 is a solid color).
- **Check a browser policy in the vendor's own source before adding it:** Chromium's
  `policy_definitions/**/<Name>.yaml` (`deprecated: true`) and Microsoft's Edge policy pages. Checked that way:
  `DefaultNotificationsSetting`, `NotificationsAllowedForUrls` (values 1, 2, ... in a subkey, REG_SZ) and
  `PasswordManagerEnabled`. EdgeUpdate's `CreateDesktopShortcutDefault` has no effect when Edge is already installed.
- **Allowed sites = `$ShopText`, `https://host:port` only:** a policy pattern without a port matches any port. Both
  `run-settings.sh` and optimize.ps1 check them. `Get-SiteConflicts` reads
  the allowed and blocked lists of both browsers in HKLM and HKCU, compares exact text, and stops the run before any
  change: an allowed entry that was not given, or any blocked entry when sites were given (patterns are not worked out).
  HKCU and the blocked lists are never changed. Cloud policies and other users are not seen. Values `1..n`
  come first in `$values`, before the block.
- **cleanup.ps1 is apart because an app does not come back from a snapshot.** Exact names, this user only, full names
  recorded first. A package is removed only when `IsFramework` and `NonRemovable` are both a real `$false`. An
  empty package list is an error, or every app would look removed. No new removal after 100 s, counted from before
  the first package list: a call that reaches its 180 s loses its whole answer. The protected COPY of a shortcut is
  what is checked. `ShopPcFile.DeleteIfSame` compares the original with it and removes it through one handle that
  blocks writes and renames (`FILE_FLAG_OPEN_REPARSE_POINT`: a link's target is never touched). Only two arguments are
  allowed, each once: a profile choice and exactly `--source-shortcut-location=desktop`. The name of
  the second one suggests that it only says where Edge was started, but no official documentation was found. Any other argument can open the shop's app, so that shortcut stays. It is one anchored, case-sensitive
  pattern with plain spaces between arguments. It allows no backslash in the profile, because Windows reads `\"` as
  part of the value, so a pattern could see other arguments than Windows does. It allows no `%` either, because
  the shell can expand `%NAME%`.
- **An error's message is never the flag: it can be empty.** `$readProblem` held only the message, so
  `New-Object Exception ''` made every app look removed. Use a boolean that becomes true only after the read
  (`$readOk`), and put the exception's type in the text.
- **Never print an error about a browser profile.** JavaScriptSerializer's message ends with the whole input
  (`JavaScriptString.GetDebugString`). The skill's check catches each read, prints only fixed text, exits with 1, and
  has no `$_`. A test runs it on cut-off JSON with a marker, and another shows that the .NET error really holds it.
- **Taskbar pins: no supported method that can be checked was found (29.11.2026), so `NOT VERIFIED`, never ok.**
  `IStartMenuPinnedList::RemoveFromList` unpins shortcuts but returns S_OK for an item that was not pinned.
  `TaskbarManager` has no unpin for another app's normal pin. `IsAppListEntryPinnedAsync` does not document
  whether an unpackaged script may ask about other apps (not tested). A layout policy can
  overwrite user changes when it is reapplied. No Microsoft documentation of the shell verb `taskbarunpin` was found.
  In the field the pinned Edge `.lnk` was gone after the verb was called on it. Store and Mail showed no taskbar
  verb, and whether calling it removed them is unknown.
- **cp437 (the CI page) has no `ž`:** a test that looks for a leaked password compares its ASCII part (`core()`).
- **`VisualFXSetting` is only the dialog's choice.** The effects are `SystemParametersInfo` values, and so is
  the screensaver (get 0x10, set 0x11; set as well as `ScreenSaveActive`; what the registry value alone does to the running session was not measured). Power
  values come from powrprof, because `powercfg /q` is localized and can hide settings.
- **Scheduled tasks only through COM (`Schedule.Service`; the reader is in settings-lib.ps1), never `Get-ScheduledTask` / `Disable-ScheduledTask` (#148).**
  On a Windows 10 PC with task entries in the registry but no task file, `Get-ScheduledTask` failed for every task
  ("The system cannot find the file specified"), also with `-TaskPath` / `-TaskName`. COM listed every folder. Which
  entry broke the cmdlet is not known. Never repair or delete such entries for this. List with `GetTasks(1)` (hidden
  tasks too) in every folder of `GetFolders(0)`, from `\`. Change and compare a task by its full path, because two
  folders can have the same name. Read back with a new list: a task that is gone is simply not there. It must have
  `Enabled` false and `State` 1 (a task that still runs is not ok). **A listed task may not open:** in the field, one
  had Name, Path, `Enabled` true and `State` 3, but `GetTask` gave 0x80070002 and its `Definition` was empty. So
  `Enabled` and `State` are no proof of that, or of who it runs as. If its name does not match, it does not stop
  `optimize`. A OneDrive one is FAILED. Steps 9 and 10 stop there, because its account is unknown.
- **PowerShell turns an error in a COM property into `$null`, also with `Stop`** (`WrapGetMemberInTry` in the source of
  PowerShell 7.4.6; 5.1 was not measured). A task without a name would then be skipped in silence, and a missing
  `Count` would look like an empty folder. So `Get-TaskValue` checks each value, and the lists are read with `Count`
  and `Item(1..n)`, without an enumerator. `cleanup.ps1` checks a shortcut's `Arguments` for `$null` too. CI has no
  broken entries. The list functions read one such PC without an error; disable and read-back have not run there yet.
- **Variable names ignore case, and a fake's `$global:X` is also the script's top-level `$x`:** the library's
  `$folders` replaced a fake's `$global:Folders`. A Linux test compares the names.
- **A test replaces one of optimize.ps1's own helpers with `pc.run(helpers=...)`**, which goes in after the real ones.
  Anything defined before the script is overwritten by it. The task fakes are COM-like objects below `Get-TaskRoot`;
  the real test has its own folder and replaces the name match, so it never touches the runner's OneDrive tasks.
- **Tests inject a failure with a function named like the cmdlet** (functions win), or with a fake
  `ShopPcAccount` / `ShopPcSystem` class defined first: the scripts skip `Add-Type` when the type exists. The registry
  goes to the test's own HKCU key. The real-account tests put Winlogon and the LSA secret back and compare them.
  cleanup.ps1's app commands are always fakes, so a real removal is unproven in CI. Its shortcuts are real `.lnk` files
  on the test's own desktops. When a case reads one through the shell, Windows' shell caches can appear in the fake
  ProgramData (`Microsoft\Windows\Caches`): only that folder is ignored. Keep each check in its own assert: pytest
  showed the shortcut's (equal) bytes, but the list of files was what failed. The skill's check of allowed sites is run from SKILL.md (`<!-- notification sites -->`).
- **A fake cannot prove a Windows ID (#148).** The hibernate-timeout GUID had one wrong character in the script and in
  the fake, so every test passed. The first real run failed on both hibernate timeouts (`-1` = Windows has no such
  setting). Check every power GUID against `powercfg /aliases` in a real Windows test. Another test reads all three
  settings of `$idle` through the real API and refuses `-1`: correct GUIDs in the wrong pair would fail there.
  **A `-1` for hibernate in an old snapshot means that the old value was not saved:** never restore it. The plan that
  was active before should still have its own value, because only High performance was changed (not tested).
- **180 s is the limit in run-settings.sh, not in Shell (#148).** Shell has no upper limit, and the gateway's read
  timeout is 3700 s. When time runs out, Shell kills the script's processes and the output is lost. Do not just raise
  it: that hides the cause and makes a run that hangs take longer. It also has to change together with the limits in
  cleanup.ps1 (100 s) and onedrive.ps1 (60, 120 and 150 s). The first slow run wrote its
  snapshot after about 85 s. The cause is not known. So each snapshot has `times` (local time, whole seconds): process
  start, script start, what the script adds (optimize: class compiled, values read) and snapshot folder ready.
  They do not cover the changes after the snapshot. run-settings.sh prints its own start time and the length of the call.
- **optimize.ps1 is right at the margin:** the next addition to it needs a split. onedrive.ps1 is apart for its own OK,
  time and later runs (`.claude/rules/shop-pc-onedrive.md`).
- **The scripts share their variables with settings-lib.ps1.** A new `$folders` in onedrive.ps1 would have replaced the
  library's list of open folder handles, and `Save-Snapshot` would have failed. A Linux test compares the names. Only
  `$times +=` is allowed.
- **Sources of the names in `$values` and `$tips` (checked 30.11.2026).** Reading a value back proves only that it was
  stored, not what it does.
  - Official: the 8 Edge policies (Microsoft's Edge policy pages), `CreateDesktopShortcutDefault` (EdgeUpdate policies),
    Chrome's `TranslateEnabled`, `DefaultBrowserSettingEnabled`, `PromotionsEnabled` and `FeedbackSurveysEnabled`
    (Chromium's YAML, none deprecated; the two others were checked before), and `DisableWindowsConsumerFeatures`,
    `AllowTelemetry` and `EnableFeeds` (Microsoft's "Manage connections from Windows operating system components to
    Microsoft services"). `Microsoft.OutlookForWindows` is in Microsoft's Outlook documentation.
  - Field-only, no official source found for the name and its key: `HideSCAMeetNow`, `VisualFXSetting`,
    `TaskbarAnimations`, `EnableTransparency`, `SearchboxTaskbarMode`, `ShowTaskViewButton`, `ShowCortanaButton`,
    `PeopleBand`, `ScoobeSystemSettingEnabled` and everything in `$tips`. The policy pages and one search found none.
    That does not prove that there is no source. `ScreenSaveActive` as a registry value was not looked up; the
    running session is set through the documented `SystemParametersInfo`.
- **`EnableFeeds` is written only below build 22000 (#190).** On Windows 11 (26100) the write was refused for an elevated
  administrator; the UCPD driver ran there (the likely cause, not proven). Do not stop UCPD or go around it. On Windows
  11 only the look at the screen shows whether there are Widgets.
- **`TASK_LOGON_TYPE` (step 9):** 1 = password, 6 = interactive token or password, 2 = S4U, 3 = interactive token,
  4 = group, 5 = service account, 0 = none. Only 1 and 6 can have a stored password.
- **RustDesk's password (`rustdesk.ps1`, the owner's exception of 8.12.2026, #141).** RustDesk 1.3.8 reads it only from
  `--password <value>` (`core_main.rs`): installed, and the process elevated or SYSTEM. The process stores it in its OWN
  config, then sends it over IPC to the running server, which stores it in the service's config
  (`ServiceProfiles\LocalService\...\RustDesk.toml`, hbb_common `patch()`). `Done!` = the IPC send worked, not the
  store: the script polls the config. The stored text is encrypted with a fixed nonce, so an equal text = the same
  password, and the server skips a write for an equal one (an unchanged config after `Done!` = OK with a NOTE). The CLI's
  own config (`%APPDATA%\RustDesk\config`) gets the same text first, so the service's must equal it. Over 128
  characters it stores an EMPTY password, so 127 is the limit. Only a top-level `password` counts: `[socks]` has one too.
  - It runs only when command lines are not recorded: the policy `ProcessCreationIncludeCmdLine_Enabled` not 1, OR the
    process-creation audit has no Success (`AuditQuerySystemPolicy` + `AuditQueryPerUserPolicy` for the account, error 2 =
    none; never `auditpol` text: localized). Sysmon (`SysmonDrv`, `Sysmon`, `Sysmon64`) or a running `Sense` refuses on
    their own. Not readable = not allowed (`Test-Key`: `Test-Path` may say false on a denied key, not measured).
  - **RustDesk logs its arguments** (`core_main.rs`: `main start args: {:?}` at info, before `--password` is handled;
    release builds log to `%APPDATA%\RustDesk\log\<first arg>\` at debug via flexi_logger). So `RUST_LOG=off`, and
    any file in that folder that is new and non-empty or changed size during the run fails it. Non-empty old files
    refuse before anything runs: they may hold a password, and flexi_logger renames the current log at start. By size, never by
    content: `{:?}` writes `\u{..}` for NBSP, soft hyphens and more, so a search for the value can miss it. The
    stand-in exe logs unless `RUST_LOG=off`, and one test removes that line as the control.
  - A denied registry key: `Test-Path` may say false (not measured), so every existence check uses `Test-Key`, which
    treats only ItemNotFound as absent (the audit key too). Tests
    deny `QueryValues` on their own HKCU key and put the rule back before the cleanup.
  - The config is read with `FileShare.ReadWrite`: RustDesk may hold it open for writing.
  - A RustDesk UI of the same account can copy the server's config over its own (`Data::SyncConfig` in ipc.rs). Then
    the account's text can be the server's old one: that gives FAILED (the server stores the new one), and a false
    OK only if the server also dropped the new one after `Done!`. Not measured.
  - The value reaches the exe only through `ShopPcRustDesk.SetPassword` (.NET, never a cmdlet), with Windows argument
    quoting in C#. Its output is printed with the value replaced by `***`.
  - The names end in `_RUSTDESK`, so a Windows password (`_SUCASNE` / `_NOVE`) is never sent to RustDesk, and back.
  - `ssh-lib.ps1` (lock, `Say`, `Stop-*`, `Get-Reason`, `Format-Time`) goes in front of autologon.ps1 and rustdesk.ps1;
    each sets `$S` (incl. `Compare`, the lock NOTE's advice) and `$LockName`. The Windows tests send lib + script too.
  - Unproven without a real PC: the real rustdesk.exe answer over ssh, that RUST_LOG=off keeps its log empty (the size check
    stays the guard), how long the server takes to store, and the real
    config text. CI uses a compiled stand-in with file version 1.3.8.

