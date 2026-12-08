"""Cross-check the multicall snapshot against direct eth_calls, and record registry growth.

1. For a seeded sample of agentIds, call ownerOf / tokenURI / getAgentWallet directly at PIN_BLOCK
   and compare with cache/state. Any mismatch fails the run.
2. Read the registry's _lastId storage slot at evenly spaced blocks from deployment to PIN_BLOCK.
Writes results/verify.json and results/growth.json.
"""

import json
import os
import random

from fetch import load_state
from payments import deploy_block
from rpc import IDENTITY_REGISTRY, PIN_BLOCK, RESULTS, RpcError, call
from state import LAST_ID_SLOT, SEL, as_address, as_string, word

SAMPLE = 60


def direct(sel, i):
    try:
        return bytes.fromhex(call("eth_call", [{"to": IDENTITY_REGISTRY, "data": "0x" + SEL[sel] + word(i)}, hex(PIN_BLOCK)])[2:])
    except RpcError:
        return None


def main():
    rows = load_state()
    ids = sorted(random.Random(42).sample(range(len(rows)), SAMPLE))
    mismatches = []
    for i in ids:
        o, u, w = (direct(s, i) for s in ("ownerOf", "tokenURI", "getAgentWallet"))
        got = [i, as_address(o) if o is not None else None, as_string(u) if u is not None else None, as_address(w) if w is not None else None]
        if got != rows[i]:
            mismatches.append({"agentId": i, "direct": got[1:], "snapshot": rows[i][1:]})
    os.makedirs(RESULTS, exist_ok=True)
    with open(os.path.join(RESULTS, "verify.json"), "w") as f:
        json.dump({"pin_block": PIN_BLOCK, "sampled_ids": ids, "mismatches": mismatches}, f, indent=1)
    start = deploy_block(IDENTITY_REGISTRY)
    points = []
    for k in range(41):
        b = start + (PIN_BLOCK - start) * k // 40
        n = int(call("eth_getStorageAt", [IDENTITY_REGISTRY, LAST_ID_SLOT, hex(b)]), 16)
        ts = int(call("eth_getBlockByNumber", [hex(b), False])["timestamp"], 16)
        points.append({"block": b, "timestamp": ts, "agents_minted": n})
    with open(os.path.join(RESULTS, "growth.json"), "w") as f:
        json.dump({"deploy_block": start, "points": points}, f, indent=1)
    print(f"{len(ids)} sampled, {len(mismatches)} mismatches; minted at pin {points[-1]['agents_minted']}")
    assert not mismatches


if __name__ == "__main__":
    main()
