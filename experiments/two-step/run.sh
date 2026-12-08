#!/usr/bin/env bash
# Reruns every check behind the two-step evidence, in order, and prints each command with its exit code. It does not
# stop at a failure; read every "== exit" line. Real-NESP suites run only with .nesp/ built from script/nesp.commit
# (script/build-nesp.sh); without it they report as skipped, which is not a pass.
#   HALMOS, SLITHER: binaries (default: on PATH). INVARIANT_RUNS, INVARIANT_DEPTH: campaign size (default 512, 128).
#   MUTANTS=0 skips the mutation run (about two minutes per mutant).
set -uo pipefail
cd "$(dirname "$0")/../.."
HALMOS=${HALMOS:-halmos}
SLITHER=${SLITHER:-slither}
RUNS=${INVARIANT_RUNS:-512}
DEPTH=${INVARIANT_DEPTH:-128}

step() {
    echo "== $*"
    "$@"
    echo "== exit $? : $*"
}

if [ -f .nesp/commit ]; then echo "NESPCore commit: $(cat .nesp/commit)"; else echo "no .nesp/: real-NESP suites skip"; fi
step python3 -I script/nesp-leakcheck.py
step forge fmt --check
step forge build
step forge test --no-match-path 'test/invariant/*'
rm -rf cache/two-step-invariants
step env FOUNDRY_INVARIANT_RUNS="$RUNS" FOUNDRY_INVARIANT_DEPTH="$DEPTH" forge test --match-path 'test/invariant/*'
for f in cache/two-step-invariants/*.jsonl; do
    [ -f "$f" ] || continue
    echo "coverage $(basename "$f" .jsonl), summed over $(wc -l <"$f") sequences:"
    jq -s -c 'reduce (.[] | to_entries[]) as $e ({}; .[$e.key] += $e.value) | to_entries | sort_by(.key) | from_entries' "$f"
done
step script/storage-layout.sh
step env FOUNDRY_DYNAMIC_TEST_LINKING=false "$HALMOS" --match-contract RavenportSymbolicTest --solver-timeout-assertion 60000
# Slither runs `forge clean` first. It exits 255 when it reports any finding; triage: experiments/two-step/slither-triage.json.
step "$SLITHER" . --filter-paths "lib/|test/|script/"
step experiments/two-step/gas.sh
if [ "${MUTANTS:-1}" != 0 ]; then
    step python3 -I experiments/two-step/mutants.py cache/two-step-mutants.json
fi
