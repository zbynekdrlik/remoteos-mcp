#!/usr/bin/env bash
set -euo pipefail
# Run one of the shop PC settings scripts through the MCP Shell (remoteos-call), in the signed-in user's session.
# Run it from the repo folder: remoteos-call reads ./.mcp.json.
#
#   run-settings.sh MACHINE optimize            optimize.ps1: performance, sleep, taskbar, browser pop-ups
#   run-settings.sh MACHINE keyboard            desktop.ps1: Slovak first, English added
#   run-settings.sh MACHINE background [TEXT]   desktop.ps1: black with TEXT (default: the computer's name)
#
# Exit: 0 = every setting was read back (the last line is "RESULT: OK, N settings read back"); 1 = the last
# line is "RESULT: FAILED (N): ..."; 2 = refused here, nothing was sent; 3, or anything else = no result line
# that matches the exit code: UNKNOWN, the script may have run, so look at the PC before running it again.
LC_ALL=C
sent=0 planned='' why='the script ended early'

# Every end goes through here, so a local error never looks like the PC's own answer
# shellcheck disable=SC2317,SC2329  # called by the trap (0.9 and 0.11 report it as different codes)
on_exit() {
    trap - EXIT
    trap '' INT TERM HUP
    if [[ -n $planned ]]; then exit "$planned"; fi
    if [[ $sent -eq 0 ]]; then
        echo "REFUSED: $why; nothing was sent" >&2 || true
        exit 2
    fi
    echo "state UNKNOWN: no matching result line ($why). The script may have run, or may still be running:" \
        "look at the PC before running it again." >&2 || true
    exit 3
}
trap on_exit EXIT
trap 'why="a signal stopped it"; exit 1' INT TERM HUP
trap '' PIPE

die() {
    why=$1
    exit 1
}

[[ $# -ge 2 ]] || die "a machine and a choice are needed, see the top of this script"
machine=$1 choice=$2 text=''
[[ $machine =~ ^win-[a-z0-9-]+$ ]] || die "the machine must be a win-... name"
case $choice in
    optimize) script=optimize.ps1 ;;
    keyboard | background) script=desktop.ps1 ;;
    *) die "the choice must be optimize, keyboard or background" ;;
esac
if [[ $# -gt 2 ]]; then
    [[ $# -eq 3 && $choice == background ]] || die "only background takes a text"
    text=$3
    # It goes into PowerShell source, so nothing that could end the string is let through
    [[ $text =~ ^[A-Za-z0-9-]{1,15}$ ]] || die "the text must be 1 to 15 letters, digits and dashes"
fi

here=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
for file in settings-lib.ps1 "$script"; do
    [[ -s $here/$file && -r $here/$file ]] || die "$file is missing, empty or not readable"
done
command -v remoteos-call > /dev/null || die "remoteos-call is not on the PATH"
body=$(cat -- "$here/settings-lib.ps1" "$here/$script")

rc=0
sent=1
output=$(remoteos-call "$machine" Shell "\$ShopMode = '$choice'; \$ShopText = '$text'
$body" --timeout 180) || rc=$?
why="exit code $rc"
output=${output//$'\r'/}
printf '%s\n' "$output" # bash's own: a lost output must be an error

last=${output##*$'\n'}
ok='^RESULT: OK, [0-9]+ settings read back$'
failed='^RESULT: FAILED \([0-9]+\): .+$'
if [[ $rc -eq 0 && $last =~ $ok ]]; then planned=0; fi
if [[ $rc -eq 1 && $last =~ $failed ]]; then planned=1; fi
exit 1 # on_exit: the planned code, else UNKNOWN
