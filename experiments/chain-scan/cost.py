"""Measured cost of minting one ERC-8004 identity on Base: the price of one more Sybil agent.

Takes the most recent Registered events before PIN_BLOCK (within the logs RPC's reach), reads each
transaction receipt, and reports gasUsed, effective gas price and total fee (L2 execution + L1 data
fee) in wei. A tx that registers k agents counts as k mints at fee/k.
Writes results/mint-cost.json.
Usage: python3 cost.py [max_txs] [lookback_blocks]
"""

import collections
import json
import os
import sys

from logs import logs
from payments import receipt
from rpc import IDENTITY_REGISTRY, PIN_BLOCK, RESULTS

REGISTERED = "0xca52e62c367d81bb2e328eb795f7c7ba24afb478408a26c0e201d155c449bc4a"


def quantiles(xs):
    xs = sorted(xs)
    q = lambda p: xs[min(len(xs) - 1, int(p * len(xs)))]
    return {"n": len(xs), "min": xs[0], "p10": q(0.1), "p50": q(0.5), "p90": q(0.9), "max": xs[-1]}


def main():
    max_txs = int(sys.argv[1]) if len(sys.argv) > 1 else 100
    lookback = int(sys.argv[2]) if len(sys.argv) > 2 else 2_000_000
    ev = logs(IDENTITY_REGISTRY, PIN_BLOCK - lookback + 1, PIN_BLOCK, [REGISTERED])
    per_tx = collections.Counter(l[2] for l in ev)
    txs = sorted(per_tx, key=lambda t: max(l[0] for l in ev if l[2] == t), reverse=True)[:max_txs]
    fees, gas, price, per_mint = [], [], [], []
    for tx in txs:
        r = receipt(tx)
        g, p = int(r["gasUsed"], 16), int(r["effectiveGasPrice"], 16)
        fee = g * p + int(r.get("l1Fee", "0x0"), 16)
        k = per_tx[tx]
        gas.append(g // k)
        price.append(p)
        fees.append(fee)
        per_mint.append(fee // k)
    result = {
        "pin_block": PIN_BLOCK,
        "lookback_blocks": lookback,
        "registered_events_in_lookback": len(ev),
        "txs_measured": len(txs),
        "mints_per_tx": quantiles([per_tx[t] for t in txs]),
        "gas_per_mint": quantiles(gas),
        "effective_gas_price_wei": quantiles(price),
        "fee_per_mint_wei": quantiles(per_mint),
    }
    os.makedirs(RESULTS, exist_ok=True)
    with open(os.path.join(RESULTS, "mint-cost.json"), "w") as f:
        json.dump(result, f, indent=1)
    print(json.dumps(result["fee_per_mint_wei"]))


if __name__ == "__main__":
    main()
