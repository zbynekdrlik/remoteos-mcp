#!/bin/bash
# Not through env: the one on ubuntu-26.04 turns a closed stdout into /dev/null, and a lost result would look fine
set +xv # an inherited trace (SHELLOPTS) would print the passwords
set -euo pipefail
# The password and the automatic sign-in of a shop PC's admin account (autologon.ps1 does the work there),
# and RustDesk's permanent password (rustdesk.ps1). ssh-lib.ps1 goes in front of either script.
# Run it inside `airuleset.py secret exec`, one exec per name. CURRENT and NEW are NAMES of environment
# variables, never values, and end in _SUCASNE (current) and _NOVE (new), or _RUSTDESK for RustDesk. The values go to the PC on ssh's stdin only, and only to the host whose key
# is in HOSTKEY: a file with the PC's ssh_host_ed25519_key.pub line, read over MCP.
#
#   set-autologon.sh check                IP ACCOUNT HOSTKEY               reads only: the SSH check and the state
#   set-autologon.sh signin               IP ACCOUNT HOSTKEY CURRENT       automatic sign-in only
#   set-autologon.sh change               IP ACCOUNT HOSTKEY CURRENT NEW   the user's own old->new change only
#   set-autologon.sh change-signin        IP ACCOUNT HOSTKEY CURRENT NEW   the change, then the sign-in
#   set-autologon.sh change-unlock        IP ACCOUNT HOSTKEY CURRENT NEW   also lifts "User may not change password"
#   set-autologon.sh change-unlock-signin IP ACCOUNT HOSTKEY CURRENT NEW
#   set-autologon.sh reset                IP ACCOUNT HOSTKEY - NEW         admin reset without the current password
#   set-autologon.sh reset-signin         IP ACCOUNT HOSTKEY - NEW
#   set-autologon.sh first                IP ACCOUNT HOSTKEY - NEW         the first password of an account that has none
#   set-autologon.sh first-signin         IP ACCOUNT HOSTKEY - NEW
#   set-autologon.sh rustdesk-check       IP ACCOUNT HOSTKEY               reads only: RustDesk and the command-line check
#   set-autologon.sh rustdesk             IP ACCOUNT HOSTKEY NEW           RustDesk's permanent password (owner's exception)
#
# Every mode but check needs the owner's OK for that PC; unlock, reset and signin each need their own (SKILL.md).
# Exit: 0 done and read back; 1 the PC reported REFUSED or FAILED (its STATE lines say what is known);
# 2 refused here, nothing was sent; 3, or anything else: no result from the PC, its state is UNKNOWN.
LC_ALL=C
work='' sent=0 planned='' why='the wrapper ended early' ssh_pid='' mode=''

# Every end goes through here. Without a planned code, a local error or a signal ended the script: never
# with 1 (that is the PC's own answer).
# shellcheck disable=SC2317,SC2329  # called by the trap (0.9 and 0.11 report it as different codes)
on_exit() {
    trap - EXIT
    trap '' INT TERM HUP
    if [[ -n $work ]]; then rm -rf -- "$work" || true; fi
    if [[ -n $planned ]]; then exit "$planned"; fi
    if [[ $sent -eq 0 ]]; then
        echo "REFUSED: $why; nothing was sent" >&2 || true
        exit 2
    fi
    if [[ $mode == rustdesk* ]]; then
        echo "state UNKNOWN: no matching result from the PC ($why). The script may still be running there: wait 2" \
            "minutes (a margin, not proof), then run rustdesk-check (SKILL.md step 8b). One that says \"another run is" \
            "active\" does not count. Whether the password changed is known only from its \"config written\" time" \
            "compared with the rustdesk-check recorded right before this run." >&2 || true
        exit 3
    fi
    echo "state UNKNOWN: no matching result from the PC ($why). The script may still be running there: wait 2 minutes" \
        "(a margin, not proof), then run check before anything else (SKILL.md), and do not restart the PC. A check" \
        "that says \"another run is active\" does not count. Compare its \"PasswordLastSet: now\" with the check that" \
        "was recorded right before this run; without one the password stays UNKNOWN. Read \"User may change" \
        "password\" and Winlogon too." >&2 || true
    exit 3
}

