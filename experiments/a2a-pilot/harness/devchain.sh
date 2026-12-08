#!/bin/sh
# Start a fresh anvil and deploy the pilot contracts on it. Needs out/ (forge build) and .nesp/.
# Usage: harness/devchain.sh ANVIL_PORT SELLER,BIDDER,BUYER ENV_OUT
# The anvil pid goes to ENV_OUT.anvil.pid; a rerun with the same ENV_OUT stops the old anvil first.
set -e
cd "$(dirname "$0")/.."
PATH="$HOME/.foundry/bin:$PATH"
pidfile="$3.anvil.pid"
[ -f "$pidfile" ] && kill "$(cat "$pidfile")" 2>/dev/null && sleep 0.5
anvil --port "$1" --silent >/dev/null 2>&1 &
echo $! >"$pidfile"
for _ in 1 2 3 4 5 6 7 8 9 10; do
  cast chain-id --rpc-url "http://127.0.0.1:$1" >/dev/null 2>&1 && break
  sleep 0.3
done
.venv/bin/python harness/setup.py --rpc "http://127.0.0.1:$1" --ports "$2" --out "$3"
