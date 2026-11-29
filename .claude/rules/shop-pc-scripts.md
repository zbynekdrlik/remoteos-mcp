---
paths:
  - ".claude/skills/slovnormal-shop-pc/*"
  - "tests/test_shop_pc_wrapper.py"
  - "tests/test_shop_pc_settings.py"
  - "tests_windows/shop_pc_harness.py"
  - "tests_windows/test_shop_pc_*.py"
---

# The shop PC scripts (#141): gotchas

- **The repo is public: nothing about a customer goes in these files.** The account and the address are parameters.
- **A password by variable name = `/proc/$$/environ`, never `${!name}`.** Indirect expansion also reaches
  bash's parameters (`-`, `1`, `RANDOM`) and the script's own variables: `unlock` sent a literal `-` as the new
  password, with exit 0. A name regex alone does not stop that, so the name must also end in `_SUCASNE` / `_NOVE`. /proc holds the environment from before the first assignment.
- **The result contract.** autologon.ps1 sets its state to UNKNOWN before each call that changes something,
  and reports a change before its next read. Its last line is `RESULT: OK <mode>`, `RESULT: REFUSED` (nothing changed) or
  `RESULT: FAILED`. The wrapper takes only a line that matches the exit code; anything else is
  `state UNKNOWN` (exit 3). Keep both sides in step.
- **Every end of the wrapper goes through `on_exit`:** without a planned code it is 2 before sending and 3 after,
  never 1 (that is the PC's own answer). ssh runs in the background + `wait`, so a signal stops it first. SIGPIPE is
  ignored, so a closed output becomes an error, and the PC's output is printed with bash's `printf`: the `cat` on
  ubuntu-26.04 exits 0 with a closed stdout. `set +xv` comes first: an inherited trace prints the values.
- **A run knows only its own changes.** An earlier run can have ended between the change and the store. So with the
  sign-in on, the script asks Windows whether it accepts the stored secret (`CheckStored`, once per run).
- **One run at a time:** `Global\remoteos-shop-pc-account` is held from the first line to the result, `check` too,
  and released in a `finally`. Without it, a `check` after UNKNOWN reported the old state and OK while the first run
  still changed the password. A refused run reads nothing and never says "nothing was changed". Any account can make a
  `Global\` name first, so one that already exists must belong to Administrators/SYSTEM alone. A killed run's lock is
  taken over (`AbandonedMutexException`) before anything is read. A run that has not started yet has no lock: hence
  the skill's 2 minutes.
- **`Get-SignInState` is on, possibly or off:** our account with a domain that is not this computer is `possibly` (an
  old computer name). It is `off` only when Windows resolves `domain\user` to another SID. `possibly` counts as on.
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
  Keep the joined text under 30 000 characters. A new setting that can be just a registry value goes in `$values`.
- **Folders and files in ProgramData only through `Get-ProtectedFolder` / `Save-ProtectedFile`.** The folder is made
  with its rights in one call. One that is already there must have them, checked on an open handle that blocks a
  swap. It is never taken over: a handle opened before keeps its rights. The names are new on purpose, because the
  first desktop.ps1 took an existing folder over. A file gets its own owner and rights too.
- **A background snapshot is a copy of the file, not its path.** Windows overwrites `Transcoded*` too. A COM method
  passes an `int[]` as a SAFEARRAY, so `GetMonitorRECT` takes a struct, and `IDesktopWallpaper` must list its
  methods in order.
- **desktop.ps1:** the Slovak language is never MOVED to first place (that could change the display language). The
  screen size comes from `GetDeviceCaps(118/117)`: `Screen.Bounds` is scaled in a process that is not DPI-aware.
  With an image set, `BackgroundType` is 0 (1 is a solid color).
- **Check a browser policy in the vendor's own source before adding it:** Chromium's
  `policy_definitions/**/<Name>.yaml` (`deprecated: true`) and Microsoft's Edge policy pages.
- **cp437 (the CI page) has no `ž`:** a test that looks for a leaked password compares its ASCII part (`core()`).
- **`VisualFXSetting` is only the dialog's choice.** The effects are `SystemParametersInfo` values. Power
  values come from powrprof, because `powercfg /q` is localized and can hide settings.
- **Tests inject a failure with a function named like the cmdlet** (functions win), or with a fake
  `ShopPcAccount` / `ShopPcSystem` class defined first: the scripts skip `Add-Type` when the type exists. The registry
  goes to the test's own HKCU key. The real-account tests put Winlogon and the LSA secret back and compare them.
