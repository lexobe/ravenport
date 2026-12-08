#!/usr/bin/env bash
# Reruns every check behind results.json and regenerates it: Slither, the invariant campaign, the probes, the Base
# fork test (only when BASE_RPC_URL is set), Halmos and the mutants. Needs .nesp/ from script/build-nesp.sh, and
# forge, halmos and slither on PATH or in .venv/bin.
#   RUNS, DEPTH          invariant campaign size (default 512 x 256)
#   HALMOS_TIMEOUT       wall-clock cap per Halmos check, seconds (default 1500)
#   SKIP_MUTANTS=1       skip the mutation run
set -euo pipefail

ROOT=$(cd "$(dirname "$0")/../.." && pwd)
cd "$ROOT"
export PATH="$ROOT/.venv/bin:$HOME/.foundry/bin:$PATH"
RUNS=${RUNS:-512}
DEPTH=${DEPTH:-256}
HALMOS_TIMEOUT=${HALMOS_TIMEOUT:-1500}
EXP=experiments/composed-invariants
OUT=cache/composed-invariants/run

[ -f .nesp/NESPCore.json ] || { echo "missing .nesp/NESPCore.json: run script/build-nesp.sh first" >&2; exit 1; }

# Slither runs `forge clean`, which empties cache/, so it goes first.
slither . --filter-paths "lib/|test/|script/" --json "$EXP/.slither.json" >/dev/null 2>&1 || true
rm -rf cache/composed-invariants
mkdir -p "$OUT"
mv "$EXP/.slither.json" "$OUT/slither.json"

FOUNDRY_INVARIANT_RUNS=$RUNS FOUNDRY_INVARIANT_DEPTH=$DEPTH \
    forge test --match-path 'test/invariant/*' --json >"$OUT/forge.json" 2>"$OUT/forge.stderr" || true
cp cache/composed-invariants/coverage.jsonl "$OUT/coverage.jsonl"

halmos_check() { # contract test
    FOUNDRY_DYNAMIC_TEST_LINKING=false timeout "$HALMOS_TIMEOUT" halmos --match-contract "$1" --match-test "^$2\\(" \
        --solver-timeout-assertion 60000 --json-output "$OUT/halmos-$2.json" >"$OUT/halmos-$2.txt" 2>&1 \
        || echo "$?" >"$OUT/halmos-$2.exit"
}
for t in check_digestBindsEveryField check_digestBindsProxy check_placeOrderNeedsOwnerSignatureOverCallParams \
    check_placeOrderEthLeavesHoldingsUnchanged check_placeOrderErc20LeavesHoldingsUnchanged \
    check_revokedNonceIsNeverUsable check_unrevokedNonceIsUsable; do
    halmos_check RavenportSymbolicTest "$t"
done
for t in check_createdOrderStartsInitialized check_initializedLeavesOnlyByContractorAccept check_cancelledIsTerminal; do
    halmos_check NespStateMachineSymbolicTest "$t"
done

if [ "${SKIP_MUTANTS:-0}" != 1 ]; then
    python3 -I "$EXP/mutants.py" "$OUT/mutants.json"
fi

python3 -I "$EXP/results.py" "$OUT" "$RUNS" "$DEPTH" >"$EXP/results.json"
echo "wrote $EXP/results.json"
