#!/bin/bash
# Start the remoteos server of the Home Assistant app (#162). Anything missing or wrong stops the start
# with a message in the app's log: the server never runs without its key.
set -euo pipefail

DATA_DIR=/data # the app's private folder: the Supervisor keeps it across rebuilds and updates
KEY_FILE=$DATA_DIR/auth_key
DOCKER_SOCKET=/run/docker.sock
PYTHON=/opt/remoteos-mcp-venv/bin/python

# A name the caller exported stays exported: the key must reach the server only.
unset key

fail() {
    printf 'remoteos-mcp: %s\n' "$1" >&2
    exit 1
}

[[ -d $DATA_DIR ]] || fail "$DATA_DIR is missing: this image runs as an app of the Home Assistant Supervisor"
[[ -S $DOCKER_SOCKET ]] \
    || fail "no access to Docker: turn Protection mode OFF on the app's page and start the app again"

if [[ ! -e $KEY_FILE && ! -L $KEY_FILE ]]; then
    # Complete on the disk before it gets its name: a power cut never leaves an empty key file.
    (
        umask 077
        "$PYTHON" -c 'import secrets; print(secrets.token_hex(32))' >"$KEY_FILE.new"
    ) || fail "could not create the key in $DATA_DIR"
    sync
    mv "$KEY_FILE.new" "$KEY_FILE"
    sync
    printf 'remoteos-mcp: a new key was created in %s\n' "$KEY_FILE"
fi

[[ -f $KEY_FILE ]] || fail "$KEY_FILE is not a file"
chmod 600 "$KEY_FILE"
key=$(<"$KEY_FILE")
# A bad key is refused, never replaced: a new key would silently cut the clients off.
[[ -n $key && ${#key} -le 128 && $key != *[!A-Za-z0-9]* ]] \
    || fail "$KEY_FILE must hold 1-128 letters and digits. Put the right key back, or delete the file for a new key"

# Through the environment, never the command line. The server removes it before it starts anything.
REMOTEOS_AUTH_KEY=$key exec "$PYTHON" -m remoteos \
    --transport streamable-http --enable-all --host 0.0.0.0 --port 8092
