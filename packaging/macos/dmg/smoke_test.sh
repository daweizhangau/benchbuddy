#!/bin/sh
# Tries the finished app with simulated devices, without this computer's Python, settings or window.
#     smoke_test.sh BenchBuddy.app
set -eu
app=$(cd "$1" && pwd)
dir=$(mktemp -d)
trap 'rm -rf "$dir"' EXIT
cd "$dir"
ln -s "$app/Contents/MacOS/benchbuddy" bb # a link has to work too, the guide tells people to make one
run() { env -i HOME="$dir" PATH=/usr/bin:/bin BENCHBUDDY_DIR="$dir/bb-home" QT_QPA_PLATFORM=offscreen "$@"; }
fail() { echo "FAILED: $1" >&2; exit 1; }

run ./bb dm40 read --sim --json | grep -q '"status": "ok"' || fail "a reading"
run ./bb dl16 capture bus.sr --sim --json | grep -q '"channels"' || fail "a capture"
[ -s bus.sr ] || fail "the capture's file"
run ./bb hp15 read --sim | grep -q '°C' || fail "the hot plate"
run ./bb list --json | grep -q '^\[' || fail "looking for devices over USB"

{
    echo '{"jsonrpc":"2.0","id":1,"method":"initialize","params":{"protocolVersion":"2025-06-18","capabilities":{},"clientInfo":{"name":"test","version":"1"}}}'
    echo '{"jsonrpc":"2.0","method":"notifications/initialized"}'
    echo '{"jsonrpc":"2.0","id":2,"method":"tools/call","params":{"name":"dm40_read","arguments":{}}}'
    i=0; while [ $i -lt 30 ] && ! grep -q '"id":2' mcp.log 2>/dev/null; do sleep 1; i=$((i + 1)); done
} | run ./bb mcp --sim > mcp.log 2>&1 || true
grep -q '"id":2.*ok' mcp.log || { cat mcp.log; fail "the MCP server"; }

# exec, so that $! is the window itself and not a shell around it, which would leave the window running
(exec env -i HOME="$dir" PATH=/usr/bin:/bin BENCHBUDDY_DIR="$dir/bb-home" QT_QPA_PLATFORM=offscreen "$app/Contents/MacOS/benchbuddy" gui --sim) > window.log 2>&1 &
window=$!
sleep 6
kill "$window" 2>/dev/null || { cat window.log; fail "the window"; }
wait "$window" 2>/dev/null || true
if grep -q Traceback window.log; then cat window.log; fail "the window"; fi
echo "The app works with simulated devices: commands, MCP server and window."
