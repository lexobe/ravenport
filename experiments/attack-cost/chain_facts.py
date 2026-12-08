#!/usr/bin/env python3
"""Collects the on-chain facts the cost table and threat model rely on, with read-only RPC calls
to Base (cast call / cast rpc; nothing is signed or sent). Writes chain-facts.json.

Usage: BASE_RPC_URL=https://mainnet.base.org python3 -I experiments/attack-cost/chain_facts.py
"""

import json
import os
import statistics
import subprocess
from pathlib import Path

HERE = Path(__file__).resolve().parent
RPC = os.environ["BASE_RPC_URL"]
BLOCK = "67112655"
CAST = str(Path.home() / ".foundry/bin/cast")
REGISTRY = "0x8004A169FB4a3325136EB29fA0ceB6D2e539a432"
GPO = "0x420000000000000000000000000000000000000F"
ETH_USD = "0xa4250cE1aA15Ff4cb5E5a8655293b65694e436Ed"
IMPL_SLOT = "0x360894a13ba1a3210667c828492db98dca3e2076cc3735a920a3ca505d382bbc"
OFFICIAL_CODEHASH = {
    # safe-global/safe-deployments src/assets/v1.4.1/*.json, deployments.canonical.codeHash
    "SafeProxyFactory 1.4.1": ("0x4e1DCf7AD4e460CfD30791CCC4F9c8a4f820ec67",
                               "0x50c3cdc4074750a7a974204a716c999edd37482f907608d960b2b025ee0b3317"),
    "SafeL2 1.4.1": ("0x29fcB43b46531BcA003ddC8FCB67FFE91900C762",
                     "0xb1f926978a0f44a2c0ec8fe822418ae969bd8c3f18d61e5103100339894f81ff"),
    "CompatibilityFallbackHandler 1.4.1": ("0xfd0732Dc9E303f09fCEf3a7388Ad10A83459Ec99",
                                           "0x7c6007a5d711cea8dfd5d91f5940ec29c7f200fe511eb1fc1397b367af3c42f9"),
}


def cast(*args, block=True):
    cmd = [CAST, *args, "--rpc-url", RPC] + (["--block", BLOCK] if block else [])
    return subprocess.run(cmd, check=True, capture_output=True, text=True).stdout.strip()


def codehash(addr):
    code = cast("code", addr)
    return subprocess.run([CAST, "keccak", code], check=True, capture_output=True, text=True).stdout.strip()


def call(addr, sig):
    out = cast("call", addr, sig)
    return out.strip('"') if out.startswith('"') else out.split(" ")[0]


def code_size(addr):
    return (len(cast("code", addr)) - 2) // 2


def head(tag):
    b = json.loads(cast("rpc", "eth_getBlockByNumber", tag, "false", block=False))
    return {"number": int(b["number"], 16), "timestamp": int(b["timestamp"], 16)}


def main():
    owner = call(REGISTRY, "owner()(address)")
    impl = "0x" + cast("storage", REGISTRY, IMPL_SLOT)[-40:]
    fee_history = json.loads(cast("rpc", "eth_feeHistory", "5", hex(int(BLOCK)), "[10,50,90]", block=False))
    medians = [int(r[1], 16) for r in fee_history["reward"]]
    latest, safe, finalized = head("latest"), head("safe"), head("finalized")
    round_data = cast("call", ETH_USD, "latestRoundData()(uint80,int256,uint256,uint256,uint80)").split("\n")

    facts = {
        "forkBlock": int(BLOCK),
        "forkBlockTimestamp": int(cast("block", BLOCK, "-f", "timestamp", block=False)),
        "identityRegistry": {
            "address": REGISTRY,
            "proxyImplementation": impl,
            "owner": owner,
            "ownerCodeSize": code_size(owner),
            "ownerNonce": int(cast("nonce", owner)),
            "version": call(REGISTRY, "getVersion()(string)"),
            "name": call(REGISTRY, "name()(string)"),
        },
        "fees": {
            "l2BaseFeeWei": int(cast("block", BLOCK, "-f", "baseFeePerGas", block=False)),
            "priorityFeeMedianWeiLast5Blocks": medians,
            "priorityFeeMedianWei": int(statistics.median(medians)),
            "gasPriceOracle": {f: call(GPO, f"{f}()(uint256)") for f in
                               ["l1BaseFee", "blobBaseFee", "baseFeeScalar", "blobBaseFeeScalar"]},
            "isIsthmus": call(GPO, "isIsthmus()(bool)"),
            "isJovian": call(GPO, "isJovian()(bool)"),
            "operatorFeeWeiFor100kGas": cast("call", GPO, "getOperatorFee(uint256)(uint256)", "100000").split(" ")[0],
        },
        "ethUsd": {
            "feed": ETH_USD,
            "description": call(ETH_USD, "description()(string)"),
            "answer": int(round_data[1].split(" ")[0]) / 1e8,
            "updatedAt": int(round_data[3].split(" ")[0]),
            "source": "Chainlink feed directory reference-data-directory.vercel.app/feeds-ethereum-mainnet-base-1.json, path eth-usd-svr",
        },
        "walletCodehashes": {
            name: {"address": a, "official": h, "onchain": codehash(a), "match": codehash(a) == h}
            for name, (a, h) in OFFICIAL_CODEHASH.items()
        },
        "coinbaseSmartWalletFactory": {
            "v1.1": {"address": "0xBA5ED110eFDBa3D005bfC882d75358ACBbB85842",
                     "implementation": call("0xBA5ED110eFDBa3D005bfC882d75358ACBbB85842", "implementation()(address)")},
            "source": "github.com/coinbase/smart-wallet README, Deployments",
        },
        "finalityObservedNow": {
            "latest": latest,
            "safe": safe,
            "finalized": finalized,
            "unsafeToFinalizedBlocks": latest["number"] - finalized["number"],
            "unsafeToFinalizedSeconds": latest["timestamp"] - finalized["timestamp"],
            "note": "observed when this script ran, not at the fork block",
        },
    }
    (HERE / "chain-facts.json").write_text(json.dumps(facts, indent=1) + "\n")
    print(json.dumps(facts, indent=1))


if __name__ == "__main__":
    main()
