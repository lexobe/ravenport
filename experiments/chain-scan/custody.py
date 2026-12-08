"""Who actually holds the agents: did the current owner ever send a transaction?

register() mints to msg.sender, so an owner that is an EOA with nonce 0 at PIN_BLOCK never called
register itself: the agent was minted by another account and transferred to it (transfer also
clears agentWallet). For a seeded sample of agents per stratum (fetch.py strata), read the owner's
nonce and code size at PIN_BLOCK. Writes results/custody.json.
Usage: python3 custody.py [per_stratum]
"""

import collections
import json
import os
import random
import sys

from fetch import load_state, platform_hosts, stratum
from rpc import PIN_BLOCK, RESULTS, call
from stats import wilson

ZERO = "0x" + "0" * 40


def main():
    n = int(sys.argv[1]) if len(sys.argv) > 1 else 100
    rows = [r for r in load_state() if r[1] is not None]
    platforms = platform_hosts(rows)
    strata = collections.defaultdict(list)
    for r in rows:
        strata[stratum(r[2], platforms)].append(r)
    rng = random.Random(7)
    out = {}
    for s in sorted(strata):
        sample = rng.sample(strata[s], min(n, len(strata[s])))
        c = collections.Counter()
        for _, owner, _, wallet in sample:
            nonce = int(call("eth_getTransactionCount", [owner, hex(PIN_BLOCK)]), 16)
            code = len(call("eth_getCode", [owner, hex(PIN_BLOCK)])) > 2
            kind = "contract" if code else "eoa_never_sent_tx" if nonce == 0 else "eoa_active"
            c[kind] += 1
            c[kind + ("_wallet_zero" if wallet in (None, ZERO) else "_wallet_set")] += 1
        out[s] = {"population": len(strata[s]), "sampled": len(sample), **{k: wilson(v, len(sample)) for k, v in sorted(c.items())}}
    os.makedirs(RESULTS, exist_ok=True)
    with open(os.path.join(RESULTS, "custody.json"), "w") as f:
        json.dump({"pin_block": PIN_BLOCK, "strata": out}, f, indent=1, sort_keys=True)
    print(json.dumps({s: {k: v["p"] for k, v in d.items() if isinstance(v, dict)} for s, d in out.items()}, indent=0))


if __name__ == "__main__":
    main()
