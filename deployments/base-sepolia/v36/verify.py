# SPDX-License-Identifier: MIT
"""Read-only verification of public deployment facts. No wallet or transaction APIs."""
from pathlib import Path
import argparse
import http.client
import json
import time

from eth_utils import keccak

ROOT = Path(__file__).resolve().parent
DATA = json.loads((ROOT / "deployment.json").read_text())
CONTRACTS = DATA["contracts"]
HEIGHT = DATA["observed"]["finalizedBlock"]
ENDPOINTS = ("sepolia.base.org", "base-sepolia.gateway.tenderly.co")


def check(ok, label):
    if not ok:
        raise ValueError(f"Mismatch or incomplete evidence: {label}")


def code_hash(value):
    return "0x" + keccak(value).hex()


def offline():
    build = json.loads((ROOT / "build.json").read_text())
    sources = set()
    for name, spec in build["artifacts"].items():
        abi = json.loads((ROOT / "abi" / (name + ".json")).read_text())
        check(len(abi) > 0, name)
        for signature, selector in spec["selectors"].items():
            check(keccak(text=signature)[:4].hex() == selector, signature)
        for path, expected in spec["sourceKeccak256"].items():
            if path.startswith(("src/", "script/")):
                f = ROOT / "source" / (path + ".txt")
                check(code_hash(f.read_bytes()) == expected, path)
                sources.add(path)
    txs = DATA["transactions"]
    check(DATA["chainId"] == 84532 and len(sources) == 5, "scope")
    check(len(txs) == len({t["hash"] for t in txs}) == 14, "transaction set")
    for t in txs:
        check(t["block"] <= t["finalizedThrough"] <= HEIGHT, t["action"])
        check(sum(int(t[k]) for k in ("l1FeeWei", "l2FeeWei", "operatorFeeWei"))
              == int(t["feeWei"]), "fee sum")
    print("Local checks passed. No chain state established.", flush=True)


def query(host, method, params):
    check(host in ENDPOINTS and method in {
        "eth_chainId", "eth_getBlockByNumber", "eth_getCode", "eth_getStorageAt",
        "eth_call", "eth_getTransactionReceipt", "eth_getBalance"
    }, "read method")
    conn = http.client.HTTPSConnection(host, timeout=15)
    payload = dict(jsonrpc="2.0", id=1, method=method, params=params)
    try:
        conn.request("POST", "/", json.dumps(payload), {"Content-Type": "application/json"})
        response = conn.getresponse()
        if response.status != 200:
            raise RuntimeError(f"{host}: {method} returned HTTP {response.status}")
        row = json.loads(response.read(4194304))
        check(row.get("id") == 1 and "error" not in row and row.get("result") is not None,
              f"{host} {method}")
        return row["result"]
    finally:
        conn.close()


def verify(host):
    def get(method, *params):
        time.sleep(0.35)
        return query(host, method, list(params))

    def block(tag):
        return get("eth_getBlockByNumber", tag, False)

    check(int(get("eth_chainId"), 16) == 84532, "network")
    check(int(block("finalized")["number"], 16) >= HEIGHT, "finality")
    tag = hex(HEIGHT)
    anchor = block(tag)
    check(anchor["number"] == tag and anchor["hash"] == DATA["observed"]["blockHash"]
          and all(anchor[k] == DATA["observed"][k] for k in ("stateRoot", "receiptsRoot")),
          "anchor")
    for t in DATA["transactions"]:
        receipt = get("eth_getTransactionReceipt", t["hash"])
        check(receipt["status"] == "0x1" and receipt["transactionHash"] == t["hash"]
              and int(receipt["blockNumber"], 16) == t["block"]
              and int(receipt["transactionIndex"], 16) == t["index"], t["action"])
        check(int(receipt["gasUsed"], 16) * int(receipt["effectiveGasPrice"], 16)
              == int(t["l2FeeWei"]), "L2 fee")
        check(int(receipt["l1Fee"], 16) == int(t["l1FeeWei"]), "L1 fee")
        if t["action"] in CONTRACTS:
            expected = CONTRACTS[t["action"]]["address"]
            if t["action"].endswith("Safe"):
                check(any(log["address"].lower() == expected for log in receipt["logs"]),
                      "Safe initializer")
            else:
                check((receipt["contractAddress"] or "").lower() == expected, t["action"])
        else:
            check(receipt["to"].lower() == CONTRACTS["nesp"]["address"], "core call")
    print(host, "14 successful receipts", flush=True)
    for label, c in CONTRACTS.items():
        code = bytes.fromhex(get("eth_getCode", c["address"], tag)[2:])
        check(len(code) == c["length"] and code_hash(code) == c["keccak"], label)
    for proxy, target in (("proxy", "implementation"), ("registry", "registryImplementation")):
        word = get("eth_getStorageAt", CONTRACTS[proxy]["address"],
                   DATA["eip1967ImplementationSlot"], tag)
        check(word == "0x" + "00" * 12 + CONTRACTS[target]["address"][2:], proxy)
    addresses = {c["address"] for c in CONTRACTS.values()}
    for v in DATA["views"]:
        check(set(v["call"]) == {"to", "data"} and v["call"]["to"] in addresses, "view")
        check(get("eth_call", v["call"], tag) == v["expected"], v["name"])
    check(int(get("eth_getBalance", CONTRACTS["nesp"]["address"], tag), 16)
          == DATA["observed"]["contractNativeBalanceWei"], "core balance")
    check(block(tag)["hash"] == anchor["hash"], "anchor changed")
    print(host, "verified snapshot", HEIGHT, flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--network", action="store_true", help="Contact both public RPCs")
    args = parser.parse_args()
    offline()
    if args.network:
        for endpoint in ENDPOINTS:
            verify(endpoint)
