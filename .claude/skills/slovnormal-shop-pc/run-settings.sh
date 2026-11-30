#!/bin/bash
# Not through env: the one on ubuntu-26.04 turns a closed stdout into /dev/null, and a lost result would look fine
set -euo pipefail
# Run one of the shop PC settings scripts through the MCP Shell (remoteos-call), in the signed-in user's session.
# Run it from the repo folder: remoteos-call reads ./.mcp.json.
#
#   run-settings.sh MACHINE optimize [SITE...]  optimize.ps1: performance, sleep, screen, taskbar, pop-ups, tips.
#                                               SITE (up to 5): https://host:port that may send notifications
#   run-settings.sh MACHINE keyboard            keyboard.ps1: Slovak first, English added
#   run-settings.sh MACHINE background [TEXT]   background.ps1: black with TEXT (default: the computer's name)
#   run-settings.sh MACHINE cleanup             cleanup.ps1: removes the listed apps (no undo: the owner's OK for
#                                               that PC first) and the Edge desktop shortcuts. The taskbar pins are
#                                               NOT VERIFIED, also after RESULT: OK
#   run-settings.sh MACHINE onedrive            onedrive.ps1: uninstalls this user's OneDrive, not its folders (its
#                                               own OK from the owner for that PC first)
#
# Exit: 0 = every setting was read back (the last line is "RESULT: OK, N settings read back"); 1 = the last
# line is "RESULT: FAILED (N): ..."; 2 = refused here, nothing was sent; 3, or anything else = no result line
# that matches the exit code: UNKNOWN, the script may have run, so look at the PC before running it again.
#
# The call gets 180 s. Shell has no upper limit, but when the time runs out it stops the script and all of its output
# is lost. A higher limit would only hide why a run is slow. The snapshot keeps the PC's own times.
LC_ALL=C
work='' sent=0 planned='' why='the script ended early' call_pid=''

# Every end goes through here, so a local error never looks like the PC's own answer
# shellcheck disable=SC2317,SC2329  # called by the trap (0.9 and 0.11 report it as different codes)
on_exit() {
    trap - EXIT
    trap '' INT TERM HUP
    if [[ -n $work ]]; then rm -rf -- "$work" || true; fi
    if [[ $sent -eq 1 ]]; then
        echo "info: the call started at $started (this computer) and took $((SECONDS - begun)) s" >&2 || true
    fi
    if [[ -n $planned ]]; then exit "$planned"; fi
    if [[ $sent -eq 0 ]]; then
        echo "REFUSED: $why; nothing was sent" >&2 || true
        exit 2
    fi
    echo "state UNKNOWN: no matching result line ($why). The script may have run, or may still be running:" \
        "look at the PC before running it again." >&2 || true
    exit 3
}

# The call's output is in a file, so what came before a signal is not lost. Bash's own printf, so a lost
# output is an error.
show_output() {
    output=$(< "$work/out")
    output=${output//$'\r'/}
    printf '%s\n' "$output"
}

# shellcheck disable=SC2317,SC2329  # called by the trap (0.9 and 0.11 report it as different codes)
on_signal() {
    trap '' INT TERM HUP
    why="a signal stopped it"
    if [[ -n $call_pid ]]; then
        kill "$call_pid" 2> /dev/null || true
        wait "$call_pid" || true
    fi
    if [[ $sent -eq 1 ]]; then show_output || true; fi
    exit 1 # on_exit turns it into 2 or 3
}
trap on_exit EXIT
trap on_signal INT TERM HUP
trap '' PIPE

die() {
    why=$1
    exit 1
}

[[ $# -ge 2 ]] || die "a machine and a choice are needed, see the top of this script"
machine=$1 choice=$2 text=''
[[ $machine =~ ^win-[a-z0-9-]+$ ]] || die "the machine must be a win-... name"
case $choice in
    optimize | keyboard | background | cleanup | onedrive) script=$choice.ps1 ;;
    *) die "the choice must be optimize, keyboard, background, cleanup or onedrive" ;;
esac
shift 2
# These go into PowerShell source, so nothing that could end the string is let through
if [[ $choice == optimize ]]; then
    [[ $# -le 5 ]] || die "optimize takes up to 5 sites"
    for site in "$@"; do
        # The port is required: in a browser policy, a site without one means any port
        # && inside one [[ ]]: the port is compared only after the match that fills BASH_REMATCH
        [[ ${#site} -le 100 && $site =~ ^https://[a-z0-9-]+(\.[a-z0-9-]+)*:([1-9][0-9]{0,4})$ &&
            ${BASH_REMATCH[2]} -le 65535 ]] || die "a site must look like https://host:port (up to 100 characters)"
    done
    text="$*"
elif [[ $# -gt 0 ]]; then
    [[ $# -eq 1 && $choice == background ]] || die "only background takes a text, and only optimize takes sites"
    text=$1
    [[ $text =~ ^[A-Za-z0-9-]{1,15}$ ]] || die "the text must be 1 to 15 letters, digits and dashes"
fi

here=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
for file in settings-lib.ps1 "$script"; do
    [[ -s $here/$file && -r $here/$file ]] || die "$file is missing, empty or not readable"
done
command -v remoteos-call > /dev/null || die "remoteos-call is not on the PATH"
body=$(cat -- "$here/settings-lib.ps1" "$here/$script")

umask 077
work=$(mktemp -d)
: > "$work/out"

# In the background + wait: a signal is handled at once, and the call is stopped before the script ends
rc=0
printf -v started '%(%T)T' -1
begun=$SECONDS
sent=1
remoteos-call "$machine" Shell "\$ShopMode = '$choice'; \$ShopText = '$text'
$body" --timeout 180 > "$work/out" &
call_pid=$!
wait "$call_pid" || rc=$?
call_pid=''
why="exit code $rc"
show_output

last=${output##*$'\n'}
ok='^RESULT: OK, [0-9]+ settings read back$'
failed='^RESULT: FAILED \([0-9]+\): .+$'
if [[ $rc -eq 0 && $last =~ $ok ]]; then planned=0; fi
if [[ $rc -eq 1 && $last =~ $failed ]]; then planned=1; fi
exit 1 # on_exit: the planned code, else UNKNOWN
