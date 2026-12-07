"""Who can upgrade the ERC-8004 Identity Registry on Base, and with what delay.

Reads chain state at the pinned block over JSON-RPC (BASE_RPC_URL, default https://mainnet.base.org),
fetches the implementation's verified source from Sourcify, recompiles it with a local solc, and
lists every transaction the registry owner ever sent. Prints one JSON object.

    python3 experiments/8004-trust/authority.py [--solc PATH] [--skip-history]
"""

import argparse
import json
import os
import re
import subprocess
import sys
import tempfile

from chain import (
    ADMIN_SLOT,
    BEACON_SLOT,
    IMPL_SLOT,
    PINNED_BLOCK,
    REGISTRY,
    Rpc,
    get_json,
    get_raw,
    rpc_url,
    slot_address,
)

SOURCIFY = "https://sourcify.dev/server/v2/contract/8453/{}?fields=all"
OFFICIAL_SOURCE = (
    "https://api.github.com/repos/erc-8004/erc-8004-contracts/contents/contracts/IdentityRegistryUpgradeable.sol"
)
MAIN_SOURCE = "project/contracts/IdentityRegistryUpgradeable.sol"
DEFAULT_SOLC = os.path.expanduser("~/.local/share/svm/0.8.24/solc-0.8.24")
INITIALIZABLE_SLOT = "0xf0c57e16840df040f15088dc2f81fe391c3923bec73e23a9662efc9c229c6a00"
OWNABLE_SLOT = "0x9016d09d72d40fdae2fd8ceac6b6234c7706214fd39c1cd1e609a0528c199300"
SELECTORS = {
    "0x4f1ef286": "upgradeToAndCall(address,bytes)",
    "0xf2fde38b": "transferOwnership(address)",
    "0x715018a6": "renounceOwnership()",
    "0x8129fc1c": "initialize()",
    "0xc4d66de8": "initialize(address)",
}


def push4_values(code_hex):
    """PUSH4 immediates in runtime code, stopping at the CBOR metadata."""
    code = bytes.fromhex(code_hex[2:])
    out, i = [], 0
    while i < len(code):
        op = code[i]
        if op == 0xFE:
            break
        if 0x60 <= op <= 0x7F:
            n = op - 0x5F
            if n == 4:
                out.append("0x" + code[i + 1 : i + 5].hex())
            i += n
        i += 1
    return out


def recompile(std_input, solc, address):
    std_input = dict(std_input)
    std_input["settings"] = dict(std_input["settings"])
    std_input["settings"]["outputSelection"] = {
        MAIN_SOURCE: {"IdentityRegistryUpgradeable": ["evm.deployedBytecode.object", "evm.deployedBytecode.immutableReferences"]}
    }
    with tempfile.TemporaryDirectory() as tmp:
        out = subprocess.run(
            [solc, "--standard-json"], input=json.dumps(std_input), capture_output=True, text=True, cwd=tmp, check=True
        )
    result = json.loads(out.stdout)
    errors = [e for e in result.get("errors", []) if e["severity"] == "error"]
    if errors:
        raise RuntimeError(errors)
    deployed = result["contracts"][MAIN_SOURCE]["IdentityRegistryUpgradeable"]["evm"]["deployedBytecode"]
    code = bytearray.fromhex(deployed["object"])
    patched = 0
    word = bytes.fromhex(address[2:].rjust(64, "0"))
    for refs in deployed["immutableReferences"].values():
        for ref in refs:
            code[ref["start"] : ref["start"] + ref["length"]] = word
            patched += 1
    return "0x" + code.hex(), patched


def solc_version(solc):
    out = subprocess.run([solc, "--version"], capture_output=True, text=True, check=True).stdout
    return re.search(r"Version: (\S+)", out).group(1)


def nonce_changes(rpc, addr, lo, hi, n_lo, n_hi, out):
    """Blocks in (lo, hi] where addr's nonce increases, found by bisection."""
    if n_lo == n_hi:
        return
    if hi - lo == 1:
        out.append((hi, n_lo, n_hi))
        return
    mid = (lo + hi) // 2
    n_mid = rpc.nonce(addr, mid)
    nonce_changes(rpc, addr, lo, mid, n_lo, n_mid, out)
    nonce_changes(rpc, addr, mid, hi, n_mid, n_hi, out)


