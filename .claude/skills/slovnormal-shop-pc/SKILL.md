---
name: slovnormal-shop-pc
description: The full setup of a Slovnormal shop PC (pokladňa), from the enroll line to the checks after the restart. Use when the owner adds a new predajňa/pokladňa PC ("pridaj počítač", "link na github pre pc predajna ...") or asks whether such a PC is fully set up (RustDesk, old remote access, optimization, screen, notifications, preinstalled apps, OneDrive, taskbar, keyboard, background, browser pop-ups, rename, password, automatic sign-in).
---

# Shop PC: the full setup

The owner asked for this list so he never has to name the steps. **Do every step without being asked**, and
ask for each OK it names. Start the PC's ticket with the checklist and tick each line with its evidence.
"Added" means every line is done, not just the gateway entry.

**This repo and its tickets are PUBLIC.** Never put these in a ticket, a commit, a PR, this skill or a script:
shop, PC or account names, addresses, RustDesk IDs, shares, or what is weak on a PC. In public, write "done,
read back". Facts go only to the owner, or into a private file on dev1 (`~/.claude/work-products/`, 0600).
Passwords never go in chat, files, tickets or arguments: only `airuleset.py secret request` / `secret exec`.

Placeholders: `<ip>`, `<account>` (the PC's admin account, always a parameter), `<shop>` (the shop code),
`<SHOP>` (the same for secret names, letters, digits and `_` only).

## Checklist (copy it into the PC's ticket)

- [ ] 1. Enroll line at the top of the ticket, URL sent to the owner
- [ ] 2. Grants and OKs confirmed with the owner (the automatic sign-in OK too)
- [ ] 3. Final address confirmed
- [ ] 4. enroll-accept with the approved grants, then `allow` for manual consumers, Shell checked for each
- [ ] 5. Health: disk, RAM, antivirus
- [ ] 5a. Leftover remote access listed to the owner, the approved ones removed and checked
- [ ] 6. Sites allowed to send notifications checked with the owner, then `optimize`: optimization, search and other
  taskbar extras off, browser pop-ups, site notifications, password saving and Windows tips off, `RESULT: OK`
- [ ] 6a. Idle sleep and hibernation off, the screen never turns off, no screensaver, read back
- [ ] 6b. Keyboard: Slovak first, English added, `RESULT: OK`
- [ ] 6c. The owner's OK for that PC to remove apps, then `cleanup`, `RESULT: OK` (or the recorded exception in step 6c):
  - [ ] Preinstalled apps on the list removed, the kept apps still there
  - [ ] Edge desktop shortcuts gone (or the recorded exception), Edge still installed
- [ ] 6d. Taskbar pins: no Edge, Microsoft Store, Mail or Outlook, every other pin still there. Unpinned by hand and seen in a
  screenshot of only the taskbar (the script never proves this)
- [ ] 6e. The owner's OK for that PC to uninstall OneDrive, then `onedrive`, `RESULT: OK` (or his recorded decision to
  keep it installed, or his recorded exception in step 6e)
- [ ] 7. Copilot removed
- [ ] 8. RustDesk 1.3.8 (hash checked), service running, ID given to the owner privately
- [ ] 8a. SSH host key pinned, `check` mode OK
- [ ] 8b. RustDesk's own password: `rustdesk-check` OK (command lines are not recorded), then `rustdesk`, `RESULT: OK`
- [ ] 9. Windows password of the admin account changed
- [ ] 10. Old accounts checked
- [ ] 11. Password expiry read, automatic sign-in set
- [ ] 12. Renamed to the shop code, restarted
- [ ] 13. Checked after the restart, password expiry read again
- [ ] 14. Background with the shop code (only a shop type without its own wallpaper), `RESULT: OK`

## Steps

