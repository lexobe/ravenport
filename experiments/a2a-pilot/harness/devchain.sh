#!/bin/sh
# Start a fresh anvil and deploy the pilot contracts on it, for working on one party by hand.
# Needs out/ and .nesp/ (run.sh builds both). Usage: harness/devchain.sh ANVIL_PORT DIR
# Writes DIR/env.json, keeps party state under DIR/state and the anvil pid in DIR/anvil.pid;
# a rerun with the same DIR stops the old anvil first.
set -e
cd "$(dirname "$0")/.."
PY=${PILOT_PYTHON:-.venv/bin/python}
mkdir -p "$2"
DIR=$(cd "$2" && pwd)
[ -f "$DIR/anvil.pid" ] && kill "$(cat "$DIR/anvil.pid")" 2>/dev/null && sleep 0.5
rm -rf "$DIR/state"
"$HOME/.foundry/bin/anvil" --port "$1" --silent >/dev/null 2>&1 &
echo $! >"$DIR/anvil.pid"
for _ in 1 2 3 4 5 6 7 8 9 10; do
  "$HOME/.foundry/bin/cast" chain-id --rpc-url "http://127.0.0.1:$1" >/dev/null 2>&1 && break
  sleep 0.3
done
"$PY" harness/setup.py --rpc "http://127.0.0.1:$1" --out "$DIR/env.json" --state-root "$DIR/state"
