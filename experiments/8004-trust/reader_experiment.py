"""Runs honest and forged orders on a local anvil fork of Base, then scores the reader's tags against them.

Every transaction goes to the anvil process this script starts on 127.0.0.1; nothing is sent to a public chain.
Needs BASE_RPC_URL (the fork source), anvil and cast on PATH, `forge build` output in out/, and .nesp/.

    python3 experiments/8004-trust/reader_experiment.py
"""

import json
import os
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

from chain import PINNED_BLOCK, REGISTRY, UPGRADED_TOPIC, Rpc
from reader import tag_orders

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
REGISTRY_IMPL = "0x7274e874ca62410a93bd8bf61c69d8045e399c02"
REGISTRY_OWNER = "0x547289319c3e6aedb179c0b8e8af0b5acd062603"
VICTIM_AGENT = 1
VICTIM_OWNER = "0x89e9e1ab11dd1b138b1dce6d6a4a0926aafd5029"
ZERO = "0x" + "0" * 40
ORDER = "(address,address,uint48,uint48,uint48)"
SLOT = "(address,uint256,bytes32,bytes)"
LISTING = "(uint8,string,bytes32)"
AUTH = "(uint8,address,uint256,address,address,address,address,uint48,uint48,uint48,uint8,string,bytes32,bytes32)"
URI = "https://agent.example/svc.json"
WINDOWS = ("259200", "172800", "432000")


def cast(*args):
    return subprocess.run(["cast", *args], capture_output=True, text=True, check=True).stdout.strip()


def key(label):
    return cast("keccak", label)


def address_of(k):
    return cast("wallet", "address", "--private-key", k).lower()


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class Local:
    """JSON-RPC to the anvil fork only."""

    def __init__(self, port):
        self.url = f"http://127.0.0.1:{port}"
        self.rpc = Rpc(self.url)

    def send(self, sender, to, data, value=0):
        tx = {"from": sender, "data": data, "value": hex(value)}
        if to:
            tx["to"] = to
        h = self.rpc("eth_sendTransaction", [tx])
        for _ in range(600):
            receipt = self.rpc("eth_getTransactionReceipt", [h])
            if receipt is not None:
                break
            time.sleep(0.1)
        else:
            raise RuntimeError(f"no receipt for {h}")
        print(f"tx {h} to={to} status={receipt['status']}", file=sys.stderr)
        if receipt["status"] != "0x1":
            raise RuntimeError(f"reverted: {receipt}")
        return receipt

    def deploy(self, sender, artifact, ctor_sig=None, *ctor_args):
        with open(os.path.join(ROOT, artifact)) as f:
            code = json.load(f)["bytecode"]["object"]
        if ctor_sig:
            code += cast("abi-encode", ctor_sig, *ctor_args)[2:]
        return self.send(sender, None, code)["contractAddress"].lower()

    def call(self, to, sig, *args):
        return cast("call", "--rpc-url", self.url, to, sig, *args)


def order_tuple(contractor):
    return f"({contractor},{ZERO},{','.join(WINDOWS)})"


def signed_slot(local, ravenport, nesp, agent_key, agent_id, nonce, client, contractor):
    auth = f"(1,{REGISTRY},{agent_id},{nesp},{client},{contractor},{ZERO},{','.join(WINDOWS)},0,{URI},{'0x' + '11' * 32},{nonce})"
    digest = local.call(ravenport, f"authDigest({AUTH})(bytes32)", auth)
    sig = cast("wallet", "sign", "--no-hash", digest, "--private-key", agent_key)
    return f"({REGISTRY},{agent_id},{nonce},{sig})"


def place_calldata(contractor, slot):
    return cast(
        "calldata",
        f"placeOrder({ORDER},{SLOT},{SLOT},{LISTING},uint256)",
        order_tuple(contractor),
        f"({ZERO},0,{'0x' + '00' * 32},0x)",
        slot,
        f"(0,{URI},{'0x' + '11' * 32})",
        "0",
    )


def run(fork_url):
    port = free_port()
    anvil = subprocess.Popen(
        ["anvil", "--fork-url", fork_url, "--fork-block-number", str(PINNED_BLOCK), "--port", str(port),
         "--auto-impersonate", "--silent", "--no-rate-limit"],
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )
    try:
        local = Local(port)
        for _ in range(120):
            try:
                local.rpc("eth_blockNumber", [])
                break
            except Exception:
                time.sleep(0.5)
        return scenario(local)
    finally:
        anvil.terminate()
        anvil.wait()


