---
paths:
  - ".claude/skills/slovnormal-shop-pc/onedrive.ps1"
  - ".claude/skills/slovnormal-shop-pc/SKILL.md"
  - "tests_windows/test_shop_pc_onedrive.py"
---

# onedrive.ps1 (#148): gotchas

The common rules are in `shop-pc-scripts.md`.

- **Its own script, not part of `cleanup.ps1`:** it needs its own OK from the owner, its own time and its own later runs.
- **A call that times out can end the uninstaller partway.** `run_child` runs `taskkill /F /T`, and `Start-Process` makes
  the uninstaller a child of PowerShell. After a normal end of the script, nothing ends it, and it does not hold the
  reply's pipes. Both are tested for real through `run_child`, with a copy of cmd.exe. Starting it outside the process
  tree was rejected: it needs another way to start it as the right user in the right session, and another way to get
  its exit code, for something that happens only when the call overruns. So the script leaves time instead, and
  the skill says that the uninstaller can be ended and what to do then.
- **The limits are seconds since PowerShell started (`$times[0]`),** not since the script's first line: start until 60,
  wait until 120, count until 150. The clock is read once, then a `Stopwatch` counts, so a clock that changes later
  does nothing. A negative age at the start stops the run, and the wait is never longer than 120 s. The last 30 seconds
  are for Python's start before PowerShell, which nothing here measures, and for the end. The limits are checked
  between steps. One slow call, for example to CIM, can still overrun. They are a margin, not proof.
- **What is left decides, never the exit code.** On two PCs the uninstaller returned -2147219813 although everything was
  gone. `Start-Process` gives no exit code in 5.1 unless `Handle` was read first. After the uninstaller ends, the
  script looks again for up to 30 seconds. An `OneDriveSetup.exe` of any user counts as left.
- **The first snapshot stays the one to compare with.**
  - It is saved only when every check has passed, right before the start. A refused run leaves none, so a refusal never
    becomes the first snapshot.
  - A run that ends with OK saves `<snapshot>.done`. Until then, every later run uses that snapshot, also when OneDrive
    is already gone. Without this, a rerun after a folder failure or a timeout said "it was not installed": a false OK.
  - A folder difference saves `<snapshot>.changed`. Later runs fail because of that file, so nobody can clear the
    failure by adding a file. It is taken out of `$made`, so a refused run does not remove it.
  - A count that ran out of time saves nothing: a later run can still count. A first snapshot that cannot be read, or has
    missing data, stops the run.
  - Only the number of entries is compared, not their content.
  - It holds the user's SID. Another SID, none, or more than one snapshot without a `.done` file stops the run, also
    when OneDrive is gone. Otherwise another user's run could mark it as done: a false OK. The owner is checked in
    every such file, before "more than one" and "cannot be used", which would lead to another case of the skill.
  - While OneDrive is still there, a folder that is not in the first snapshot stops the run. Snapshots are never merged.
  - These rare cases only stop the run. How one can end is the owner's decision in the skill (step 6e, (a) to (c)), and
    the script has no code for it.
- **A folder with the reparse flag (0x400) anywhere inside stops the run.** Links and some cloud folders have the same
  flag. Not going into them gave a false OK when something inside was lost. They are neither followed nor classified.
  Files with the flag are only counted. Windows can hide the flag of cloud folders from a program, so an unflagged cloud
  folder is counted like a normal one.
- **Accounts:** `UserEmail`, `UserCID` or `cid` in any account key stops it, also when empty. Business accounts can use
  other values, so "none found" does not prove that nobody is signed in. `UserFolder` alone does not stop it. This is
  the last check before the snapshot, because somebody can sign in while the folders are counted.
- **Paths:** `GetFullPath` expands 8.3 names that exist; one that still has `~1` is refused. So is a link anywhere on the
  way. `GetAttributes` tells "not there" from "cannot be read"; `Test-Path` and `Directory.Exists` do not.
- **The command:** the forms seen in the field are accepted: with or without quotes, two spaces before `/uninstall`,
  spaces at the end, and `/uninstall  /removeonedrive` (per-user build 26.213, 10.12.2026). Nothing else may follow: the
  step runs elevated, and an unknown switch could delete the user's files. The script starts the file itself with the
  registered arguments, never the command text. No official source for `/removeonedrive` was looked up: the folder count is the
  only check of it. A missing command has its own text, because nobody changed one there.
- **A newer build's leftovers count (`Get-NewerPrograms`, `Get-UpdateTasks`), and the script never removes them.** Seen on
  that build: `OneDrive.Sync.Service.exe` still running, `OneDriveStandaloneUpdater.exe`, the tasks `Reporting` and
  `Standalone Update`. So the first run there ends with FAILED, the person follows (b), and the next run gives the OK. A
  task belongs to another account only when its name ends with that account's SID; one without a SID counts, as
  `(account unknown)`; the per-machine updater task is not this user's. The tasks come from the reader in `settings-lib.ps1`; its error text is replaced, because it can
  hold more than our own words.
- **The lock covers only the setup file.** `FileShare.Read` keeps it unchanged from the signature check until the start.
  Other files in its folder, such as DLLs that it loads, are neither locked nor checked: a program of the same user
  could change them. It is let go after the start, because the uninstaller removes itself.
- **Processes:** `GetOwnerSid` says whose OneDrive it is. Another user's does not count. An unknown owner does. A process
  can end between the list and that question, so the script looks for its process ID again, and only an empty answer
  means that it is gone. An error there is an error.
- **Only our own error texts are printed, before and after the start** (`Get-SafeText`, `Invoke-Safe`; `throw 'text'` =
  `RuntimeException`). Others can hold a private path, so only their type is printed. A new call in section 2 or 3
  goes through `Invoke-Safe`, because `Invoke-Apply` and `Write-Result` print an error's text.
- **It is right at the command's length margin**, like optimize.ps1: the next addition needs a split.
- **Unproven without a real PC:** the real uninstaller under this script (its time, exit codes, leftovers, its start
  while locked, and whether it starts a helper outside its own process tree), what is left after it was ended partway,
  how long everything takes on a slow PC, and links or cloud files in a real OneDrive folder.