def owner_history(rpc, owner, block):
    changes = []
    nonce_changes(rpc, owner, 0, block, rpc.nonce(owner, 0), rpc.nonce(owner, block), changes)
    txs = []
    for b, n_before, n_after in changes:
        blk = rpc("eth_getBlockByNumber", [hex(b), True])
        sent = [t for t in blk["transactions"] if t["from"].lower() == owner.lower()]
        for t in sent:
            data = t.get("input", "0x")
            selector = data[:10] if len(data) >= 10 else data
            entry = {
                "block": b,
                "nonce": int(t["nonce"], 16),
                "hash": t["hash"],
                "to": t["to"],
                "type": int(t.get("type", "0x0"), 16),
                "selector": selector,
                "function": SELECTORS.get(selector),
                "toRegistry": (t["to"] or "").lower() == REGISTRY,
                "authorizationList": len(t.get("authorizationList") or []),
            }
            if entry["function"] == "upgradeToAndCall(address,bytes)":
                entry["newImplementation"] = "0x" + data[10 + 24 : 10 + 64]
            txs.append(entry)
        if len(sent) != n_after - n_before:
            txs.append({"block": b, "unexplainedNonceIncrements": n_after - n_before - len(sent)})
    return txs


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--solc", default=os.environ.get("SOLC_0_8_24", DEFAULT_SOLC))
    ap.add_argument("--skip-history", action="store_true")
    args = ap.parse_args()

    rpc = Rpc(rpc_url())
    b = PINNED_BLOCK
    proxy_code = rpc.code(REGISTRY, b)
    impl = slot_address(rpc.storage(REGISTRY, IMPL_SLOT, b))
    owner = slot_address(rpc.call(REGISTRY, "0x8da5cb5b", b))
    owner_code = rpc.code(owner, b)

    sourcify = get_json(SOURCIFY.format(impl))
    onchain_impl = rpc.code(impl, b)
    recompiled, patched = recompile(sourcify["stdJsonInput"], args.solc, impl)
    source = sourcify["sources"][MAIN_SOURCE]["content"]
    try:
        official = get_raw(OFFICIAL_SOURCE).decode()
        official_match = official == source
    except Exception as e:  # network or rate limit; reported, not fatal
        official_match = f"unavailable: {e}"
    authorize = re.search(r"function _authorizeUpgrade\([^)]*\)[^{]*\{[^}]*\}", source).group(0)
    proxy_sourcify = get_json(SOURCIFY.format(REGISTRY))

    result = {
        "rpc": rpc.url,
        "block": b,
        "registry": REGISTRY,
        "proxy": {
            "codeSize": (len(proxy_code) - 2) // 2,
            "push4Immediates": push4_values(proxy_code),
            "implementationSlot": impl,
            "adminSlot": rpc.storage(REGISTRY, ADMIN_SLOT, b),
            "beaconSlot": rpc.storage(REGISTRY, BEACON_SLOT, b),
            "sourcify": {
                "match": proxy_sourcify.get("match"),
                "contract": proxy_sourcify["compilation"]["fullyQualifiedName"],
            },
        },
        "implementation": {
            "address": impl,
            "sourcify": {
                "runtimeMatch": sourcify.get("runtimeMatch"),
                "creationMatch": sourcify.get("creationMatch"),
                "contract": sourcify["compilation"]["fullyQualifiedName"],
                "compiler": sourcify["compilation"]["compilerVersion"],
            },
            "recompiled": {
                "solc": solc_version(args.solc),
                "immutableWordsPatched": patched,
                "runtimeEqualsOnchain": recompiled.lower() == onchain_impl.lower(),
                "runtimeSize": (len(onchain_impl) - 2) // 2,
            },
            "sourceEqualsOfficialRepo": official_match,
            "authorizeUpgrade": re.sub(r"\s+", " ", authorize),
            "getVersion": bytes.fromhex(rpc.call(REGISTRY, "0x0d8e6e2c", b)[2:])[64:].rstrip(b"\0").decode(),
            "initializedVersion": int(rpc.storage(REGISTRY, INITIALIZABLE_SLOT, b), 16) & 0xFFFFFFFFFFFFFFFF,
        },
        "owner": {
            "address": owner,
            "ownableSlot": slot_address(rpc.storage(REGISTRY, OWNABLE_SLOT, b)),
            "code": owner_code,
            "isEOA": owner_code in ("0x", ""),
            "nonce": rpc.nonce(owner, b),
        },
    }
    if not args.skip_history:
        txs = owner_history(rpc, owner, b)
        result["owner"]["transactions"] = txs
        result["owner"]["upgradesSent"] = [t for t in txs if t.get("function") == "upgradeToAndCall(address,bytes)"]
        result["owner"]["allNonceIncrementsExplained"] = not any("unexplainedNonceIncrements" in t for t in txs)
        result["owner"]["anyTypeFourTx"] = any(t.get("type") == 4 for t in txs)
    result["rpcCalls"] = rpc.calls
    json.dump(result, sys.stdout, indent=2)
    print()


if __name__ == "__main__":
    main()
