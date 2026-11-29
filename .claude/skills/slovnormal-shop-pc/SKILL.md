---
name: slovnormal-shop-pc
description: The full setup of a Slovnormal shop PC (pokladňa, Pekárova žena or Farmárske fajnoty), from the enroll line to the checks after the restart. Use when the owner adds a new predajňa/pokladňa PC ("pridaj počítač", "link na github pre pc predajna ...") or asks whether such a PC is fully set up (RustDesk, optimization, rename, password, automatic sign-in).
---

# Slovnormal shop PC: the full setup

Owner, 29.11.2026: this list is written down so he never has to name the steps again. **Do every step
without being asked.** Start the PC's ticket with the checklist below and tick each line with its
evidence. "Added" means every line is done, not just the gateway entry. Examples: #137 (pjpoff), #138 (pjborzikff).

## Checklist (copy it into the PC's ticket)

- [ ] 1. Enroll line at the top of the ticket, URL sent to the owner
- [ ] 2. Grants confirmed with the owner
- [ ] 3. LAN address from mikrotik-pz
- [ ] 4. enroll-accept, Shell checked as every granted project
- [ ] 5. Health: disk, RAM, antivirus
- [ ] 6. Optimization + clean taskbar
- [ ] 6a. Sleep and hibernation off, read back
- [ ] 7. Copilot removed
- [ ] 8. RustDesk 1.3.8 + its own password
- [ ] 9. Windows password of `adminusr` changed
- [ ] 10. Old accounts checked
- [ ] 11. Automatic sign-in
- [ ] 12. Renamed to the shop code, restarted
- [ ] 13. Checked after the restart

## Steps

