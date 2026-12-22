#!/usr/bin/env bash
# Run tests_ro_root on a REAL root mount (#174): as root, `tests_ro_root/run.sh <python> [pytest args]`.
#
# A private mount and process namespace gets a tmpfs as its `/`; this machine's directories are
# bind-mounted into it, read-only. The tests remount that tmpfs, never this machine's root.
set -euo pipefail

if [[ "${1-}" != --inside ]]; then
    [[ "$EUID" -eq 0 && $# -ge 1 ]] || { echo "usage (as root): $0 <python> [pytest args]" >&2; exit 2; }
    exec unshare --mount --pid --fork --kill-child --propagation private -- "$0" --inside "$@"
fi
# Called by hand, the mounts below would land on this machine: only the new pid namespace has pid 1.
[[ "$$" -eq 1 ]] || { echo "--inside is for this script's own namespace" >&2; exit 2; }
shift
python=$1
shift
repo=$(cd "$(dirname "$0")/.." && pwd)
root=/run/remoteos-ro-root-test  # in this namespace only

mount -t tmpfs none /run
mkdir "$root"
mount -t tmpfs -o mode=755 none "$root"
for path in /*; do
    name=${path#/}
    case "$name" in
        proc | dev | run | tmp) mkdir "$root/$name" ;;
        *)
            if [[ -L "$path" ]]; then
                ln -s "$(readlink "$path")" "$root/$name"
            elif [[ -d "$path" ]]; then
                mkdir "$root/$name"
                mount --bind "$path" "$root/$name"
                mount -o remount,bind,ro "$root/$name"
            fi
            ;;
    esac
done
mount -t proc none "$root/proc"
mount --rbind /dev "$root/dev"
mount -t tmpfs none "$root/run"
mount -t tmpfs none "$root/tmp"
# `mount -o remount,… /` adds the options fstab has for /: this machine's do not fit a tmpfs.
: >"$root/run/fstab"
[[ ! -e "$root/etc/fstab" ]] || mount --bind "$root/run/fstab" "$root/etc/fstab"
mkdir "$root/box"

exec chroot "$root" /usr/bin/env -i PATH=/usr/bin:/bin:/usr/sbin:/sbin HOME=/tmp LANG=C.UTF-8 \
    PYTHONDONTWRITEBYTECODE=1 PYTHONPATH="$repo/src:$repo/tests" \
    "$python" -m pytest -p no:cacheprovider --rootdir "$repo" "$@" "$repo/tests_ro_root"