# shellcheck disable=SC2317,SC2329  # called by the trap (0.9 and 0.11 report it as different codes)
on_signal() {
    why="a signal stopped the wrapper"
    if [[ -n $ssh_pid ]]; then
        kill "$ssh_pid" 2> /dev/null || true
        wait "$ssh_pid" || true
    fi
    exit 1 # on_exit turns it into 2 or 3
}
trap on_exit EXIT
trap on_signal INT TERM HUP
trap '' PIPE # a closed output is an error on_exit reports, not a silent death

die() {
    why=$1
    exit 1
}

# VALUE = the variable NAMED $1 in the environment this process was started with. Never ${!1}: a name
# would also reach bash's own parameters ($-, $1, RANDOM) and this script's variables ("unlock", "new").
# /proc holds the environment from before the script set anything.
initial_value() {
    local entry characters
    VALUE=
    # The ending keeps a session variable (PATH, a token) or the old password from being taken for the new one
    [[ $1 =~ ^[A-Za-z_][A-Za-z0-9_]*_($3)$ ]] || die "$2 must be the NAME of a variable that ends in _${3/|/ or _}"
    while IFS= read -r -d '' entry; do
        if [[ ${entry%%=*} == "$1" ]]; then
            VALUE=${entry#*=}
            break
        fi
    done < "/proc/$$/environ"
    [[ -n $VALUE ]] || die "$2 ($1) is missing or empty"
    characters=${VALUE//[$'\x80'-$'\xbf']/} # without UTF-8's continuation bytes: one byte per character
    [[ $VALUE != *[[:cntrl:]]* && ${#characters} -le 127 ]] || die "$2 ($1) is not usable as a password"
}

mode=${1:-}
case $mode in
    check) wanted=4 ;;
    signin | rustdesk) wanted=5 ;;
    rustdesk-check) wanted=4 ;;
    change | change-signin | change-unlock | change-unlock-signin | reset | reset-signin | first | first-signin) wanted=6 ;;
    *) die "the mode must be check, signin, change[-unlock][-signin], reset[-signin], first[-signin], rustdesk-check or rustdesk" ;;