1. **Enroll line.** Put the README's `enroll.ps1` line in the ticket body, at the top, and send the owner the
   ticket URL (he copies it in that PC's browser). Never the `install.ps1` line: it does not register the box.
   Wait in the background on `remoteos-gateway enroll-list`.
2. **Grants.** Ask the owner in one question. pjpoff and pjborzikff got devbridge, david3 and remoteos-mcp.
   gk gets a PC only if the owner says so. david3 is a manual consumer:
   `remoteos-gateway allow david3@subdev <machine>`, then ask airuleset for the subdev config entry (airuleset
   confirms with the owner itself) and check david3's `initialize` 200 in the access log (`grep -a`).
3. **Address.** Ask mikrotik-pz; never scan the LAN. The shop standard is `10.78.<shop>.10` (static lease). The PC
   may register on a temporary lease: use the final address (`--url http://<ip>:8092/mcp`).
4. **Accept.** `remoteos-gateway enroll-accept <ref> --name win-<shop>-pokladna --org slovnormal --projects
   devbridge,remoteos-mcp`. Then run a Shell `hostname` as each granted project (devbridge from its own account).
5. **Health.** Disk model, `HealthStatus`, `disk` event 7 (bad block) count for 7 days, RAM, free space, the
   antivirus that really runs (an ESET entry can be a leftover). Bad blocks: tell the owner, no chkdsk or
   defrag, back up first, replace the SSD.
6. **Optimization + taskbar.** Read the old values and put them on the ticket. Check that OneDrive is not signed
   in (signed in = ask first, it may be the backup). Then run `optimize.ps1` through Shell (timeout 115 s):
   High performance, no sleep or hibernation, WSearch/SysMain/DiagTrack off, no OneDrive or Edge autostart,
   Edge background off, no animations or transparency; no weather/news, search box, Task View, Cortana,
   People or Meet Now. It restarts explorer. OCR the screen: no weather or news. Leave PORTOS eKasa alone.
   Other Store apps (Solitaire, Xbox...) are removed only if the owner says so. Farmárske fajnoty (FF) shops
   get NO wallpaper.
   **6a. Sleep off (owner, 29.11.2026).** A sleeping pokladňa cannot be reached. `optimize.ps1` turns sleep and
   hibernation off; read them back afterwards (`powercfg /q SCHEME_CURRENT SUB_SLEEP`): sleep and hibernate are 0
   for both AC and DC, and there is no `C:\hiberfil.sys`. The screen may still turn off.
7. **Copilot.** Read the `Microsoft Copilot` uninstall key (HKLM WOW6432Node): run its `copilot_setup.exe` with
   the key's arguments + `--force-uninstall` (exit 19 = removed; check that the key is gone), then set
   `HKLM\SOFTWARE\Policies\Microsoft\Windows\WindowsCopilot` `TurnOffWindowsCopilot`=1. Check that Edge,
   WebView2, Chrome and PORTOS are still installed.
8. **RustDesk.** The official 1.3.8 release exe from GitHub: check the size against the release and the signer
   (`CN=PURSLANE`; the status reads `UnknownError` on these PCs, refuse `HashMismatch` and `NotSigned`), run
   `--silent-install`. Check: service Running/Automatic, `rs-ny.rustdesk.com:21116` reachable, `--get-id`. Its
   own password per PC: `airuleset.py secret request RUSTDESK_<SHOP>_PW --ttl 3600 --persist
   ~/.config/remoteos-gateway/rustdesk-<shop>.pw`, then `rustdesk.exe --password` through `secret exec`
   (`Done!`). Put the ID on the ticket and in the report. Delete the downloaded exe.
9. **Windows password of `adminusr` is always changed** (owner, 29.11.2026). The PC comes with the old
   technician's password; a `PasswordLastSet` from the onboarding day does NOT prove it was changed. First check
   what depends on it: services and tasks with their own account, IIS pools, COM `RunAs`, EFS files, and how
   PORTOS runs. Say which password each form field wants: ask for the CURRENT and the NEW one in ONE form
   (`secret request --ttl 3600 <SHOP>_SUCASNE <SHOP>_NOVE`, no `--persist`). The owner's own sheet may hold the
   current one (mikrotik-pz keeps it): never read it and never ask a peer for the value. Change it old->new
   with the step 11 command, which also sets the automatic sign-in. Run it BEFORE removing other
   administrators in step 10. An admin reset is only the last resort below.
   `adminusr` has "User may not change password" on (`net user adminusr`), so the change fails with error 5. Windows
   refuses to turn it back on while `adminusr` is the only enabled administrator (error 1322, seen on pjborzikff
   after `agrobranisko` was removed). Tell the owner BEFORE the change that it may stay off, and pass `unlock` only
   with his OK. Never enable another administrator just to get around it.
   If nobody knows the current password (pjpoff): stop after a refused value, do not try more. Check what a
   reset could lose (Credential Manager, certificates with private keys, EFS, PIN, the Chrome/Edge `Login Data`
   size, services and tasks; counts and sizes only), tell the owner that saved browser passwords and sign-ins
   may go, and only with his OK for that PC run `set-autologon.sh <ip> - <SHOP>_NOVE reset`. The reset does not
   need "User may not change password" lifted.
10. **Old accounts.** List the enabled local accounts, the administrators (`net localgroup Administrators`:
    `Get-LocalGroupMember` fails on an orphaned SID), and what runs as each account (services, tasks). Show the
    owner each account that is not `adminusr`, and remove it only after he says yes to that account. Refuse if
    it has a profile or anything still runs as it (disabled OneDrive tasks do not count). Old profile folders
    (`C:\Users\<name>`) are data: never delete them without his OK. Check shares too (pjpoff had `C:\Users`
    shared to Everyone): report them, do not change them.
11. **Automatic sign-in.** The MCP server starts only when `adminusr` signs in, so without this a restarted PC
    stays unreachable. The owner approved it on pjborzikff and pjpoff knowing that anyone at the PC then has
    an administrator account; for another PC, ask. Only ONE form can be open at a time. With the values from
    step 9, run (one `secret exec` per name, nested; `A` = `~/devel/airuleset/airuleset.py`):
    `python3 $A secret exec <SHOP>_SUCASNE -- python3 $A secret exec <SHOP>_NOVE --
    .claude/skills/slovnormal-shop-pc/set-autologon.sh <ip> <SHOP>_SUCASNE <SHOP>_NOVE`.
    Without the last argument it only sets the sign-in, with the current password. Expect `password changed`
    and `autologon=1 ... readable password in registry=False`. A wrong current password prints `REFUSED ...
    nothing was changed`. Do not put the password in an argument or in the registry, and do not use
    Sysinternals Autologon (it takes the password as an argument). After a later change, run it again.
12. **Rename + restart.** First check SSH with dev1's key (`ssh -o BatchMode=yes adminusr@<ip> hostname`), domain
    membership, shares and SMB sessions, and services under a local account. `Rename-Computer -NewName <shop>`
    (e.g. `pjborzikff`). The restart needs the owner's OK for that PC each time; with a failing disk, back up the
    data first. Set up automatic sign-in (step 11) before the restart, so the same restart proves it.
13. **After the restart.** The new hostname, MCP `/health` back WITHOUT anyone signing in (this proves step 11),
    RustDesk running with the same ID, devbridge Shell, PORTOS installed, the settings from step 6 kept, and
    Copilot not back.

Passwords never go in chat, tickets, this repo or arguments: only `airuleset.py secret request` / `secret exec`.
