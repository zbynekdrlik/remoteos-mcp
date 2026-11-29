---
paths:
  - ".claude/skills/slovnormal-shop-pc/*"
  - "tests/test_shop_pc_wrapper.py"
  - "tests_windows/shop_pc_harness.py"
  - "tests_windows/test_shop_pc_*.py"
---

# The shop PC scripts (#141): gotchas

- **The repo is public: nothing about a customer goes in these files.** The account and the address are parameters.
- **A password by variable name = `/proc/$$/environ`, never `${!name}`.** Indirect expansion also reaches
  bash's parameters (`-`, `1`, `RANDOM`) and the script's own variables: `unlock` sent a literal `-` as the new
  password, with exit 0. A name regex does not stop that. /proc holds the environment from before the first assignment.
- **The result contract.** autologon.ps1 sets its state to UNKNOWN before each call that changes something,
  and reports a change before its next read. Its last line is `RESULT: OK <mode>`, `RESULT: REFUSED` (nothing changed) or
  `RESULT: FAILED`. The wrapper takes only a line that matches the exit code; anything else is
  `state UNKNOWN` (exit 3). Keep both sides in step.
- **`END` is the last stdin line:** base64 cut at a 4-character boundary still decodes, so without `END` a cut
  transfer could set half a password.
- **No password goes to a cmdlet or function as text:** module logging (event 4103) records the arguments,
  `ConvertTo-SecureString`'s too. Use .NET calls and `AppendChar`. `test_no_password_reaches_the_powershell_event_log`
  checks it, with a control that does leak.
- **ssh:** `HostKeyAlias` + its own known_hosts + `ControlPath=none` (a shared connection skips the key
  check) + `env -i` (no `SendEnv`). The test reads the real client's view with `ssh -G`, which never connects.
- **`Set-LocalUser` gives no number for "last administrator" (1322)**, only an `InvalidOperationException` with
  a localized text, so `Test-LastAdministrator` goes by the type too.
- **A script block sees the variables of the function that runs it, and names ignore case:** with a `$Name`
  parameter in `Invoke-Apply`, the caller's `$name` in the block was the label. It takes `$Label` / `$Work`.
- **`VisualFXSetting` is only the dialog's choice.** The effects are `SystemParametersInfo` values. Power
  values come from powrprof, because `powercfg /q` is localized and can hide settings.
- **Tests inject a failure with a function named like the cmdlet** (functions win), or with a fake
  `ShopPcAccount` / `ShopPcSystem` class defined first: the scripts skip `Add-Type` when the type exists. The registry
  goes to the test's own HKCU key. The real-account tests put Winlogon and the LSA secret back and compare them.