esac
[[ $# -eq $wanted ]] || die "$mode takes $((wanted - 1)) arguments after the mode's name, see the top of this script"
ip=$2 account=$3 key_file=$4
[[ $ip =~ ^[0-9]{1,3}(\.[0-9]{1,3}){3}$ ]] || die "the address must be an IPv4 address"
[[ $account =~ ^[A-Za-z0-9_][A-Za-z0-9._-]{0,19}$ ]] || die "the account name is not valid"

current=- new=- current_value='' new_value=''
if [[ $mode == reset* || $mode == first* ]]; then
    [[ $5 == - ]] || die "$mode takes - as the current password"
elif [[ $mode == rustdesk ]]; then
    # Its own ending: a Windows password can never be sent as the RustDesk one
    initial_value "$5" "the RustDesk password" "RUSTDESK"
    new_value=$VALUE
elif [[ $mode != check && $mode != rustdesk-check ]]; then
    initial_value "$5" "the current password" "SUCASNE|NOVE"
    current_value=$VALUE
fi
if [[ $wanted -eq 6 ]]; then
    initial_value "$6" "the new password" "NOVE"
    new_value=$VALUE
fi
VALUE=
if [[ -n $new_value && $new_value == "$current_value" ]]; then
    die "the current and the new password are the same"
fi

[[ -f $key_file && -r $key_file ]] || die "the host key file cannot be read"
key_line=$(tr -d '\r' < "$key_file")
[[ $key_line =~ ^(ssh-ed25519\ AAAAC3NzaC1lZDI1NTE5AAAAI[A-Za-z0-9+/]{43})(\ [[:print:]]*)?$ ]] ||
    die "the host key file must hold exactly one ssh-ed25519 public key line"
host_key=${BASH_REMATCH[1]}

here=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
part=autologon.ps1
if [[ $mode == rustdesk* ]]; then part=rustdesk.ps1; fi
[[ -r $here/ssh-lib.ps1 && -r $here/$part ]] || die "ssh-lib.ps1 or $part is missing"
script=$(cat -- "$here/ssh-lib.ps1" "$here/$part" | base64 -w0)
# The script itself is stdin line 1: as -EncodedCommand it would pass cmd.exe's 8191 characters
# shellcheck disable=SC2016  # PowerShell's variables
boot='$l=[Console]::In.ReadLine(); & ([ScriptBlock]::Create([Text.Encoding]::UTF8.GetString([Convert]::FromBase64String($l))))'
encoded=$(printf '%s' "$boot" | iconv -f UTF-8 -t UTF-16LE | base64 -w0)
if [[ -n $current_value ]]; then current=$(printf '%s' "$current_value" | base64 -w0); fi
if [[ -n $new_value ]]; then new=$(printf '%s' "$new_value" | base64 -w0); fi

umask 077
work=$(mktemp -d) # the host key and the PC's output, never a password
printf 'shop-pc %s\n' "$host_key" > "$work/known_hosts"

# HostKeyAlias + an own known_hosts = only the given key counts. No shared connection (it would skip the
# key check), and a clean environment: the secrets never reach ssh, its config's SendEnv or a proxy.
ssh_env=("PATH=$PATH")
if [[ -n ${HOME:-} ]]; then ssh_env+=("HOME=$HOME"); fi
if [[ -n ${SSH_AUTH_SOCK:-} ]]; then ssh_env+=("SSH_AUTH_SOCK=$SSH_AUTH_SOCK"); fi
# In the background + wait: a signal is handled at once, and ssh is stopped before the wrapper ends
rc=0
sent=1
env -i "${ssh_env[@]}" timeout 90 ssh -T \
    -o BatchMode=yes -o ConnectTimeout=8 -o LogLevel=INFO \
    -o StrictHostKeyChecking=yes -o "UserKnownHostsFile=$work/known_hosts" -o GlobalKnownHostsFile=/dev/null \
    -o KnownHostsCommand=none -o VerifyHostKeyDNS=no -o UpdateHostKeys=no \
    -o HostKeyAlias=shop-pc -o HostKeyAlgorithms=ssh-ed25519 \
    -o ControlMaster=no -o ControlPath=none -o ForwardAgent=no -o ClearAllForwardings=yes \
    "$account@$ip" "powershell -NoProfile -EncodedCommand $encoded" \
    < <(printf '%s\n' "$script" "$account" "$mode" "$current" "$new" END) \
    > "$work/out" 2> "$work/err" &
ssh_pid=$!
wait "$ssh_pid" || rc=$?
ssh_pid=''
why="exit code $rc"
if [[ $rc -eq 124 ]]; then why="the 90 s time limit"; fi

tr -d '\r' < "$work/out" > "$work/lines"
# Bash's own printf, not cat: a lost output must be an error, and not every cat reports a closed stdout
output=$(< "$work/lines")
printf '%s\n' "$output"
# PowerShell writes its own error stream as CLIXML. Only that is left out; ssh's messages stay.
tr -d '\r' < "$work/err" | sed -e 's/^#< CLIXML$//' -e 's/<Objs [^>]*>.*<\/Objs>//' -e '/^$/d' >&2
if grep -q 'S="Error"' "$work/err"; then
    echo "(a PowerShell error record was left out: it can quote its input)" >&2
fi

last=$(sed '/^[[:space:]]*$/d' "$work/lines" | tail -n 1)
if [[ $rc -eq 0 && $last == "RESULT: OK $mode" ]]; then planned=0; fi
if [[ $rc -eq 1 && ($last == "RESULT: REFUSED" || $last == "RESULT: FAILED") ]]; then planned=1; fi
exit 1 # on_exit: the planned code, else UNKNOWN
