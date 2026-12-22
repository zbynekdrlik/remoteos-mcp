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

# The name in the store that VENV_LINK had before this run stays, as a link to VENV_CURRENT: on a
# box whose root forgets its writes, the next boot's VENV_LINK names it again (#184). Not only on an
# overlay: one link costs nothing, a root judged wrong costs the agent. Two renames, no signal between.
keep_boot_name() {
    local path="$PREV_LINK_TARGET" aside
    [[ "${path%/*}" == "$VENV_STORE" && -n "${path##*/}" && "$path" != "$VENV_CURRENT" ]] || return 0
    [[ ! -L "$path" || "$(readlink "$path")" != "${VENV_CURRENT##*/}" ]] || return 0  # kept already
    aside=$(mktemp -u "$VENV_STORE/.old.XXXXXX")  # prune_builds removes it
    ln -sfn "${VENV_CURRENT##*/}" "$path.tmp"
    trap '' HUP INT TERM
    if [[ -e "$path" || -L "$path" ]]; then
        mv -T "$path" "$aside"
    fi
    mv -T "$path.tmp" "$path"
    trap on_signal HUP INT TERM
}

# Remove everything in the store but the live build and the links that lead to it.
prune_builds() {
    local keep entry
    [[ -d "$VENV_STORE" ]] || return 0
    keep_boot_name
    keep=$(readlink -f "$VENV_LINK" 2>/dev/null || true)
    for entry in "$VENV_STORE"/* "$VENV_STORE"/.[!.]*; do
        [[ -e "$entry" || -L "$entry" ]] || continue  # an unmatched glob
        [[ -n "$keep" && "$(readlink -f "$entry")" == "$keep" ]] || rm -rf "$entry"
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

