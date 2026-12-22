# --- after the proof ---------------------------------------------------------------------------

# Our pre-#12 installer's SYSTEM-python copy goes: the service runs the proven venv now.
remove_legacy_system_copy() {
    local ver
    ver=$("$PYTHON" -m pip show remoteos-mcp 2>/dev/null | sed -n 's/^Version: //p') || ver=""
    [[ -n "$ver" ]] || return 0
    say "Removing the old system-python copy (v${ver}): the venv proved itself"
    if "$PYTHON" -m pip uninstall -y --break-system-packages remoteos-mcp fastmcp fastmcp-slim \
        >"$WORK_DIR/legacy.log" 2>&1; then
        say "Removed the old system-python copy"
    else
        say "[!] Could not remove the old system-python copy (the service does not use it). Full pip output:"
        cat "$WORK_DIR/legacy.log"
    fi
}

# The name VENV_LINK had in the store before it led to VENV_CURRENT stays, as a link there: on a box
# whose root forgets its writes, the next boot's VENV_LINK names it again (#184). Not only on an
# overlay: one link costs nothing, a root judged wrong costs the agent. swap_venv noted the name in
# the store, not in a variable: the run that switched may have ended before this step. No signal
# falls between the two renames; after a SIGKILL or a power cut there, the next run finishes it.
keep_boot_name() {
    local path aside
    [[ -L "$BOOT_NAME" ]] || return 0
    path="$VENV_STORE/$(readlink "$BOOT_NAME")"
    if [[ -L "$path" || ! "$path" -ef "$VENV_LINK" ]]; then  # else it is the live build itself
        trap '' HUP INT TERM
        if [[ -d "$path" && ! -L "$path" ]]; then
            aside=$(mktemp -u "$VENV_STORE/.old.XXXXXX")  # prune_builds removes it
            mv -T "$path" "$aside"
        fi
        set_link "${VENV_CURRENT##*/}" "$path"
        trap on_signal HUP INT TERM
    fi
    rm -f "$BOOT_NAME"
}

# Remove everything in the store but the live build and the links that lead to it. A build a live
# process still uses (the old agent of an enable-only run, the updater that started this run) waits
# for the next run.
prune_builds() {
    local keep entry
    [[ -d "$VENV_STORE" ]] || return 0
    keep_boot_name
    keep=$(readlink -f "$VENV_LINK" 2>/dev/null || true)
    for entry in "$VENV_STORE"/* "$VENV_STORE"/.[!.]*; do
        [[ -e "$entry" || -L "$entry" ]] || continue  # an unmatched glob
        [[ -n "$keep" && "$(readlink -f "$entry")" == "$keep" ]] && continue
        if [[ ! -L "$entry" ]] && build_in_use "$entry"; then
            say "Old build kept, a running process uses it (the next run removes it): ${entry}"
        else
            rm -rf "$entry"
        fi
    done
}

configure_firewall() {
    if command -v ufw &>/dev/null && ufw status 2>/dev/null | grep -q "Status: active"; then
        ufw allow "$PORT"/tcp comment "remoteos-mcp" 2>/dev/null || true
        say "ufw: allowed port $PORT"
    elif command -v firewall-cmd &>/dev/null && firewall-cmd --state &>/dev/null; then
        firewall-cmd --permanent --add-port="$PORT"/tcp 2>/dev/null || true
        firewall-cmd --reload 2>/dev/null || true
        say "firewalld: allowed port $PORT"
    else
        say "No active firewall detected; skipping firewall rule"
    fi
}

