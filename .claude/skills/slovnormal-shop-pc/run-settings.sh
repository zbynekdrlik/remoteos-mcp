#!/usr/bin/env bash
set -euo pipefail
# Run one of the shop PC settings scripts through the MCP Shell (remoteos-call), in the signed-in user's session.
# Run it from the repo folder: remoteos-call reads ./.mcp.json.
#
#   run-settings.sh MACHINE optimize            optimize.ps1: performance, sleep, taskbar, browser pop-ups
#   run-settings.sh MACHINE keyboard            desktop.ps1: Slovak first, English added
#   run-settings.sh MACHINE background [TEXT]   desktop.ps1: black with TEXT (default: the computer's name)
#
# Exit 0 = every setting was read back ("RESULT: OK"), 1 = see the FAILED lines, 2 = refused here; any other
# code is remoteos-call's own (README "Scripts"): the script may have run, so look before running it again.
LC_ALL=C

die() {
    echo "REFUSED: $1; nothing was sent" >&2
    exit 2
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
body=$(cat -- "$here/settings-lib.ps1" "$here/$script")
exec remoteos-call "$machine" Shell "\$ShopMode = '$choice'; \$ShopText = '$text'
$body" --timeout 180
