#!/usr/bin/env bash
# Checks the forge gas accounting in test/fork/ForkBase.sol against real transaction receipts.
# Starts a local anvil fork of Base at the pinned block, sends the four transactions of
# test/fork/cost/GasAccounting.t.sol from a throwaway key to that local node only, and compares
# each receipt's gasUsed with l2Gas in raw/gas_accounting.json. Exits non-zero on a mismatch.
set -euo pipefail
: "${BASE_RPC_URL:?set BASE_RPC_URL to a Base mainnet RPC}"
export PATH="$HOME/.foundry/bin:$PATH"
DIR=$(cd "$(dirname "$0")" && pwd)
PORT=${ANVIL_PORT:-8547}
LOCAL=http://127.0.0.1:$PORT
anvil --fork-url "$BASE_RPC_URL" --fork-block-number 67112655 --port "$PORT" --silent &
ANVIL=$!
trap 'kill $ANVIL' EXIT
for _ in $(seq 50); do cast chain-id --rpc-url "$LOCAL" >/dev/null 2>&1 && break; sleep 0.2; done
[ "$(cast chain-id --rpc-url "$LOCAL")" = 8453 ]

KEY=$(cast keccak "ravenport attack-cost crosscheck")
cast rpc anvil_setBalance "$(cast wallet address --private-key "$KEY")" 0xde0b6b3a7640000 --rpc-url "$LOCAL" >/dev/null
USDC=0x833589fCD6eDb6E08f4c7C32D4f71b54bdA02913
SPENDER=0x000000000000000000000000000000000000cafE

gas() {
  local hash
  hash=$(cast send --private-key "$KEY" --rpc-url "$LOCAL" --async "$@")
  cast receipt "$hash" gasUsed --rpc-url "$LOCAL"
}

RECEIPTS=$(printf '%s ' \
  "$(gas 0x000000000000000000000000000000000000bEEF --value 0.0001ether)" \
  "$(gas 0x8004A169FB4a3325136EB29fA0ceB6D2e539a432 'register(string)' 'https://agent.example/.well-known/registration.json')" \
  "$(gas "$USDC" 'approve(address,uint256)' "$SPENDER" 100000000)" \
  "$(gas "$USDC" 'approve(address,uint256)' "$SPENDER" 0)")

python3 -I - "$DIR/raw/gas_accounting.json" $RECEIPTS <<'EOF'
import json, sys
steps = json.load(open(sys.argv[1]))["steps"]
receipts = [int(x) for x in sys.argv[2:]]
ok = True
for step, receipt in zip(steps, receipts, strict=True):
    match = step["l2Gas"] == receipt
    ok &= match
    print(json.dumps({"step": step["step"], "forgeL2Gas": step["l2Gas"], "anvilReceiptGasUsed": receipt, "match": match}))
print("VERIFIED" if ok else "NOT VERIFIED")
sys.exit(0 if ok else 1)
EOF
