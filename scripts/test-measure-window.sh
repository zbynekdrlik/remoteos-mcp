#!/usr/bin/env bash
# Try the gateway's measurement flag and call counter (#151) with a made-up box: never in the live
# registry, and never through the live gateway.
#
#   bash scripts/test-measure-window.sh          # takes about 80 s
#
# It starts a gateway of its own on 127.0.0.1:$PORT (default 18796) with its own --measure-root and
# files. The machine's url is a closed port on this host, so no other host is contacted: the one call
# ends in a 503, and must still be flagged and counted. Exit 0 only when all of that was seen. However
# it ends (also Ctrl-C), the gateway is stopped and waited for, and only its own folder is deleted.
# GATEWAY = another remoteos-gateway to try (default: the one that is installed on dev1).
set -euo pipefail
umask 077

PORT="${PORT:-18796}"
GATEWAY="${GATEWAY:-$HOME/.local/share/remoteos-gateway/venv/bin/remoteos-gateway}"
T="" GW_PID=""

# Only the gateway is ever started in the background. Asking bash for its own running job, and not for
# a PID, can never hit another process that got the same PID later.
gateway_runs() { [[ -n "$(jobs -rp)" ]]; }

cleanup() {
    local status=$?
    trap - EXIT
    trap '' INT TERM HUP # a second Ctrl-C must not stop the clean-up
    if gateway_runs; then
        kill "$!" 2>/dev/null || true # $! and not GW_PID: a signal can come before GW_PID is set
        for _ in {1..200}; do         # its own stop takes a few seconds at most
            gateway_runs || break
            sleep 0.1
        done
        if gateway_runs; then kill -KILL "$!" 2>/dev/null || true; fi
    fi
    wait
    if [[ -n "$T" ]]; then rm -rf -- "$T"; fi
    exit "$status"
}
trap cleanup EXIT
# From the first signal on no other one counts: at the start of cleanup it would end the script at once.
trap 'trap "" INT TERM HUP; exit 130' INT
trap 'trap "" INT TERM HUP; exit 143' TERM
trap 'trap "" INT TERM HUP; exit 129' HUP
T=$(mktemp -d)

fail() {
    echo "FAILED: $*" >&2
    if [[ -s "$T/serve.log" ]]; then tail -n 20 "$T/serve.log" >&2; fi
    exit 1
}

# wait_for SECONDS WHAT COMMAND...: until COMMAND succeeds, as long as our gateway runs
wait_for() {
    local tries=$(($1 * 5)) what=$2
    shift 2
    until "$@"; do
        gateway_runs || fail "the gateway ended ($what)"
        tries=$((tries - 1))
        if ((tries <= 0)); then return 1; fi
        sleep 0.2
    done
}

port_answers() { (exec 3<>"/dev/tcp/127.0.0.1/$PORT") 2>/dev/null; }
is_ours() { ss -Hltnp "sport = :$PORT" | grep -qF "pid=$GW_PID,"; }
counted() { grep -qF '"fake-box": 1' "$COUNTER"; }

command -v ss >/dev/null || fail "ss (iproute2) is needed"
if port_answers; then fail "port $PORT is already in use: set PORT to a free one"; fi

ROOT="$T/measure"
ACCOUNT=$(id -un)
COUNTER="$ROOT/$ACCOUNT/mcp-calls.json"
mkdir -p "$ROOT/fake-account/windows" "$ROOT/$ACCOUNT"
echo '{"boxes": {"fake-box": {"addresses": ["127.0.0.1"], "owner": "test"}}}' >"$ROOT/fake-account/boxes.json"
echo "{\"state\": \"open\", \"until\": $(($(date +%s) + 600))}" >"$ROOT/fake-account/windows/fake-box.json"
echo '{"fake-pc": {"url": "http://127.0.0.1:9/mcp", "key": "not-a-real-key"}}' >"$T/machines.json"
TOKEN=$(od -An -N24 -tx1 /dev/urandom | tr -d ' \n')
HASH=$(printf %s "$TOKEN" | sha256sum | cut -d' ' -f1)

# An array, not a function: "function &" would start a shell, and $! would be that shell.
GW_CMD=("$GATEWAY" --measure-root "$ROOT" --machines "$T/machines.json" --registry "$T/registry.json"
    --manifest "$T/projects.toml" --access-log "$T/access.jsonl")
{
    # joined with &&: before "||", set -e does not stop at a failed command
    "${GW_CMD[@]}" consumer add tester --sha256 "$HASH" &&
        "${GW_CMD[@]}" expose fake-pc &&
        "${GW_CMD[@]}" allow tester fake-pc
} >"$T/setup.log" 2>&1 || fail "the setup: $(cat "$T/setup.log")"

# It writes a counter only with this option, and here only in its own --measure-root.
"${GW_CMD[@]}" serve --write-counter --host 127.0.0.1 --port "$PORT" >"$T/serve.log" 2>&1 &
GW_PID=$!
wait_for 30 "before it answered" port_answers || fail "nothing answers on port $PORT"
is_ours || fail "our gateway (PID $GW_PID) is not the listener on port $PORT"
echo "gateway PID $GW_PID listens on 127.0.0.1:$PORT; waiting for the first counter (one minute)"
wait_for 90 "before its first counter" test -s "$COUNTER" || fail "no counter file"

# -q must come first: it keeps curl from reading a .curlrc
STATUS=$(curl -q -sS --noproxy '*' -m 30 -o "$T/reply.json" -w '%{http_code}' \
    -H "Authorization: Bearer $TOKEN" -d '{"jsonrpc":"2.0","id":1,"method":"tools/list"}' \
    "http://127.0.0.1:$PORT/fake-pc/mcp") || fail "the call"
echo "status $STATUS"
[[ "$STATUS" == 503 ]] || fail "the status: expected 503, because nothing listens at the machine's url"

LOG=$("${GW_CMD[@]}" log)
echo "$LOG"
[[ "$LOG" == *"window: unmapped fake-box (fake-account)"* ]] || fail "the flag is not in the access log"
# unmapped: this test has no projects.toml, so the gateway knows no account for the consumer
grep 'held box' "$T/serve.log" | grep -F 'kind=unmapped' || fail "the flag is not in the service log"

wait_for 20 "before it counted the call" counted || fail "the count: $(cat "$COUNTER")"
cat "$COUNTER"
echo "OK: flagged and counted"
