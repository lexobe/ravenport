#!/bin/sh
# Run the two-step A2A pilot end to end on a local anvil and write results/.
# Usage: experiments/a2a-pilot/run.sh [NESP_CHECKOUT]
# The NESP checkout is needed only when .nesp/ does not hold NESPCore from the pinned commit.
# Python: PILOT_PYTHON, else .venv/bin/python (created from requirements.txt when missing).
set -e
cd "$(dirname "$0")"
ROOT=$(cd ../.. && pwd)
NESP_COMMIT=9a3fd0406b0d03ea94f9bfb0954b64b31dec80c0
PATH="$HOME/.foundry/bin:$PATH"
export PATH
if [ "$(cat "$ROOT/.nesp/commit" 2>/dev/null)" != "$NESP_COMMIT" ]; then
  "$ROOT/script/build-nesp.sh" "${1:?.nesp/ lacks NESPCore $NESP_COMMIT: pass a NESP checkout}" "$NESP_COMMIT"
fi
(cd "$ROOT" && forge build src/Ravenport.sol test/mocks/MockERC20.sol \
  lib/openzeppelin-contracts/contracts/proxy/ERC1967/ERC1967Proxy.sol \
  lib/openzeppelin-contracts/contracts/governance/TimelockController.sol \
  experiments/a2a-pilot/env/MiniIdentityRegistry.sol >/dev/null)
PY=${PILOT_PYTHON:-.venv/bin/python}
if [ ! -x "$PY" ]; then
  python3 -m venv .venv
  .venv/bin/python -m pip install -q -r requirements.txt
  PY=.venv/bin/python
fi
rm -rf results/run
"$PY" harness/pilot.py --out results
"$PY" harness/ambiguities.py results
"$PY" harness/leakcheck.py
