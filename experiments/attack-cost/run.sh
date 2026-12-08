#!/usr/bin/env bash
# Reproduces experiments/attack-cost end to end: fork measurements, the anvil receipt check,
# read-only chain facts, pricing, and the threat and wallet claim checks.
# Needs BASE_RPC_URL (read-only Base RPC) and either .nesp/NESPCore.json or NESP_REPO.
set -euo pipefail
cd "$(dirname "$0")/../.."
: "${BASE_RPC_URL:?set BASE_RPC_URL to a Base mainnet RPC}"
export PATH="$HOME/.foundry/bin:$PATH"
[ -f .nesp/NESPCore.json ] || script/build-nesp.sh "${NESP_REPO:?set NESP_REPO or run script/build-nesp.sh first}" 9fadae7

forge test --match-path 'test/fork/*/*.t.sol' --isolate
experiments/attack-cost/crosscheck-anvil.sh
python3 -I experiments/attack-cost/chain_facts.py >/dev/null
python3 -I experiments/attack-cost/price.py "$@"
python3 -I experiments/attack-cost/annotate.py
