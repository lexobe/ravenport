#!/usr/bin/env bash
# Builds NESPCore from a local NESP checkout at a pinned commit and writes the
# artifact to .nesp/, which git ignores. NESP is a private repository, so its
# source and bytecode never enter this repository. The default commit is script/nesp.commit, which
# the real-NESP tests also check .nesp/commit against.
set -euo pipefail

NESP_REPO=${1:?usage: script/build-nesp.sh <path-to-nesp-checkout> [commit]}
ROOT=$(cd "$(dirname "$0")/.." && pwd)
COMMIT=${2:-$(cat "$ROOT/script/nesp.commit")}
WORK=$(mktemp -d)
trap 'rm -rf "$WORK"' EXIT

git -C "$NESP_REPO" archive "$COMMIT" | tar -x -C "$WORK"
for module in forge-std openzeppelin-contracts; do
    pinned=$(git -C "$NESP_REPO" ls-tree "$COMMIT" "lib/$module" | awk '{print $3}')
    mkdir -p "$WORK/lib/$module"
    git -C "$NESP_REPO/lib/$module" archive "$pinned" | tar -x -C "$WORK/lib/$module"
done

if ! (cd "$WORK" && forge build --skip test --skip script) >"$WORK/build.log" 2>&1; then
    cat "$WORK/build.log" >&2
    exit 1
fi
mkdir -p "$ROOT/.nesp"
cp "$WORK/out/NESPCore.sol/NESPCore.json" "$ROOT/.nesp/NESPCore.json"
git -C "$NESP_REPO" rev-parse "$COMMIT" > "$ROOT/.nesp/commit"
echo "NESPCore $(cat "$ROOT/.nesp/commit") -> .nesp/NESPCore.json"
