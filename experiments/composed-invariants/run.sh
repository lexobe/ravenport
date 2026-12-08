#!/usr/bin/env bash
# Reruns every check behind results.json and regenerates it: Slither, the invariant campaign, the probes, the Base
# fork test (only when BASE_RPC_URL is set), Halmos and the mutants. Needs .nesp/ from script/build-nesp.sh, and
# forge, halmos and slither on PATH or in .venv/bin.
#   RUNS, DEPTH          invariant campaign size (default 512 x 256)
#   HALMOS_TIMEOUT       wall-clock cap per Halmos check, seconds (default 1500)
#   STAGES               stages to run (default "slither forge halmos mutants"). Slither runs `forge clean`, which
#                        empties cache/ and so every earlier output; a rerun without it keeps the other stages' outputs.
set -euo pipefail

ROOT=$(cd "$(dirname "$0")/../.." && pwd)
cd "$ROOT"
export PATH="$ROOT/.venv/bin:$HOME/.foundry/bin:$PATH"
RUNS=${RUNS:-512}
DEPTH=${DEPTH:-256}
HALMOS_TIMEOUT=${HALMOS_TIMEOUT:-1500}
STAGES=${STAGES:-slither forge halmos mutants}
EXP=experiments/composed-invariants
OUT=cache/composed-invariants/run
has() { [[ " $STAGES " == *" $1 "* ]]; }

[ -f .nesp/NESPCore.json ] || { echo "missing .nesp/NESPCore.json: run script/build-nesp.sh first" >&2; exit 1; }

if has slither; then
    slither . --filter-paths "lib/|test/|script/" --json "$EXP/.slither.json" >/dev/null 2>&1 || true
    mkdir -p "$OUT"
    mv "$EXP/.slither.json" "$OUT/slither.json"
fi
mkdir -p "$OUT"

if has forge; then
    rm -f cache/composed-invariants/coverage.jsonl
    FOUNDRY_INVARIANT_RUNS=$RUNS FOUNDRY_INVARIANT_DEPTH=$DEPTH \
        forge test --match-path 'test/invariant/*' --json >"$OUT/forge.json" 2>"$OUT/forge.stderr" || true
    cp cache/composed-invariants/coverage.jsonl "$OUT/coverage.jsonl"
fi

halmos_check() { # contract test
    rm -f "$OUT/halmos-$2".*
    FOUNDRY_DYNAMIC_TEST_LINKING=false timeout "$HALMOS_TIMEOUT" halmos --match-contract "$1" --match-test "^$2\\(" \
        --solver-timeout-assertion 60000 --json-output "$OUT/halmos-$2.json" >"$OUT/halmos-$2.txt" 2>&1 \
        || echo "$?" >"$OUT/halmos-$2.exit"
}
if has halmos; then
    for t in check_digestBindsEveryField check_digestBindsProxy check_placeOrderNeedsOwnerSignatureOverCallParams \
        check_placeOrderEthLeavesHoldingsUnchanged check_placeOrderErc20LeavesHoldingsUnchanged \
        check_revokedNonceIsNeverUsable check_unrevokedNonceIsUsable; do
        halmos_check RavenportSymbolicTest "$t"
    done
    for t in check_createdOrderStartsInitialized; do
        halmos_check NespStateMachineSymbolicTest "$t"
    done
    for group in create lifecycle windows admin; do
        halmos_check NespStateMachineSymbolicTest "check_initializedExit_$group"
        halmos_check NespStateMachineSymbolicTest "check_cancelledTerminal_$group"
    done
fi

if has mutants; then
    python3 -I "$EXP/mutants.py" "$OUT/mutants.json"
fi

{ forge --version | head -1; echo "halmos $(halmos --version 2>&1 | tail -1)"; echo "slither $(slither --version)"; } \
    >"$OUT/versions.txt" 2>/dev/null || true
python3 -I "$EXP/results.py" "$OUT" "$RUNS" "$DEPTH" >"$EXP/results.json"
echo "wrote $EXP/results.json"