1. **Enroll line.** Put the README's `enroll.ps1` line at the top of the ticket body and send the owner the
   ticket URL (he copies it in that PC's browser). Never the `install.ps1` line: it does not register the box.
   Wait in the background on `remoteos-gateway enroll-list`.
2. **Grants and OKs, in one question.** Which projects and manual consumers may reach the PC: only what the
   owner names, never the grants of an earlier PC. Ask for the **automatic sign-in OK now**, before any
   password work, and say that anyone at the PC then has an administrator session. Step 9 depends on it.
3. **Address.** Ask mikrotik-pz; never scan the LAN. The PC may register on a temporary lease: use the final
   address (`--url http://<ip>:8092/mcp`).
4. **Accept, then allow.** `remoteos-gateway enroll-accept <ref> --name win-<shop>-pokladna --org slovnormal
   --projects <the approved projects>`. Only AFTER it, for each approved manual consumer:
   `remoteos-gateway allow <consumer> <machine>` (before it, the machine is unknown and `allow` refuses it).
   Then ask airuleset for the consumer's config entry and check its `initialize` 200 in the access log
   (`grep -a`). Run a Shell `hostname` as each granted project, from its own account.
5. **Health.** Disk model, `HealthStatus`, `disk` event 7 (bad block) count for 7 days, RAM, free space, and
   the antivirus that really runs (an installed entry can be a leftover). Bad blocks: tell the owner, no
   chkdsk or defrag, back up first, replace the disk.
   **5a. Leftover remote access.** List every third-party remote-control program (VNC, TeamViewer, AnyDesk...):
   its uninstall key, service, process, listening ports and inbound firewall rules (write down each rule's exact
   `Name` and program path). **Never read its configuration or password.** Show the owner the list privately and
   remove only what he OKs for that PC. Run the program's own uninstaller silently, then check that its
   uninstall key, service, process and listening port are all gone. Remove only its own firewall rules: by the
   program path, or by the exact names written down before, never by a name pattern. Report leftover files and
   leave them. RustDesk and our own agent stay.
   The firewall rules of a program that was removed earlier belong to this step too, even when nothing else of it is
   left. List them the same way (exact `Name` and program path, and whether that program file is still there). Remove
   only the exact rules that the owner OKs, then check that they are gone and no other rule changed.
6. **Optimization + taskbar + browser pop-ups + tips.** Check that OneDrive is not signed in (signed in = ask first, it may be the
   backup). `optimize` turns OneDrive's autostart and its scheduled tasks off, long before step 6e. So ask the owner
   BEFORE this step whether OneDrive must stay usable on that PC. If yes, do not run `optimize`: it has no choice for
   OneDrive. Tell him that; step 6 stays open until he decides.

   **First, which sites may send notifications now?** The script blocks site notifications, also on sites that a
   user allowed. Run this read-only check through Shell as one script. It prints the allowed sites of the
   signed-in user's Chrome and Edge and nothing else from the profiles. It also prints the policy lists
   `NotificationsAllowedForUrls` and `NotificationsBlockedForUrls` from both hives (HKLM = machine, HKCU = user).
   **What it cannot see:** other Windows users, policies that come from the cloud (browser or account management), and
   a browser started with a custom `--user-data-dir`: look for that in the shortcut that starts the shop's app.
   `chrome://policy` and `edge://policy` show what a browser really uses. Treat what they show as private too.

   <!-- notification sites -->
   ```powershell
   $ErrorActionPreference = 'Stop'
   # A .NET JSON error holds the whole file, so only fixed text is printed: no error text and no path
   $bad = 0
   try {
       # Not ConvertFrom-Json: it stops at large files and at names that differ only in case
       Add-Type -AssemblyName System.Web.Extensions
       $json = New-Object Web.Script.Serialization.JavaScriptSerializer
       $json.MaxJsonLength = [int]::MaxValue
       $json.RecursionLimit = 1000
       $local = [Environment]::GetFolderPath('LocalApplicationData')
   } catch { 'NOT COMPLETE: the check could not start'; exit 1 }
   foreach ($browser in 'Google\Chrome', 'Microsoft\Edge') {
       $files = @()
       try {
           $data = Join-Path $local "$browser\User Data"
           if (Test-Path -LiteralPath $data) {
               foreach ($folder in (Get-ChildItem -LiteralPath $data -Directory)) {
                   $file = Join-Path $folder.FullName 'Preferences'
                   if (Test-Path -LiteralPath $file) { $files += $file }
               }
           }
       } catch { $bad++; "${browser}: the profiles could not be listed" }
       $read = 0
       foreach ($file in $files) {
           try {
               $sites = @()
               $node = $json.DeserializeObject([IO.File]::ReadAllText($file))
               foreach ($name in 'profile', 'content_settings', 'exceptions', 'notifications') {
                   if ($node -isnot [Collections.IDictionary]) { throw 'shape' }
                   if (-not $node.ContainsKey($name)) { $node = @{}; break }
                   $node = $node[$name]
               }
               if ($node -isnot [Collections.IDictionary]) { throw 'shape' }
               foreach ($site in $node.Keys) {
                   $entry = $node[$site]
                   if ($entry -isnot [Collections.IDictionary]) { throw 'shape' }
                   if (-not $entry.ContainsKey('setting')) { continue }
                   if ($entry['setting'] -isnot [int]) { throw 'shape' }
                   if ($entry['setting'] -eq 1) { $sites += $site }
               }
               $read++
               foreach ($site in $sites) { "${browser}: allowed: $site" }
           } catch { $bad++; "${browser}: one profile could not be read" }
       }
       "${browser}: profiles read: $read"
       foreach ($where in @('machine', 'HKLM:\SOFTWARE\Policies'), @('user', 'HKCU:\SOFTWARE\Policies')) {
           foreach ($list in @('allowed', 'NotificationsAllowedForUrls'), @('blocked', 'NotificationsBlockedForUrls')) {
               try {
                   $path = "$($where[1])\$browser\$($list[1])"
                   if (Test-Path -LiteralPath $path) {
                       $key = Get-Item -LiteralPath $path
                       foreach ($name in $key.GetValueNames()) {
                           "${browser}: $($list[0]) by $($where[0]) policy: $($key.GetValue($name))"
                       }
                   }
               } catch { $bad++; "${browser}: a policy list could not be read" }
           }
       }
   }
   if ($bad) { "NOT COMPLETE: $bad part(s) could not be read"; exit 1 }
   'COMPLETE: every part was read'
   ```

   Only exit code 0 with the last line `COMPLETE: ...` is a full answer. After `NOT COMPLETE` or anything else, do not run
   `optimize`. A browser may just be writing a file, so run the check once more; if it still fails, tell the owner.
   Never print a profile file or an error about one to find out why: it holds private browser data.

   Show the owner privately only those sites and ask which of them the shop's app uses. An empty list does not
   prove that the app needs none, so ask about the app itself too. Never put a site in the repo or a ticket. Give
   each site that he OKs to the script as `https://<host>:<port>` (up to 5). The port is required because a policy
   entry without one allows any port; the `,*` at the end of a listed site is not part of it. No wildcards. Then,
   from the repo folder:

   ```bash
   .claude/skills/slovnormal-shop-pc/run-settings.sh <machine> optimize                        # no allowed site
   .claude/skills/slovnormal-shop-pc/run-settings.sh <machine> optimize https://<host>:<port>  # only with his OK
   ```

   **Give the same sites in every later run.** The script reads the same four kinds of lists (allowed
   and blocked, in both hives, for Chrome and Edge). It stops before any change if an allowed entry was not given,
   or if sites were given and **any** blocked entry exists: it does not work out which sites a pattern covers. It
   names only the registry keys. The check above shows the entries: show them to the owner. The script
   never changes the user's (HKCU) lists or a blocked list.
   **Entries are compared as exact text.** Another format (`https://host`, `[*.]host`, a trailing slash, other
   capital letters) counts as a different entry, and the script does not accept it as a site. Only with the owner's OK
   for that entry: save it, remove it, then pass the approved `https://<host>:<port>`. If it stays:
   - An **allowed** entry that was not given, or has another format, stops **every** run, also one without sites.
     None of the settings in this step are applied then, not even power and screen.
   - A **blocked** entry stops only runs with sites.
   If such an entry must stay, that is the owner's decision, and step 6 stays open. Never remove an entry that
   somebody else manages.

   It saves the old values, and which ones were absent, to a new file in `%ProgramData%\remoteos-shop-pc-snapshots\` (only
   Administrators and SYSTEM can read or write it; it stays on the PC; if saving fails, nothing is changed). It applies everything and restarts explorer, then
   prints each line only after reading the setting back. Success = exit code 0 and `RESULT: OK, N settings read
   back`. `RESULT: FAILED (n): ...` (exit 1) lists what did not stick: fix the cause, do not tick the line.
   **A `FAILED task` line with `enabled is False`** and state 2 (queued) or state 4 (running) means that the task is
   off but has not ended yet. Wait until it ends by itself, then run `optimize` again. Never force a task to stop.
   `the scheduled tasks could not be read (<folder>)` names the folder that failed, or says `connecting`. Before the
   snapshot, no setting was changed, so run it once more. If it fails again, step 6 stays open: keep the line in the
   PC's private file and tell the owner. After the changes it is a `FAILED task` line: nothing proves that those tasks
   are off. **A OneDrive task that cannot be opened** was not disabled and stays `FAILED`: show its path to the owner
   privately, step 6 stays open. Never repair or delete a task entry for either.
   `run-settings.sh` itself checks that line: exit 2 = nothing was sent; **exit 3 or anything else = UNKNOWN**. Then:
   1. Check that no run is left. With `Get-CimInstance Win32_Process`, look for a `powershell.exe` whose `CommandLine`
      has `$ShopMode =`, except the check's own `$PID`. Print only the number and the process IDs, never the command
      lines. An error, or an empty `CommandLine`, is no proof. After `onedrive`, no `OneDriveSetup.exe` may run either.
      If one is left, wait until it ends and check again. Do not stop it.
   2. Keep the FIRST snapshot: write its name into the PC's private file. It is the one with the original values. A
      later one can already have the new ones. If there is no new file after step 1, the run had not changed anything
      yet. Never delete or replace a snapshot.
   3. Only then run the same command again, with the same sites. For `onedrive`, step 6e says what comes first.

   **A slow run.** The call gets 180 seconds. Do not raise that: Shell has no upper limit, but a higher one only hides
   why a run is slow, and the wait for a run that hangs gets longer. When the time runs out, Shell ends the script and
   everything that it started, and all its output is lost. Fixed waits are about 16 seconds (the explorer restart). Instead, look at `times` in the
   snapshot, all in the PC's local time: PowerShell started, the script started, (only `optimize`: its class was
   compiled, all old values were read), and the snapshot folder was ready. `run-settings.sh` also prints when the
   call started and how long it took, but on this computer's clock. Compare the two only if both clocks agree. `times` does
   not cover the changes after the snapshot. The cause of the slow first run in the field (its snapshot came after
   about 85 seconds) is not known.
   **An old snapshot with `-1` for a hibernate timeout** (from version 0.7.0.dev72 or older): the script asked for a
   setting that does not exist, so the old value was not saved. `-1` is no setting: never restore it. The plan that
   was active before should still have its own value, because the script changed only High performance. That was
   not tested.
   **`... cannot be used (...)`** means that the snapshot or wallpaper folder was already there but is not safely
   ours (a link, a file, another owner or other rights). No setting was changed. Do not delete, repair or trust it:
   show it to the owner. A run that stops before its first change removes the files it made itself; a
   `left behind: <path>` line names one it could not remove. Folders from older scripts (`%ProgramData%\remoteos-shop-pc` and
   `%ProgramData%\remoteos-shop-background`) are no longer used. Leave them, and never restore values from them.
   It sets: High performance, no idle sleep or hibernation, a screen that stays on, no screensaver, WSearch/SysMain/DiagTrack off, no OneDrive or Edge
   autostart, Edge background off, no animations or transparency (`VisualFXSetting` alone changes only the
   dialog's choice, so the effects themselves are set and read back), and no weather/news, search box,
   Task View, Cortana, People or Meet Now. OCR the screen: no weather or news. Windows 11 refuses the
   news setting, so there the script leaves it out and this look is the only check: tell the owner if Widgets show.
   Leave the cash register software alone. Other Store apps change only if the owner says so. `Stop-Service -Force` also stops
   the services that depend on those three; the snapshot lists them.
   **Browser pop-ups.** The same script sets machine policies. Chrome: no translation offers, default-browser
   check, promotions or surveys. Edge: no translation offers, default-browser check, first-run page or
   recommendations. Both: site notifications blocked (`DefaultNotificationsSetting`=2) except on the sites given,
   and no offer to save passwords (`PasswordManagerEnabled`=0). Saved passwords stay and still work; nobody can save
   new ones. It never closes a browser, because the shop's app runs in one: the policies apply at the
   next policy refresh or browser restart (`HideFirstRunExperience` needs the restart). The browser then shows
   "Managed by your organization"; tell the owner that this is expected. Check the shop's app after its
   browser restarts. Chrome's four `PrivacySandbox*` policies are left out on purpose:
   Chromium's policy definitions mark them as deprecated (checked 29.11.2026).
   **Windows tips and suggestions** are off for the signed-in user (`ContentDeliveryManager` and
   `UserProfileEngagement` values that were used in the field). Security and print
   alerts stay on, and notifications as a whole are not turned off.
   **`CreateDesktopShortcutDefault`=0** (EdgeUpdate) only stops a desktop shortcut when Edge is installed later.
   Microsoft says it has no effect when Edge is already installed, so step 6c removes the shortcuts.
   `RemoveDesktopShortcutDefault` is not used: its value 2 also deletes shortcuts that people made themselves.
   **6a. Sleep.** A sleeping PC cannot be reached. The script sets the standby AND hibernate timeouts to 0 for
   AC and DC, then turns hibernation off, and reads all of it back. **Manual sleep is left as it is, on
   purpose:** someone who picks Sleep in the menu or presses the sleep button still puts the PC to sleep, and
   it stays unreachable until somebody wakes it. Tell the owner; hide that option only if he asks.
   **Screen.** The screen-off timeout is 0 (never) for AC and DC. The screensaver is off: `ScreenSaveActive` is `0` in
   the registry, and the running session is set and read back too. A locked PC has its own screen-off timeout, which
   this does not change.
   **6b. Keyboard.** `run-settings.sh <machine> keyboard` (same folder), while the shop's user is signed in. It
   puts the Slovak keyboard (`041B:0000041B`) first in the Slovak language, adds en-US (`0409:00000409`), keeps
   every other language, makes the Slovak keyboard the default input, and sets Left Alt+Shift to switch
   languages (Win+Space also works). It reads all of it back, including Preload, and checks that the display
   language did not change. If Slovak is not the first language, it changes nothing and says so: moving it could
   change the display language, so ask the owner. It only READS the sign-in screen's keyboard: tell the owner
   about a `WARNING` there.
   **6c. Preinstalled apps and the Edge desktop shortcuts.** First run this read-only list through Shell, while the
   shop's user is signed in. It prints which of the apps to remove this PC has, by their plain names:

   <!-- app list -->
   ```powershell
   $ErrorActionPreference = 'Stop'
   $plain = [ordered]@{
       'Microsoft.549981C3F5F10' = 'Cortana'
       'Microsoft.BingWeather' = 'Weather'
       'Microsoft.GetHelp' = 'Get Help'
       'Microsoft.Getstarted' = 'Tips'
       'Microsoft.Microsoft3DViewer' = '3D Viewer'
       'Microsoft.MicrosoftSolitaireCollection' = 'Solitaire Collection'
       'Microsoft.MixedReality.Portal' = 'Mixed Reality Portal'
       'Microsoft.SkypeApp' = 'Skype'
       'Microsoft.Wallet' = 'Microsoft Pay'
       'Microsoft.Windows.DevHome' = 'Dev Home'
       'Microsoft.WindowsFeedbackHub' = 'Feedback Hub'
       'Microsoft.WindowsMaps' = 'Maps'
       'Microsoft.Xbox.TCUI' = 'Xbox Live in-game windows'
       'Microsoft.XboxApp' = 'Xbox Console Companion'
       'Microsoft.XboxGameOverlay' = 'Xbox Game Bar plugin'
       'Microsoft.XboxGamingOverlay' = 'Xbox Game Bar'
       'Microsoft.XboxIdentityProvider' = 'Xbox sign-in'
       'Microsoft.XboxSpeechToTextOverlay' = 'Xbox speech to text'
       'Microsoft.YourPhone' = 'Phone Link (Your Phone)'
       'Microsoft.ZuneMusic' = 'Media Player or Groove Music'
       'Microsoft.ZuneVideo' = 'Films & TV'
   }
   $all = @(Get-AppxPackage)
   if (-not $all.Count) { throw 'Windows lists no app packages' }
   $count = 0
   foreach ($name in $plain.Keys) {
       if (@($all | Where-Object { $_.Name -eq $name }).Count) { $count++; "$($plain[$name]) ($name)" }
   }
   "$count of the listed apps are on this PC"
   ```

   Then ask for the **owner's OK for that PC**: show him privately the plain names that this list printed, and the kept
   apps. **`Microsoft.ZuneMusic` is Media Player on Windows 11** (newer versions on Windows 10 too; before that, Groove
   Music). It may be the PC's default player, so say that and ask whether the shop plays music or
   video on this PC. If he wants to keep an app on the list, do not run `cleanup`: it has no per-app choice.
   The Edge shortcuts then stay too. 6c stays open until the owner decides how to finish it: record "cleanup not
   run" and never call that OK.
   Removing an app can delete its **local data**, and that **cannot be undone** from a snapshot: the app comes back
   only from the Store, its data may not. Then, while the shop's user is signed in, run
   `run-settings.sh <machine> cleanup`.
   - **Apps.** For the signed-in user only, it removes the packages with the exact names on the list, never a
     framework or non-removable one. It saves the full names first. Then it checks each name on the list and that
     each kept app that was there before is still there (Calculator, Photos, Store, Mail, the new Outlook, OneNote,
     Sticky Notes, People). A `FAILED app` line says what is `still installed` and what is `gone`. After 100 seconds,
     counted from before the first package list, it starts no new removal: `not tried` means run it again. The call
     has 180 seconds: the rest is a margin for a removal that has started, not proof. One that hangs
     gives UNKNOWN. Windows can still install these apps for a new Windows user.
   - **Edge desktop shortcuts.** Only `Microsoft Edge.lnk` on the user's and the public desktop. The file is copied
     to the snapshot folder first. It is removed only if that copy opens the real `msedge.exe` with no arguments
     or only these, each at most once and in either order: a profile choice (`--profile-directory=...`) and exactly
     `--source-shortcut-location=desktop`. It must also still equal the copy. The comparison and the removal use one file
     handle that blocks writes and renames. Anything else can open the shop's app, and a link is never followed: it
     stays, with a `FAILED` line, so ask the owner. The policy from step 6 has no effect on these shortcuts.
   - **Exception for a shortcut that must stay.** It applies only when the owner approves each kept shortcut for that
     PC. **The only `FAILED` lines** are then the ones for those shortcuts (at most two, one per desktop), and each says
     both `it is still there` and `so it was not removed: ask the owner`. With any other `FAILED` line there is no
     exception. The script still exits with 1 (`RESULT: FAILED (1)` or `(2)`). That is not `RESULT: OK`,
     so never call it OK. A shortcut line without both texts has no exception (for example a link to a real Edge
     shortcut, or a read-only file that Windows refuses to delete): the owner approves a manual fix, then run
     `cleanup` again. For a kept shortcut, record the exception: in the ticket only "shortcut kept, owner's exception", and
     the details (which desktop, what it opens) in the PC's private file on dev1. Then 6c can be ticked.

   Edge, Store, Mail and the new Outlook stay installed. The snapshot also has a record of the old taskbar settings. It is
   not a tested way to restore pins.

   **6d. Taskbar pins, by hand.** `cleanup` always prints
   `NOT VERIFIED taskbar pins (Edge, Microsoft Store, Mail or Outlook)` when it gets to the end, also with
   `RESULT: OK`: it neither changes nor checks them. No supported method that can be checked afterwards was found. `IStartMenuPinnedList` also answers OK for an item that was not pinned, and no
   documented call was found that unpins another app's normal pin. A missing `.lnk` file or a text search of the
   `Favorites` value proves nothing. Do not edit `Favorites`, do not set a layout policy (it can change the shop's
   own pins), and do not use a script to unpin.
   The new Outlook app can be there in place of Mail, and its pin is called "Outlook". It counts as the mail pin: unpin
   it, but keep the app. If it could be the Outlook from Office, or the shop uses it, ask the owner first.
   Do this by hand:
   1. Take a screenshot of **only the taskbar**: `DisplayInventory` gives the screen's origin and size, then `Zoom`
      with `coords="screen"` takes the strip along its edge. Note every pin privately.
      If the shop works in a full-screen remote desktop, that is the SERVER's taskbar: never click there. Look after
      the restart, before that window opens.
   2. For each of Edge, Microsoft Store, Mail and Outlook that is pinned: right-click its icon (`Click` with
      `coords="screen"`), look at the menu with `Zoom` on just that area, and choose "Unpin from taskbar" (in the PC's
      language). Never choose anything that closes a window: the shop's app may run there. If an app is running, its
      icon stays until it closes, so look again after the restart.
   3. Take the same screenshot again. Those pins are gone and **every other pin** is still there. Only then tick
      6d. If an icon is unclear or another pin is missing, do not tick it and tell the owner.

   **6e. OneDrive.** It needs the owner's own OK for that PC; the OK for `cleanup` does not cover it. If he wants to
   keep OneDrive, do not run `onedrive`: record "OneDrive kept, owner's decision" in the ticket and the reason in the
   PC's private file. Then 6e can be ticked. "Kept" means only that it stays installed: after `optimize` (step 6), its
   autostart and scheduled tasks are off. Tell him that. This decision is possible only before the first run:
   after one that started, go by its result. With his OK, and while the shop's user is signed in, run `run-settings.sh <machine> onedrive`.
   It uninstalls only this user's own OneDrive, with its own uninstaller. The folders are never touched.
   - **What stops it** (nothing is started, `no setting was changed`):
     - An account key has `UserEmail`, `UserCID` or `cid` (also an empty one). None of them does not prove that nobody
       is signed in: ask the owner too. A leftover `UserFolder` alone does not stop it. A signed-in account may
       be the backup: never sign it out for this.
     - Desktop, Documents or Pictures are inside OneDrive. Or the path of one of them, of a OneDrive folder or of the
       uninstaller has a link or cloud folder, or is not the full name. Any link or cloud folder inside a OneDrive
       folder stops it too: what is inside one would not be counted. Do not remove or change that folder for this.
     - It is installed for all users (an uninstall entry in HKLM). The script never removes that.
     - `its uninstall command is not the expected one`, a missing uninstaller, or no valid signature of Microsoft
       Corporation. The command must be exactly this user's `OneDriveSetup.exe` in its version folder. It has more than one form:
       `/uninstall`, or `/uninstall /removeonedrive` (newer builds). Nothing else may follow. It is started with
       the arguments that are registered. The lock and the signature check cover only the setup file, not other
       files in its folder.
     - `its uninstall command is missing`: something of OneDrive is left, but Windows has no uninstall command for it.
       The line names what is left. That is not an unexpected command: see (b).
     - `OneDriveSetup.exe` already runs.
     - `the scheduled tasks could not be read`: run it once more. If it stays, 6e stays open, also when the line comes
       after the uninstall: tell the owner. Never repair or delete a task entry for this. `optimize` names the folder.
     - The first snapshot cannot be used, there is more than one, or nothing proves that it is from this user. The
       script checks the owner of every snapshot without a `.done` file, and names another user's first. Or
       OneDrive is still there, and one of its folders is not in the first snapshot. Never add that folder to it.
     - `not tried`: the run was too slow or the clock changed, so run it again. It says nothing about the folders.
     - `an unexpected error (<type>): not covered here`: only the type is printed, because its text can hold a
       private path. None of the cases below fits it: remove nothing by hand and show the owner the line.
   - **No exception for an unexpected command or a bad signature.** Somebody may have changed the program. Do not run
     anything from that folder by hand. Step 6e stays open, also if the owner wants to keep OneDrive: tell him
     privately and find the cause first.
   - **Any other stop** also keeps 6e open. Show the reason to the owner. If he then decides to keep OneDrive, and no run
     has started the uninstaller, record it as above. A first snapshot means that a run may have started it: then
     only (a), (b) or (c) below can apply.
   - **The result.** The exit code alone proves nothing: on two PCs the uninstaller returned -2147219813 although
     OneDrive was gone. The script prints the code. What is left decides: the uninstall entry, `OneDrive.exe`, the
     autostart, this user's process and any `OneDriveSetup.exe`. Of a newer build also `OneDrive.Sync.Service.exe` and
     `OneDriveStandaloneUpdater.exe` (process or file) and the user's `Reporting` and `Standalone Update` tasks. Another
     user's OneDrive process or task does not count, but a process of an unknown user or a task without an account in
     its name is a failure. If everything was already gone, it is OK.
   - **A newer build leaves some of these behind** (seen 10.12.2026), so `still there` is to be expected there. Tell the
     owner that when you ask for his OK for 6e, and ask him at the same time for the repair plan in (b). Tell him also
     that its command has `/removeonedrive`, for which no official source was looked up: the count of the folders would
     show a loss only afterwards.
   - **The folders.** The script compares the number of entries of each folder with the first snapshot. The same number
     does not prove that the contents are the same. Any difference is a failure, and a later run never clears it,
     even if the number is the same again. Step 6e then stays open, see (a). Never delete or change the snapshot, its
     `.changed` or its `.done` file.
   - **The time.** Counted from when PowerShell started, the uninstaller starts only until second 60, is waited for until
     second 120, and the folders are counted until second 150. If the script ends normally, an uninstaller that still
     runs goes on (`still running`): wait until no `OneDriveSetup.exe` runs, then run `onedrive` again.
   - **A call that runs out of its 180 seconds can end the uninstaller partway** (exit 3): Shell ends the script and
     everything that it started. Then:
     1. Check that no run is left, as after any exit 3 (step 6), and that no `OneDriveSetup.exe` runs. Do not stop
        one that runs: wait.
     2. Keep every file in the snapshot folder.
     3. Then run `onedrive` again. It finds the first snapshot itself and compares with it, also when OneDrive is
        already gone. If there is no snapshot, the first run had not started the uninstaller.
     4. If it is refused because only parts of OneDrive are left, step 6e stays open. Do not delete the rest, start
        the uninstaller by hand or install OneDrive again: tell the owner.
   - **(a) A folder difference, and OneDrive is otherwise gone.** An exception is possible only for that PC. The last run
     must print `removed OneDrive`, and its only `FAILED` line must be `FAILED OneDrive folders: its folders are not as
     in the first snapshot`, without `could not be read back`. Show the owner privately which folders differ, and let
     him review them. Only if he then approves it, record "OneDrive removed, folder difference reviewed, owner's
     exception" in the ticket and the details in the private file. Then 6e can be ticked, but the result is never OK.
     Keep the snapshot and its `.changed` file: every later run fails again, and that is correct.
   - **(b) Only partly removed** (after a run that may have started the uninstaller, and the next run cannot finish it, or
     `its uninstall command is missing` in any run).
     Step 6e stays open until the owner approves a repair plan for that PC, it is done, and its result is checked: the
     entry, program, autostart, this user's process, any `OneDriveSetup.exe` and the rest of a newer build are gone. Then
     run `onedrive` again. It still compares the folders with the first snapshot, so (a) or (c) can come after it.
     The plan is known when the line names nothing but `OneDrive.Sync.Service.exe`, `OneDriveStandaloneUpdater.exe` and the
     two tasks. When only these are left, no account is signed in (as above) and no `OneDriveSetup.exe` runs:
     1. End the process or processes that the line names, only this user's.
     2. Delete the tasks that it names, only those whose name ends with this user's SID, through `Schedule.Service` (`DeleteTask` on the task's folder).
     3. Delete the files that it names, only these two names, in `%LOCALAPPDATA%\Microsoft\OneDrive` and its version
        folders. Never touch a `OneDrive` folder in the user's profile: his files are there.
     4. Then run `onedrive` again. Without a first snapshot it says `it was not installed`: there was no first snapshot to
        compare the folders with, so tell the owner that they were not checked.
     For anything else that is left, also a task with `(account unknown)`, there is no ready plan.
   - **(c) The first snapshot cannot be used, or there is more than one.** Then nothing can prove that the folders are
     unchanged. Tell the owner that. Keep every file, and never make a new first snapshot, choose one of them or add a
     `.done` file. Step 6e stays open until he makes a separate decision for that PC and you record it ("OneDrive: first
     snapshot not usable, folders not proven, owner's decision"). That is never OK. Before he decides, check privately
     what is left of OneDrive. If it is still there, do not uninstall it: he can only decide to leave it as it is. If
     only parts are left, (b) applies too.
   - **None of these hides** a bad signature, an unexpected command or another user's snapshot: then 6e stays open. A
     snapshot that can be read and has no `user` or another one counts as another user's, also when there is more than
     one snapshot: (c) does not apply. That user's uninstall may not be finished: tell the owner. Do not move, change
     or delete it. A snapshot that cannot be read belongs to (c), and nothing proves whose it is: tell him that too.
   - The tray icon can stay after the uninstall until the mouse moves over it. The script does not change that.
   - A `FAILED end mark` line means that the run is not finished for the script: run `onedrive` again.
7. **Copilot.** Read the `Microsoft Copilot` uninstall key (HKLM WOW6432Node): run its `copilot_setup.exe` with
   the key's arguments + `--force-uninstall` (exit 19 = removed; check that the key is gone), then set
   `HKLM\SOFTWARE\Policies\Microsoft\Windows\WindowsCopilot` `TurnOffWindowsCopilot`=1. Check that Edge,
   WebView2, the other browsers and the cash register software are still installed.
8. **RustDesk 1.3.8.** Download the official release exe into a NEW, EMPTY folder and compare its SHA-256
   BEFORE running it. Run this as one script through Shell:

   ```powershell
   $ErrorActionPreference = 'Stop'
   $ProgressPreference = 'SilentlyContinue'
   [Net.ServicePointManager]::SecurityProtocol = [Net.ServicePointManager]::SecurityProtocol -bor [Net.SecurityProtocolType]::Tls12
   $dir = Join-Path $env:ProgramData ('rustdesk-' + [Guid]::NewGuid().ToString('N'))
   New-Item -ItemType Directory -Path $dir | Out-Null
   icacls $dir /inheritance:r /grant '*S-1-5-32-544:(OI)(CI)F' '*S-1-5-18:(OI)(CI)F' | Out-Null
   if ($LASTEXITCODE -ne 0) { throw "icacls: $LASTEXITCODE" }
   $exe = Join-Path $dir 'rustdesk-1.3.8-x86_64.exe'
   Invoke-WebRequest -UseBasicParsing -OutFile $exe -Uri 'https://github.com/rustdesk/rustdesk/releases/download/1.3.8/rustdesk-1.3.8-x86_64.exe'
   $hash = (Get-FileHash -LiteralPath $exe -Algorithm SHA256).Hash
   if ($hash -ne '283557E80EE96139C66400B5302B33ACAD09CB00F88333660DB3E1D977ABF9AB') { throw "REFUSED: SHA-256 $hash, the file was not run" }
   $signature = Get-AuthenticodeSignature -LiteralPath $exe
   "SHA-256 ok; signature: $($signature.Status), $($signature.SignerCertificate.Subject)"
   if ('HashMismatch', 'NotSigned' -contains "$($signature.Status)") { throw 'REFUSED: signature, the file was not run' }
   Start-Process -FilePath $exe -ArgumentList '--silent-install'
   ```

   **What the hash proves.** It was computed on dev1 on 29.11.2026 from that GitHub release URL (22,251,648
   bytes). GitHub publishes no digest for this asset and the release has no checksum file. So a match proves
   that this PC got the same bytes GitHub served us that day. It does not prove that RustDesk's own build or
   release account was sound, or that the file had not been replaced between February 2025 and that day. The
   size, the signer's name or an `UnknownError` signature status prove less, so none of them replaces the hash.

   Check: the service is Running and Automatic, `rs-ny.rustdesk.com:21116` is reachable, and `--get-id` answers
   (give the ID to the owner privately). Then delete the download folder.

   Its password is set in step 8b, after the host key (8a).

   **8a. SSH host key (before any password).** Read the PC's public host key over MCP, the channel that is
   already trusted (never with `ssh-keyscan`: that trusts whoever answers), and keep it in its own file:

   ```bash
   mkdir -p ~/.config/remoteos-shop-pc
   remoteos-call <machine> Shell 'Get-Content -Raw "$env:ProgramData\ssh\ssh_host_ed25519_key.pub"' \
       > ~/.config/remoteos-shop-pc/<shop>.pub
   S=.claude/skills/slovnormal-shop-pc/set-autologon.sh
   K=~/.config/remoteos-shop-pc/<shop>.pub
   $S check <ip> <account> "$K"
   ```

   `set-autologon.sh` accepts only that key (its own known_hosts, `StrictHostKeyChecking=yes`). `check` changes
   nothing: it proves the SSH login and prints the password dates, the expiry, the policy's maximum password
   age, "User may change password" and Winlogon. It must end with `RESULT: OK check`. It
   shows only the state **now**: it cannot tell whether an earlier run changed the password. When the automatic sign-in is on for the
   account, `check` also asks Windows once whether it accepts the stored secret (a wrong one counts as one bad
   sign-in, so do not repeat it needlessly). If it does not, `check` ends with `RESULT: FAILED` and a `WARNING`:
   SSH works, but do not restart the PC before `signin` (or a `-signin` mode) ends with OK. If the host key does not
   match later, stop and find out why: never read it again just to get past the error.
   **8b. RustDesk's own password (the owner's exception of 8.12.2026).** RustDesk 1.3.8 takes a permanent password
   from a script only as `rustdesk.exe --password <value>` (its source reads none from stdin, a file or the
   environment; the internal named pipe and `--import-config` are undocumented, never use them). While it runs, the
   password is in that process's command line. The owner allows this, and only on a PC that does not record command
   lines. Each PC gets its own password, made with `secret request` under a name that ends in `_RUSTDESK`, never in
   chat, a file or a ticket. The value goes only through `secret exec` and ssh's stdin to the pinned host key (8a),
   never in an argument on dev1. `rustdesk.ps1` runs it on the PC and does these checks first, reading only:
   - RustDesk is `%ProgramFiles%\RustDesk\rustdesk.exe`, version 1.3.8, and the `RustDesk` service runs that file.
   - **Command lines are not recorded:** the policy `ProcessCreationIncludeCmdLine_Enabled` (under
     `HKLM\Software\Microsoft\Windows\CurrentVersion\Policies\System\Audit`) is not 1, or the audit setting of the
     process-creation subcategory `{0CCE922B-69AE-11D9-BED3-505054503030}` has no Success, neither for the PC nor
     for the account itself (read through Windows' audit API, not `auditpol` text). Either one is enough; if neither
     can be read, it refuses. It also refuses when Sysmon is installed or the Defender for Endpoint sensor (`Sense`)
     runs, or when that cannot be read: both record command lines on their own. A renamed Sysmon is not found. It
     never changes any of these settings. If it refuses, change nothing and tell the owner.
   - **RustDesk's own log:** RustDesk 1.3.8 writes its arguments, the password too, to
     `%APPDATA%\RustDesk\log\password\` of the account before it handles `--password`. So the script starts it with
     `RUST_LOG=off`, and anything written to that folder during the run makes it FAILED (only the file name is
     printed): it may hold the password. Tell the owner at once, and delete the file only with his OK. Non-empty files there from an earlier run refuse the run (and
     `rustdesk-check`): they may hold an older password in plain text. Tell the owner; delete them only with his OK.
   - Then it starts `rustdesk.exe --password` itself (no cmdlet gets the value, so PowerShell's own logging cannot
     record it). Only RustDesk's answer `Done!` counts. RustDesk then stores the password in the service's config
     (`%SystemRoot%\ServiceProfiles\LocalService\AppData\Roaming\RustDesk\config\RustDesk.toml`), encrypted.
     rustdesk.exe also stores the same encrypted text in the account's own RustDesk config first, so the read back
     is: the service still runs, and the service's config holds exactly that text (another password = FAILED), and
     whether it changed in this run. No value, length or hash is printed. The same password again ends OK with a
     `NOTE`. Both configs hold the password encrypted with a key from the PC itself: an administrator of the PC
     can read it back, as with any RustDesk password.

   ```bash
   A=~/devel/airuleset/airuleset.py
   S=.claude/skills/slovnormal-shop-pc/set-autologon.sh
   K=~/.config/remoteos-shop-pc/<shop>.pub
   $S rustdesk-check <ip> <account> "$K"   # reads only; it must end with RESULT: OK rustdesk-check. Record it.
   ```

   `rustdesk-check` ends OK only when `rustdesk` would be allowed. Record its `STATE config written` line: after an
   UNKNOWN, only a later `rustdesk-check` that changed it shows that the password changed. Then run `rustdesk` (the
   command is in "The password commands" below). It uses the same exit codes as the account modes (the table
   there), with one difference for 3: wait 2 minutes, then run `rustdesk-check` and compare its `config written`
   with the recorded one. It does not show which password is set: run `rustdesk` again with the same name (the
   same password gives a `NOTE`).
9. **The admin account's Windows password is always changed.** A `PasswordLastSet` from the onboarding day does
   NOT prove that it was. First check what depends on it: services and tasks with their own account, IIS pools, COM
   `RunAs`, EFS files, and how the cash register software runs.
   **The task check (also for step 10).** Use Task Scheduler's COM interface, not `Get-ScheduledTask`: one broken
   entry can make that fail for every task.
   - Run it in an elevated Shell and check that it is elevated: `IsInRole` of the current `WindowsPrincipal` for
     `[Security.Principal.WindowsBuiltInRole]::Administrator` must be True. Even then, a list without errors holds
     only the tasks that this account can see. Say so to the owner; it does not prove that there are no others.
   - Connect `New-Object -ComObject Schedule.Service` and go through every folder: start at `GetFolder('\')`, read
     `GetTasks(1)` (hidden tasks too), then do the same for each of its `GetFolders(0)`. Read each list with `Count`
     and `Item(1)` to `Item(Count)`. A failed read of a property is only `$null` in PowerShell.
   - For each task, read `Path`, `Definition`, its `Principal`, and that one's `UserId` and `GroupId`. A listed task
     may not open: one had a name, a path, `Enabled` and `State` 3, but `GetTask` failed with 0x80070002 and its
     `Definition` was empty. So `Enabled` and `State` do not prove that a task can be opened, or who it runs as.
   - For each task whose `UserId` is this account, read its principal's `LogonType` too. **1 or 6**: the task can have a
     stored password, and it would stop working after the change. If it is 1 or 6, or cannot be read, stop until the owner
     approves a plan to update that task (who enters the new password, and how the task is tested). 2 and 3 have
     no stored password, but these tasks still count in step 10. Any other value is unknown: the list is not complete.
   - Exactly one of `UserId` and `GroupId` must have a value. Both empty, or both set: the list is not complete.
   - Convert each `UserId` to a SID and compare SIDs, never names: one account can be written in several ways. If it
     is already a SID, use it as it is. One that cannot be converted may be this account: the list is not complete.
   - Group tasks are a separate list for the owner: they can run as any member who is signed in.
   - With any error, or a missing `Count`, item, `Path`, `Definition` or `Principal`, the list is **not complete** too.
     Then nothing proves that no task uses the account: do not ask for a password, do not change or reset one, and
     tell the owner. Never repair or delete a task entry to get past this.
   - **Exception for a task that cannot be opened.** Only for an entry that was listed with its path, when its
     `Definition` or `Principal` cannot be read. Never for a folder or list that cannot be read, or for any other
     problem in this check. Show the owner the entry's path privately, and say that its account is unknown and that a
     stored password there could break. Go on only with his exception for that PC and that entry (one for each entry).
     In the ticket, write only "task check not complete, owner's exception", never "check complete". The path goes
     into the PC's private file. Without it, step 9 stays open, and steps 11 to 14 stay open too: step 11 would store
     the old password, step 12 needs step 11 to come back after the restart, and 13 and 14 come after that restart.

   Go on only after a complete check (or with that exception for each such entry and no other problem), and with an
   approved plan for each task that can have a stored password. Ask for the CURRENT and the NEW password in ONE
   form that says which is which (`secret request --ttl 3600 <SHOP>_SUCASNE <SHOP>_NOVE`, no `--persist`). Never
   read the owner's own password list, and never ask a peer for a value. Run the change BEFORE step 10.
   **Record a check right before each change or reset** (also before each retry): run `check`, and save its whole
   `STATE PasswordLastSet: now ...` line in the PC's private file on dev1. After an UNKNOWN, only that line can
   show whether the password changed, and it still does not show which password works. Without it the password stays UNKNOWN. Use the mode table below: a mode ending in `-signin` **only with the sign-in OK from step 2**, else the plain one.
   - **The current password is known:** `change-signin` (or `change`).
   - **The account has no password** (`check` says `PasswordLastSet: now never`, and nobody ever types one at the PC):
     `first-signin` (or `first`), with `-` as the current password. It is the user's own change, so saved sign-ins
     survive. Windows is asked first: an account that has a password is refused with nothing changed. Ask the owner
     only for the new password.
   - **"User may not change password" is on:** `check` shows it, and the plain change refuses with nothing
     changed. Tell the owner BEFORE asking for his OK that the setting can stay off for good, **even when the
     password change then fails:** it is lifted first, and Windows may refuse to put it back. Measured only on
     GitHub's windows-latest (PowerShell 5.1): it refused for an administrator account although another one was
     enabled (1322, "Cannot remove the last Administrator"). Other Windows versions are not measured. Use
     `change-unlock-signin` (or `change-unlock`) only with that OK. A `NOTE` or `FAILED` line reports it. Never enable or remove another administrator, or change groups, to get around it.
   - **Nobody knows the current one:** stop after one refused value, do not try more. Check what a reset could
     lose (Credential Manager, certificates with private keys, EFS, PIN, the size of the browsers' `Login Data`,
     services and tasks; counts and sizes only). Tell the owner that saved browser passwords and sign-ins
     may be lost. Only with his OK for that PC use `reset-signin` (or `reset`). It needs no unlock.
   - The automatic sign-in is already on, **or may be on** (Winlogon names this account with a domain that is not
     this computer, e.g. its name from before a rename): a password-only mode is refused, because it would leave
     the old secret, and `check` does not end with OK. Do not restart. If it **may be**
     on, first show the owner privately which account and domain Winlogon names, confirm that `<account>` is the
     one that should sign in, and get his OK: `signin` and every `-signin` mode replace that setting. Then use
     the `-signin` mode.
10. **Old accounts.** List the enabled local accounts, the administrators (`net localgroup Administrators`:
    `Get-LocalGroupMember` fails on an orphaned SID), and what runs as each account (services, tasks). Show the
    owner privately each account that is not `<account>`, and remove it only after he says yes to that account.
    For the tasks, run the task check from step 9 again, for each account. If that list is **not complete**, do not
    remove any account, also with an exception from step 9: tell the owner and record "not removed, check not
    complete". That alone does not close step 10. It can be closed only when there is no account to remove, or when the
    owner decides to keep each one (record that too).
    Refuse if it has a profile or anything still runs as it (disabled OneDrive tasks do not count). Old profile
    folders are data: never delete them without his OK. Check the shares too: report them to the owner
    privately, do not change them.
11. **Automatic sign-in** (only with the OK from step 2). The MCP server starts only when `<account>` signs in,
    so without this a restarted PC stays unreachable. First **read the expiry** with `check`: `STATE password
    expires` and the policy's maximum age. An expired password stops the automatic sign-in. If there is a date,
    tell the owner; change the expiry or the policy only with his OK. If step 9 used a `-signin` mode, this is
    already done: run `check` again (it must end with OK, so Windows accepts the stored secret). Otherwise run `signin` with the valid password. Never put the
    password in an argument or in the registry, and do not use Sysinternals Autologon (it takes the password
    as an argument). After any later password change, run a `-signin` mode again.
12. **Rename + restart.** Check domain membership, shares and SMB sessions, and services under a local account.
    `Rename-Computer -NewName <shop>`. The restart needs the owner's OK for that PC each time; with a failing
    disk, back up the data first. Never restart while any `STATE` line says UNKNOWN or a `WARNING` says not to.
    Set up step 11 before the restart, so the same restart proves it.
13. **After the restart.** The new hostname, MCP `/health` back WITHOUT anyone signing in (this proves step 11),
    RustDesk running with the same ID, a Shell as each granted project, the cash register software installed,
    the settings from steps 6, 6a and 6b kept (also the screen-off timeouts, the screensaver, site notifications and
    the allowed sites, and tips), the removed apps not back and the kept apps still there, no Edge desktop shortcut
    (except one with a recorded exception from step 6c), OneDrive not back (entry, program, process and autostart, and what a newer build leaves;
    except when the owner decided to keep it), its folders still there (or the recorded exception from step 6e),
    and, in a new screenshot of only the taskbar, no Edge, Store, Mail or Outlook pin and every other pin there. Also: the
    keyboard Slovak at the sign-in screen and in the session, removed remote access programs not back, and Copilot
    not back. Run `check` again and report `password expires` and the maximum password age, even when there is no
    limit.
14. **Background** (after the rename and its restart, so the default text is the new name). The shop type comes
    from the owner: a type with its own wallpaper keeps it, so skip this step. Any other type gets black with the
    shop code: `run-settings.sh <machine> background`, or with the text as the last argument. Nothing else
    ever sets it. First it copies the old picture, and Windows' own `Transcoded*` files, into
    the snapshot folder. Except with a recognised Spotlight (below), these stop it with no setting changed: a
    changing background, different backgrounds on the screens, an error of the Windows API, or a file it must copy
    that is there but too large or not readable. A missing picture reported by SPI or the API stops it too (a
    `Transcoded*` file does not prove that it is a copy of it). A picture missing only in HKCU gives a `WARNING`.
    A stop about what Windows shows says that the **cause is unknown**: it can also be a Spotlight that it does not
    recognise. It names the kinds of the two current paths (from HKCU and from SPI), not the paths. Ask the
    owner; do not call it a slideshow. **If the old picture is missing,** tell the owner that it cannot be
    restored. With his OK, an ordinary picture or a solid colour is set in Windows; then run the step again.
    **If the two sources disagree** (HKCU and SPI name different pictures, or only one of them names a picture),
    and it is not a recognised Spotlight, a `NOTE` says that the two sources disagree. The snapshot then has
    `mode: uncertain` and keeps what each source says. Its `exactPictureMayNotBeRestorable` is true for `uncertain`
    and Spotlight, and also when a picture was not copied. Tell the owner.
    **Windows Spotlight** is recognised by its folder, and then replaced whatever that API answers. Two things must
    hold: `HKCU\Control Panel\Desktop` `WallPaper` is in one of the two folders below the real LocalAppData and
    Windows folders that Spotlight was seen to use, and `SPI_GETDESKWALLPAPER` is also in one of them, is empty, or
    is exactly this user's `Themes\TranscodedWallpaper`. Anything else, also when only SPI is in such a folder, gets
    the checks above. The snapshot keeps `mode: spotlight`, both paths, the registry values, the API's answers and
    the pictures. A `WARNING` says how many pictures could not be copied (`notCopied` in the snapshot). **The exact
    picture may not be restorable** (the `NOTE` says so). A slideshow from such a folder looks the same and cannot
    be restored, and links are not resolved. Measured on two Windows 10 PCs (22H2): the HKCU `WallPaper` value was
    in those folders (one PC each) and `BackgroundType` was absent. `EnabledState` and the policy were read only
    after a change, so they prove nothing, and `EnabledState`=1 alone never counts. What SPI and the desktop
    wallpaper API answer with Spotlight on is not measured. Windows 11 and other builds are not measured either.
    It draws a PNG at the primary screen's real resolution and saves it under a
    new name (earlier ones stay) in `%ProgramData%\remoteos-shop-pc-wallpaper\`, which only Administrators and
    SYSTEM can write to. Black stays as the
    desktop color under it, and Windows Spotlight on the desktop is turned off, so it cannot bring a picture
    back. It reads back the path, the file, its rights, the color and the policy. Take a Snapshot to see it.

## The password commands, one per mode

One `secret exec` per name, nested. The names are arguments, the values never are. They must end in `_SUCASNE`
(the current password) and `_NOVE` (the new one); the new password is never taken from a `_SUCASNE` name.
RustDesk's own password ends in `_RUSTDESK`, so it is never taken for a Windows password, or the other way round. Run
these from the repo folder, and set all three variables in the same call as the command:

```bash
A=~/devel/airuleset/airuleset.py
S=.claude/skills/slovnormal-shop-pc/set-autologon.sh
K=~/.config/remoteos-shop-pc/<shop>.pub

# change: the password only
python3 "$A" secret exec <SHOP>_SUCASNE -- python3 "$A" secret exec <SHOP>_NOVE -- "$S" change <ip> <account> "$K" <SHOP>_SUCASNE <SHOP>_NOVE

# change-signin: the password, then the automatic sign-in
python3 "$A" secret exec <SHOP>_SUCASNE -- python3 "$A" secret exec <SHOP>_NOVE -- "$S" change-signin <ip> <account> "$K" <SHOP>_SUCASNE <SHOP>_NOVE

# change-unlock: the password only, lifting "User may not change password" (its own OK)
python3 "$A" secret exec <SHOP>_SUCASNE -- python3 "$A" secret exec <SHOP>_NOVE -- "$S" change-unlock <ip> <account> "$K" <SHOP>_SUCASNE <SHOP>_NOVE

# change-unlock-signin: the same, then the automatic sign-in
python3 "$A" secret exec <SHOP>_SUCASNE -- python3 "$A" secret exec <SHOP>_NOVE -- "$S" change-unlock-signin <ip> <account> "$K" <SHOP>_SUCASNE <SHOP>_NOVE

# reset: the new password without the current one (its own OK)
python3 "$A" secret exec <SHOP>_NOVE -- "$S" reset <ip> <account> "$K" - <SHOP>_NOVE

# reset-signin: the same, then the automatic sign-in
python3 "$A" secret exec <SHOP>_NOVE -- "$S" reset-signin <ip> <account> "$K" - <SHOP>_NOVE

# first: the first password of an account that has none
python3 "$A" secret exec <SHOP>_NOVE -- "$S" first <ip> <account> "$K" - <SHOP>_NOVE

# first-signin: the same, then the automatic sign-in
python3 "$A" secret exec <SHOP>_NOVE -- "$S" first-signin <ip> <account> "$K" - <SHOP>_NOVE

# signin: the automatic sign-in only, with the password that is valid NOW (after a change: <SHOP>_NOVE)
python3 "$A" secret exec <SHOP>_NOVE -- "$S" signin <ip> <account> "$K" <SHOP>_NOVE

# rustdesk: RustDesk's permanent password (step 8b, only after rustdesk-check ended OK)
python3 "$A" secret exec <SHOP>_RUSTDESK -- "$S" rustdesk <ip> <account> "$K" <SHOP>_RUSTDESK
```

| Exit | Last line | What to do |
|---|---|---|
| 0 | `RESULT: OK <mode>` | Done and read back. Read any `WARNING` or `NOTE` line too. |
| 1 | `RESULT: REFUSED` | This run changed nothing; the line above says why. |
| 1 | `RESULT: REFUSED`, `another run is active` | **The state is UNKNOWN:** REFUSED is only about this run; the other one may be changing it. Do not restart. Wait until it ends, then do the same as for exit 3. |
| 1 | `RESULT: REFUSED`, `the lock ... cannot be trusted` | Another account may have made the lock. The state is UNKNOWN: do not restart, tell the owner. |
| 1 | `RESULT: FAILED` | Read the stage and every `STATE` line: some steps may be done. |
| 2 | (the wrapper refused) | Nothing was sent: fix the arguments, the names or the host key file. |
| 3 | `state UNKNOWN` | The PC gave no result: the password may have changed, **or may still change**, because the script can still be running there. Do not retry or restart. **Wait 2 minutes:** a run that is only starting does not have the lock yet. That is a practical margin, not proof. If the PC slept or was heavily loaded, also check over MCP that no earlier SSH PowerShell is found (the command is below the table; it looks for `-EncodedCommand`). Then run `check`. **Only a `check` that got the lock counts:** it prints `STATE PasswordLastSet: now ...`. One that says `another run is active` does not. **Compare that `now` with the recorded check** (step 9): the same time = it had not changed when this check ran. Another time = the password was changed since then, but this does not show which password works: the new one is likely, not proven, so do not retry or reset. **If the automatic sign-in is approved** (step 2), run `signin` with the new password: it asks Windows first and changes nothing if Windows refuses it (a wrong one counts as one failed sign-in). Otherwise ask the owner. **Without a recorded check the password stays UNKNOWN:** ask the owner, do not guess and do not reset it to find out. A `NOTE` about a lock that was not released means that a run was killed. A missing `NOTE` proves nothing: Windows normally removes a killed run's lock. |
| anything else | any, or none | Also UNKNOWN: do the same. `secret exec` holds back the output until the end and has its own exit codes 1 and 2, so 1 or 2 **without** a `RESULT:` or `REFUSED` line is UNKNOWN too. |

The processes that an SSH run can have left (read only, no command lines shown; `$PID` leaves out the Shell's
own PowerShell, whose command line holds this text). **This is extra evidence, not proof:** an empty list only
means none found. The Shell must be elevated (the first line says `True`), or Windows hides other command lines. A
PowerShell whose command line is not readable is listed too: it may be the run. `sshd%.exe` (every
name that starts with `sshd`: newer versions also use `sshd-session.exe`) and `cmd.exe` are listed because an SSH
run starts PowerShell through them: compare the parent IDs and the start times. The SSH service's own
`sshd.exe` is normal, and the agent's own update can be listed too. Never stop one to find out:

```powershell
([Security.Principal.WindowsPrincipal][Security.Principal.WindowsIdentity]::GetCurrent()).IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)
Get-CimInstance Win32_Process -Filter "Name='powershell.exe' OR Name LIKE 'sshd%.exe' OR Name='cmd.exe'" |
    Where-Object { $_.ProcessId -ne $PID -and ($_.Name -ne 'powershell.exe' -or -not $_.CommandLine -or $_.CommandLine -match '-EncodedCommand') } |
    Select-Object Name, ProcessId, ParentProcessId, CreationDate, @{ n = 'CommandLineReadable'; e = { [bool]$_.CommandLine } }
```
