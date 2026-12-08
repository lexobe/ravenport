#!/usr/bin/env bash
# Gas of registerOrder and bindContractor; method in test/Gas.t.sol. Prints a markdown table and exits non-zero if a
# gas test fails or if the isolated transaction gas differs from the cold frame plus intrinsic gas.
# NESPCore rows appear only when .nesp/ is built (script/build-nesp.sh); its commit is printed with them.
set -euo pipefail
cd "$(dirname "$0")/../.."
OUT=cache/two-step-gas
rm -rf "$OUT"
FOUNDRY_ISOLATE=false GAS_MODE=shared forge test --match-path test/Gas.t.sol
FOUNDRY_ISOLATE=true GAS_MODE=isolated forge test --match-path test/Gas.t.sol
[ -f .nesp/commit ] && echo "NESPCore commit: $(cat .nesp/commit)"
JOIN='($i | map({key: (.nesp + "|" + .case), value: .cold}) | from_entries) as $tx'
jq -rn --slurpfile s "$OUT/shared.jsonl" --slurpfile i "$OUT/isolated.jsonl" "$JOIN"'
  | "| NESP | case | batched after createOrder (frame) | cold (frame) | own transaction (gasUsed) | cold + intrinsic |",
    "|---|---|---:|---:|---:|---:|",
    ($s | sort_by(.nesp, .case)[]
      | "| \(.nesp) | \(.case) | \(.batched // "-") | \(.cold) | \($tx[.nesp + "|" + .case]) | \(.cold + .intrinsic) |")'
jq -en --slurpfile s "$OUT/shared.jsonl" --slurpfile i "$OUT/isolated.jsonl" "$JOIN"'
  | ($s | length) == ($i | length) and all($s[]; .cold + .intrinsic == $tx[.nesp + "|" + .case])' >/dev/null ||
  { echo "isolated transaction gas does not match cold frame + intrinsic" >&2; exit 1; }
