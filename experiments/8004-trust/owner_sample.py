"""Who owns agents in the official registry, and how agentWallet is used, from a seeded random sample.

Classifies each sampled agent's owner as an EOA, an EIP-7702 delegated EOA (code 0xef0100 || delegate) or a
contract, and its agentWallet as unset, equal to the owner, or a separate address. Reads at the pinned block.

    python3 experiments/8004-trust/owner_sample.py [N] [SEED]
"""

import json
import random
import sys

from chain import PINNED_BLOCK, REGISTRY, Rpc, RpcError, rpc_url

ID_COUNTER_SLOT = "0xa040f782729de4970518741823ec1276cbcd41a0c7493f62d173341566a04e00"
OWNER_OF = "0x6352211e"
GET_AGENT_WALLET = "0x00339509"
# isValidSignature(bytes32 0x22.., bytes 65 x 0x11..): only asks whether the code answers ERC-1271 at all.
IS_VALID_SIGNATURE_PROBE = (
    "0x1626ba7e" + "22" * 32 + hex(64)[2:].rjust(64, "0") + hex(65)[2:].rjust(64, "0") + ("11" * 65).ljust(192, "0")
)


def erc1271_probe(rpc, account, block):
    """'answers' when isValidSignature returns, 'reverts with data' for a custom error (function present), and
    'reverts empty' when the code has no such function, so the owner's own ECDSA signature fails in Ravenport."""
    try:
        rpc("eth_call", [{"to": account, "data": IS_VALID_SIGNATURE_PROBE}, block])
        return "answers"
    except RpcError as e:
        return "reverts with data" if "'data'" in str(e) and "'data': '0x'" not in str(e) else "reverts empty"


def arg(agent_id):
    return hex(agent_id)[2:].rjust(64, "0")


def main():
    n = int(sys.argv[1]) if len(sys.argv) > 1 else 300
    seed = int(sys.argv[2]) if len(sys.argv) > 2 else 8004
    rpc = Rpc(rpc_url())
    b = hex(PINNED_BLOCK)
    minted = int(rpc("eth_getStorageAt", [REGISTRY, ID_COUNTER_SLOT, b]), 16)
    ids = sorted(random.Random(seed).sample(range(minted), n))
    owners = {"eoa": 0, "eip7702": 0, "contract": 0}
    wallets = {"unset": 0, "owner": 0, "other": 0}
    delegates, code_cache, probes, rows = {}, {}, {}, []
    for agent_id in ids:
        owner = "0x" + rpc("eth_call", [{"to": REGISTRY, "data": OWNER_OF + arg(agent_id)}, b])[-40:]
        wallet = "0x" + rpc("eth_call", [{"to": REGISTRY, "data": GET_AGENT_WALLET + arg(agent_id)}, b])[-40:]
        if owner not in code_cache:
            code_cache[owner] = rpc("eth_getCode", [owner, b])
        code = code_cache[owner]
        if code == "0x":
            kind = "eoa"
        elif code.startswith("0xef0100") and len(code) == 2 + 46:
            kind = "eip7702"
            delegate = "0x" + code[8:]
            delegates[delegate] = delegates.get(delegate, 0) + 1
            probes[owner] = {"delegate": delegate, "erc1271": erc1271_probe(rpc, owner, b)}
        else:
            kind = "contract"
        owners[kind] += 1
        w = "unset" if int(wallet, 16) == 0 else ("owner" if wallet == owner else "other")
        wallets[w] += 1
        rows.append({"agentId": agent_id, "owner": owner, "ownerKind": kind, "wallet": w})
    json.dump(
        {
            "block": PINNED_BLOCK,
            "agentsMinted": minted,
            "sample": n,
            "seed": seed,
            "distinctOwners": len(code_cache),
            "ownerKind": owners,
            "agentWallet": wallets,
            "eip7702Delegates": delegates,
            "eip7702Erc1271Probe": probes,
            "rpcCalls": rpc.calls,
            "rows": rows,
        },
        sys.stdout,
        indent=2,
    )
    print()


if __name__ == "__main__":
    main()
