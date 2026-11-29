#!/usr/bin/env bash
set -euo pipefail
# Usage, inside `airuleset.py secret exec`: set-autologon.sh <ip> <env var: current> [<env var: new> [unlock]]
# unlock: lift "User may not change password" for the change. It may stay lifted: only with the owner's OK.
# With a new password it changes it first (old->new). Values go to the PC on ssh's stdin only, never in an argv.
ip=$1; cur=$2; new=${3:-} unlock=${4:--}
[[ $unlock == - || $unlock == unlock ]] || { echo "the 4th argument is 'unlock' or nothing" >&2; exit 1; }
here=$(cd "$(dirname "$0")" && pwd)
[[ -n ${!cur:-} ]] || { echo "the current password ($cur) is missing" >&2; exit 1; }
[[ -z $new || -n ${!new:-} ]] || { echo "the new password ($new) is missing" >&2; exit 1; }
# The script itself comes as stdin line 1: as -EncodedCommand it would pass cmd.exe's 8191 characters.
boot='$l=[Console]::In.ReadLine(); & ([ScriptBlock]::Create([Text.Encoding]::UTF8.GetString([Convert]::FromBase64String($l))))'
enc=$(printf '%s' "$boot" | iconv -f UTF-8 -t UTF-16LE | base64 -w0)
{
    base64 -w0 "$here/autologon.ps1"; echo
    printf '%s' "${!cur}" | base64 -w0; echo
    if [[ -n $new ]]; then printf '%s' "${!new}" | base64 -w0; echo; else echo -; fi
    echo "$unlock"
} | timeout 90 ssh -o BatchMode=yes -o ConnectTimeout=8 -o StrictHostKeyChecking=accept-new "adminusr@$ip" \
    "powershell -NoProfile -EncodedCommand $enc" 2>/dev/null