def scenario(local):
    deployer, buyer, seller = (address_of(key(f"reader.{n}")) for n in ("deployer", "buyer", "seller"))
    seller_owner_key, attacker_key = key("reader.sellerOwner"), key("reader.attacker")
    seller_owner, attacker = address_of(seller_owner_key), address_of(attacker_key)
    attacker_client, attacker_contractor = (address_of(key(f"reader.{n}")) for n in ("attackerClient", "attackerContractor"))
    for a in (deployer, buyer, seller_owner, attacker_client, REGISTRY_OWNER):
        local.rpc("anvil_setBalance", [a, hex(10**20)])
    for a in (seller_owner, attacker):
        assert local.rpc("eth_getCode", [a, "latest"]) == "0x", f"{a} has code on the fork"

    nesp = local.deploy(deployer, ".nesp/NESPCore.json", "f(address)", deployer)
    impl = local.deploy(deployer, "out/Ravenport.sol/Ravenport.json")
    init = cast("calldata", "initialize(address,address)", nesp, deployer)
    ravenport = local.deploy(deployer, "out/ERC1967Proxy.sol/ERC1967Proxy.json", "f(address,bytes)", impl, init)
    seller_agent = int(local.send(seller_owner, REGISTRY, cast("calldata", "register()"))["logs"][0]["topics"][3], 16)
    start = int(local.rpc("eth_blockNumber", []), 16)

    labels = {}

    def legit(nonce, label):
        slot = signed_slot(local, ravenport, nesp, seller_owner_key, seller_agent, nonce, buyer, seller)
        labels[local.send(buyer, ravenport, place_calldata(seller, slot))["transactionHash"]] = label

    def forged(nonce, label):
        slot = signed_slot(local, ravenport, nesp, attacker_key, VICTIM_AGENT, nonce, attacker_client, attacker_contractor)
        labels[local.send(attacker_client, ravenport, place_calldata(attacker_contractor, slot))["transactionHash"]] = label

    def upgrade(evil, data="0x"):
        return local.send(REGISTRY_OWNER, REGISTRY, cast("calldata", "upgradeToAndCall(address,bytes)", evil, data))

    n = iter("0x" + f"{i:064x}" for i in range(1, 100))
    legit(next(n), "honest: before any upgrade")

    stealth = local.deploy(deployer, "out/EvilRegistry.sol/StealthEvilRegistry.json", "f(address)", REGISTRY_IMPL)
    upgrade(stealth, cast("calldata", "seize(uint256,address)", str(VICTIM_AGENT), attacker))
    forged(next(n), "forged: stealth upgrade, owner rewritten, implementation restored")
    upgrade(stealth, cast("calldata", "seize(uint256,address)", str(VICTIM_AGENT), VICTIM_OWNER))
    legit(next(n), "honest: after the stealth attack was undone")

    atomic = local.deploy(deployer, "out/EvilRegistry.sol/AtomicEvilRegistry.json", "f(address)", REGISTRY_IMPL)
    slot = signed_slot(local, ravenport, nesp, attacker_key, VICTIM_AGENT, next(n), REGISTRY, attacker_contractor)
    act = cast("calldata", "act(uint256,address,address,bytes)", str(VICTIM_AGENT), attacker, ravenport,
               place_calldata(attacker_contractor, slot))
    labels[upgrade(atomic, act)["transactionHash"]] = "forged: atomic upgrade, every registry slot restored in the same tx"

    persistent = local.deploy(deployer, "out/EvilRegistry.sol/PersistentEvilRegistry.json",
                              "f(address,uint256,address)", REGISTRY_IMPL, str(VICTIM_AGENT), attacker)
    upgrade(persistent)
    forged(next(n), "forged: persistent malicious implementation")
    legit(next(n), "honest: while the malicious implementation is installed")

    end = int(local.rpc("eth_blockNumber", []), 16)
    baseline = {
        REGISTRY: {
            "block": PINNED_BLOCK,
            "audited": [REGISTRY_IMPL],
            "owner": REGISTRY_OWNER,
            "ownerNonce": local.rpc.nonce(REGISTRY_OWNER, PINNED_BLOCK),
        }
    }
    rows, calls = tag_orders(local.rpc, ravenport, start, end, baseline)
    for row in rows:
        row["label"] = labels[row["tx"]]
        row["forged"] = row["label"].startswith("forged")
    score = {}
    for tag in ("implAtBlock", "upgradeEpoch", "ownerKeyQuiet", "ownerMatches"):
        score[tag] = {
            "forgedFlagged": sum(r["forged"] and r["tags"][tag] == "FLAG" for r in rows),
            "forgedTotal": sum(r["forged"] for r in rows),
            "honestFlagged": sum((not r["forged"]) and r["tags"][tag] == "FLAG" for r in rows),
            "honestTotal": sum(not r["forged"] for r in rows),
            "rpcCalls": calls[tag],
        }
    return {"forkBlock": PINNED_BLOCK, "ravenport": ravenport, "rows": rows, "score": score}


def probe_public_logs(url):
    """Whether the fork-source RPC serves the registry Upgraded log query the upgradeEpoch tag needs, for a
    1-block, a 100-block and the full-history range. One request each, no retries; eth_blockNumber as control."""

    def once(method, params):
        body = json.dumps({"jsonrpc": "2.0", "id": 1, "method": method, "params": params}).encode()
        req = urllib.request.Request(url, data=body, headers={"content-type": "application/json", "User-Agent": "generic-client"})
        try:
            with urllib.request.urlopen(req, timeout=60) as r:
                reply = json.loads(r.read())
        except urllib.error.HTTPError as e:
            return {"served": False, "http": e.code}
        if "error" in reply:
            return {"served": False, "error": reply["error"]}
        return {"served": True, "results": len(reply["result"]) if isinstance(reply["result"], list) else 1}

    ranges = {"1 block": (41663798, 41663798), "100 blocks": (41663783, 41663882), "full history": (41663783, PINNED_BLOCK)}
    result = {"host": urllib.parse.urlsplit(url).hostname, "control eth_blockNumber": once("eth_blockNumber", [])}
    for name, (lo, hi) in ranges.items():
        time.sleep(2)
        result[name] = once("eth_getLogs", [{"address": REGISTRY, "fromBlock": hex(lo), "toBlock": hex(hi), "topics": [UPGRADED_TOPIC]}])
    result["served"] = result["full history"]["served"]
    return result


def main():
    fork_url = os.environ.get("BASE_RPC_URL")
    if not fork_url:
        print(json.dumps({"skipped": "BASE_RPC_URL unset"}))
        return
    result = run(fork_url)
    result["publicLogsProbe"] = probe_public_logs(fork_url)
    json.dump(result, sys.stdout, indent=2)
    print()


if __name__ == "__main__":
    main()
