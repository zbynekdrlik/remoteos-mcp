#!/usr/bin/env bash
set -euo pipefail
# Usage, inside `airuleset.py secret exec NAME --`: set-autologon.sh <ip> <env var name>. The value goes to the PC on ssh's stdin only, never in an argv.
ip=$1; var=$2
here=$(cd "$(dirname "$0")" && pwd)
# cmd.exe takes at most 8191 characters: the comment lines stay here
enc=$(grep -v '^#' "$here/autologon.ps1" | iconv -f UTF-8 -t UTF-16LE | base64 -w0)
((${#enc} < 8000)) || { echo "autologon.ps1 is too long for cmd.exe (${#enc})" >&2; exit 1; }
printf '%s' "${!var}" | base64 -w0 | { cat; echo; } | timeout 90 ssh -o BatchMode=yes -o ConnectTimeout=8 -o StrictHostKeyChecking=accept-new "adminusr@$ip" "powershell -NoProfile -EncodedCommand $enc" 2>/dev/null
