"""Off-chain reader prototype: tags each Ravenport OrderPlaced with registry-trust signals.

For every filled agent slot it computes four tags against a per-registry baseline (a block at which the
registry's code was audited, the audited implementation addresses, and the upgrade key's nonce then):

  implAtBlock   EIP-1967 implementation slot read with eth_getStorageAt at the order's block is audited.
  upgradeEpoch  every registry Upgraded event after the baseline and before the order names an audited
                implementation (needs eth_getLogs over the registry).
  ownerKeyQuiet the registry owner's nonce at the order's block equals its baseline nonce (valid while the
                owner is an EOA: any upgrade or EIP-7702 delegation by it bumps the nonce).
  ownerMatches  ownerOf(agentId) read with eth_call at the order's block equals the owner OrderPlaced recorded.

    python3 experiments/8004-trust/reader.py RPC RAVENPORT FROM_BLOCK TO_BLOCK BASELINE_JSON

BASELINE_JSON maps a registry address to {"block", "audited": [impl, ...], "owner", "ownerNonce"}.
"""

import json
import sys

from chain import IMPL_SLOT, UPGRADED_TOPIC, Rpc, slot_address

ORDER_PLACED_TOPIC = "0xb0ff7ff0b8b8ee59efc92c3fb6b61c515d739a69666a02cb3e6f0ca221008887"
OWNER_OF = "0x6352211e"
ZERO = "0x" + "0" * 40
TAGS = ("implAtBlock", "upgradeEpoch", "ownerKeyQuiet", "ownerMatches")


def decode_order_placed(log):
    data = log["data"]
    addr = [("0x" + data[2 + 64 * i : 2 + 64 * (i + 1)][-40:]) for i in range(7)]
    return {
        "orderId": int(log["topics"][1], 16),
        "block": int(log["blockNumber"], 16),
        "logIndex": int(log["logIndex"], 16),
        "tx": log["transactionHash"],
        "slots": [
            {"role": "client", "agentId": int(log["topics"][2], 16), "registry": addr[3], "owner": addr[5]},
            {"role": "contractor", "agentId": int(log["topics"][3], 16), "registry": addr[4], "owner": addr[6]},
        ],
    }


def tag_orders(rpc, ravenport, from_block, to_block, baseline):
    calls = {t: 0 for t in TAGS}

    def read(tag, method, params):
        calls[tag] += 1
        return rpc(method, params)

    span = {"fromBlock": hex(from_block), "toBlock": hex(to_block)}
    logs = rpc("eth_getLogs", [{"address": ravenport, "topics": [ORDER_PLACED_TOPIC], **span}])
    upgrades = {
        registry: read(
            "upgradeEpoch",
            "eth_getLogs",
            [{"address": registry, "fromBlock": hex(base["block"] + 1), "toBlock": hex(to_block), "topics": [UPGRADED_TOPIC]}],
        )
        for registry, base in baseline.items()
    }
    rows = []
    for log in logs:
        order = decode_order_placed(log)
        position = (order["block"], order["logIndex"])
        b = hex(order["block"])
        for slot in order["slots"]:
            registry = slot["registry"]
            if registry == ZERO:
                continue
            row = {"orderId": order["orderId"], "block": order["block"], "tx": order["tx"], **slot}
            rows.append(row)
            base = baseline.get(registry)
            if base is None:
                row["tags"] = {t: "UNKNOWN_REGISTRY" for t in TAGS}
                continue
            audited = {a.lower() for a in base["audited"]}
            impl = slot_address(read("implAtBlock", "eth_getStorageAt", [registry, IMPL_SLOT, b]))
            targets = [
                "0x" + u["topics"][1][-40:]
                for u in upgrades[registry]
                if (int(u["blockNumber"], 16), int(u["logIndex"], 16)) < position
            ]
            unaudited = [t for t in targets if t not in audited]
            nonce = int(read("ownerKeyQuiet", "eth_getTransactionCount", [base["owner"], b]), 16)
            owner_call = {"to": registry, "data": OWNER_OF + hex(slot["agentId"])[2:].rjust(64, "0")}
            state_owner = slot_address(read("ownerMatches", "eth_call", [owner_call, b]))
            row["observed"] = {
                "implAtBlock": impl,
                "unauditedUpgradesBefore": unaudited,
                "ownerNonce": nonce,
                "ownerOfAtBlock": state_owner,
            }
            row["tags"] = {
                "implAtBlock": "ok" if impl in audited else "FLAG",
                "upgradeEpoch": "ok" if not unaudited else "FLAG",
                "ownerKeyQuiet": "ok" if nonce == base["ownerNonce"] else "FLAG",
                "ownerMatches": "ok" if state_owner == slot["owner"] else "FLAG",
            }
    return rows, calls


def main():
    rpc_url, ravenport, from_block, to_block, baseline_path = sys.argv[1:6]
    with open(baseline_path) as f:
        baseline = json.load(f)
    rows, calls = tag_orders(Rpc(rpc_url), ravenport, int(from_block), int(to_block), baseline)
    json.dump({"rows": rows, "rpcCallsByTag": calls}, sys.stdout, indent=2)
    print()


if __name__ == "__main__":
    main()
