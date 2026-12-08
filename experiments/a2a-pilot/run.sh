#!/bin/sh
# Run the A2A pilot end to end on a local anvil and write results/.
# Usage: experiments/a2a-pilot/run.sh [NESP_CHECKOUT]   (the checkout is needed only when .nesp/ is missing)
set -e
cd "$(dirname "$0")"
ROOT=$(cd ../.. && pwd)
PATH="$HOME/.foundry/bin:$PATH"
[ -f "$ROOT/.nesp/NESPCore.json" ] || "$ROOT/script/build-nesp.sh" "${1:?.nesp/ is missing: pass a NESP checkout}" 9fadae7
(cd "$ROOT" && forge build >/dev/null && forge build experiments/a2a-pilot/env/MiniIdentityRegistry.sol >/dev/null)
if [ ! -x .venv/bin/python ]; then
  python3 -m venv .venv
  .venv/bin/python -m pip install -q -r requirements.txt
fi
blind=""
rm -rf results/run && mkdir -p results/run/blind
if git -C "$ROOT" archive origin/exp/blind-impl experiments/blind/ravenport_blind 2>/dev/null |
  tar -x -C results/run/blind --strip-components=2; then
  blind="--blind results/run/blind"
fi
# shellcheck disable=SC2086
.venv/bin/python harness/pilot.py --out results $blind
