# --- a read-only root: the write window (#174) ----------------------------------------------------

# A box whose / is mounted ro (a camera-box cam, a media box) gets it writable only for this run's
# file changes. camera-box's ro-window.sh contract: inside the window only file writes; the close is
# read back, never believed; nothing is started before it. Nothing else here calls mount.
# WINDOW_MARK (/run, so gone at a boot) says that a rw root is a window somebody was killed in.

# The options / is mounted with now.
root_options() {
    local opts
    opts=$(findmnt -no OPTIONS / 2>/dev/null) || opts=""
    [[ -n "$opts" ]] || opts=$(awk '$2 == "/" { print $4 }' /proc/mounts 2>/dev/null) || opts=""
    printf '%s' "${opts##*$'\n'}"
}

root_is_ro() {
    [[ ",$(root_options)," == *,ro,* ]]
}

# Sets ROOT_RO. Under the install lock: another run's window must not read as a rw root.
detect_root() {
    if root_is_ro; then
        [[ "$(findmnt -no FSTYPE / 2>/dev/null || true)" != overlay ]] \
            || fail "the root is an overlay mounted read-only: this installer never remounts an overlay — nothing was changed on this box"
        ROOT_RO=1
    elif [[ -e "$WINDOW_MARK" ]]; then
        say "[!] A run that was killed left the read-only root writable: closing its window"
        ROOT_RO=1 WINDOW=1
        close_window || fail "nothing else was changed on this box"
    fi
    [[ -z "$ROOT_RO" ]] || say "The root is read-only: it is writable only while this run changes files"
}

# Make a read-only root writable; nothing on a rw root or in an open window. 1 = refused. The mode
# decides, not WINDOW: a refused remount, or somebody else's, leaves the flag set on a ro root.
open_window() {
    local err
    [[ -n "$ROOT_RO" ]] || return 0
    [[ -z "$WINDOW" ]] || root_is_ro || return 0
    : >"$WINDOW_MARK"
    WINDOW=1  # before the remount: a signal in between must close it
    if ! err=$(mount -o remount,rw / 2>&1); then
        echo "        [X] The read-only root could not be made writable: ${err}"
        return 1
    fi
}

# Close an open window; 1 = the root does not read ro. It stays marked as open then, so on_exit (and
# the next run) tries again. The caller starts nothing after a 1.
close_window() {
    local err rc=0
    [[ -n "$WINDOW" ]] || return 0
    sync -f / || true  # the ro remount writes the filesystem out too
    err=$(mount -o remount,ro / 2>&1) || rc=$?
    if root_is_ro; then
        WINDOW=""
        rm -f "$WINDOW_MARK"
        return 0
    fi
    echo "        [X] The root filesystem is NOT read-only after this run's write window (findmnt: '$(root_options)'; mount exit ${rc}${err:+: $err}). What keeps it writable:"
    window_holders || echo "            the processes could not be read: fuser -vm /"
    return 1
}

# Who keeps / from going back to ro: files open for writing on it, and deleted files still in use.
# Names and paths only, never a command line (it may hold a secret).
window_holders() {
    "${PYTHON:-python3}" -c '
import glob, os, re, sys
sys.stdout.reconfigure(errors="backslashreplace")
root = os.stat("/").st_dev
dev = "%02x:%02x" % (os.major(root), os.minor(root))
found = set()
for proc in glob.glob("/proc/[0-9]*"):
    try:
        with open(proc + "/comm", errors="replace") as f:
            who = "%s[%s]" % (f.read().strip(), proc[6:])
        with open(proc + "/maps", errors="replace") as f:
            for line in f:
                part = line.split(None, 5)
                if len(part) == 6 and part[3] == dev and part[5].rstrip().endswith(" (deleted)"):
                    found.add("%s maps %s" % (who, part[5].strip()))
        for link in glob.glob(proc + "/fd/*") + [proc + "/cwd", proc + "/exe"]:
            try:
                st = os.stat(link)
                if st.st_dev != root:
                    continue
                name = os.readlink(link)
                if st.st_nlink == 0:
                    found.add("%s has open %s" % (who, name))
                elif "/fd/" in link:
                    with open(link.replace("/fd/", "/fdinfo/")) as f:
                        flags = int(re.search(r"^flags:\s*([0-7]+)", f.read(), re.M).group(1), 8)
                    if flags & 3:
                        found.add("%s writes to %s" % (who, name))
            except OSError:
                pass  # closed meanwhile
    except OSError:
        pass  # a process that ended meanwhile
for line in sorted(found)[:40] or ["no process was found: fuser -vm /"]:
    print("            " + line)' 2>/dev/null
}

# Does a live process have a file of the build DIR open, mapped or as its directory? Such a build is
# not deleted: the deleted files would keep / from going back to ro.
build_in_use() {
    grep -qsF -- "$1/" /proc/[0-9]*/maps && return 0
    [[ -n "$(find /proc/[0-9]*/{fd,cwd,exe} \( -lname "$1/*" -o -lname "$1" \) -print -quit 2>/dev/null)" ]]
}

# enable_now UNIT: enable it and start it; on a read-only root the start waits for start_enabled.
enable_now() {
    if [[ -z "$ROOT_RO" ]]; then
        systemctl enable --now "$1" >/dev/null 2>&1
    else
        systemctl enable "$1" >/dev/null 2>&1 && START_LATER=$1
    fi
}

# After the close: start what enable_now only enabled.
start_enabled() {
    local unit=$START_LATER
    START_LATER=""
    [[ -z "$unit" ]] || systemctl start "$unit" >/dev/null 2>&1
}
