"""Runs a scripted Ravenport market on a local anvil and exports the raw logs.

    python indexer/market.py honest        # honest flows only
    python indexer/market.py adversarial   # the same flows, then a malicious implementation

Writes indexer/out/<dataset>/ (git-ignored):
  logs.json      eth_getLogs for the whole chain
  config.json    the reader's SPEC §8 list: chain id; each official proxy with its deployment transaction and
                 the NESP deployments and official timelocks listed for it
  expected.json  what the script meant to produce, recorded as it runs

The contracts are the real NESPCore from .nesp/NESPCore.json (script/build-nesp.sh) and Ravenport from src/.
SPEC §9 makes four NESP entry points public. Every other NESP call (deposit, ready, extend, dispute, settle,
forfeit, cancel) is named here only by the SPEC §7.2 event it must emit; the function is found in the ABI
artifact at run time by trying each candidate on an anvil snapshot.
"""

import json
import secrets
import socket
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

from eth_abi import decode, encode
from eth_keys import keys
from eth_utils import keccak

from schema import LIFECYCLE_EVENTS

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
NESP_ARTIFACT = ROOT / ".nesp" / "NESPCore.json"
ZERO = "0x" + "00" * 20
ETH = ZERO
DAY = 86_400
MIN_DELAY = 7 * DAY
# ERC-1967 implementation slot: bytes32(uint256(keccak256("eip1967.proxy.implementation")) - 1).
IMPL_SLOT = "0x360894a13ba1a3210667c828492db98dca3e2076cc3735a920a3ca505d382bbc"
# An address named only in logs, whose last byte is zero (the 35-byte CallExecuted case).
ANNOUNCED = "0x" + "ab" * 19 + "00"
# An address the proxy announces in one transaction and a timelock call names in another.
ELSEWHERE = "0x" + "cd" * 20
SECP_N = 0xFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFEBAAEDCE6AF48A03BBFD25E8CD0364141
BOTH = ("reject_all", "keep_first")


def topic(signature):
    return "0x" + keccak(text=signature).hex()


T_REGISTERED = topic("OrderRegistered(uint256,address,address,uint8,string,bytes32)")
T_BOUND = topic("AgentBound(uint256,address,uint256,address,uint8,address,address)")
T_UPGRADED = topic("Upgraded(address)")
# OpenZeppelin TimelockController.
T_CALL_EXECUTED = topic("CallExecuted(bytes32,uint256,address,uint256,bytes)")
# NESP's public events (SPEC §9).
T_CREATED = topic("OrderCreated(uint256,address,address,address,uint48,uint48,uint48,address,uint16)")
T_ACCEPTED = topic("Accepted(uint256,uint256)")
T_DEPOSITED = topic("EscrowDeposited(uint256,address,uint256,uint256,address)")


def artifact(name, file=None):
    return json.loads((ROOT / "out" / f"{file or name}.sol" / f"{name}.json").read_text())


def abi_type(p):
    t = p["type"]
    if t.startswith("tuple"):
        return "(" + ",".join(abi_type(c) for c in p["components"]) + ")" + t[len("tuple") :]
    return t


def word(v):
    return v.to_bytes(32, "big") if isinstance(v, int) else bytes(12) + bytes.fromhex(v[2:])


def tb(hex_topic):
    return bytes.fromhex(hex_topic[2:])


class Chain:
    def __init__(self, url):
        self.url, self.n = url, 0
        self.receipts = []

    def rpc(self, method, *params):
        self.n += 1
        body = json.dumps({"jsonrpc": "2.0", "id": self.n, "method": method, "params": list(params)}).encode()
        req = urllib.request.Request(self.url, body, {"Content-Type": "application/json"})
        r = json.load(urllib.request.urlopen(req))
        if "error" in r:
            raise RuntimeError(f"{method}: {r['error']}")
        return r["result"]

    def send(self, sender, to, data, value=0, keep=True):
        tx = {"from": sender, "data": "0x" + data.hex(), "value": hex(value)}
        if to:
            tx["to"] = to
        h = self.rpc("eth_sendTransaction", tx)
        while (rc := self.rpc("eth_getTransactionReceipt", h)) is None:
            time.sleep(0.01)
        assert rc["status"] == "0x1", rc
        if keep:
            self.receipts.append(rc)
        return rc

    def reverts(self, sender, to, data, value=0):
        try:
            self.rpc("eth_estimateGas", {"from": sender, "to": to, "data": "0x" + data.hex(), "value": hex(value)})
        except RuntimeError:
            return True
        return False

    def deploy(self, sender, art, *args):
        ctor = next((x for x in art["abi"] if x["type"] == "constructor"), {"inputs": []})
        code = bytes.fromhex(art["bytecode"]["object"].removeprefix("0x"))
        code += encode([abi_type(i) for i in ctor["inputs"]], list(args))
        rc = self.send(sender, None, code)
        contract = Contract(self, art["abi"], rc["contractAddress"])
        contract.deployment_tx = rc["transactionHash"].lower()
        return contract

    def warp(self, seconds):
        self.rpc("evm_increaseTime", seconds)
        self.rpc("evm_mine")


class Contract:
    def __init__(self, chain, abi, address):
        self.chain, self.abi, self.address = chain, abi, address.lower()
        self.fns = {f["name"]: f for f in abi if f["type"] == "function"}

    def data(self, name, *args):
        types = [abi_type(i) for i in self.fns[name]["inputs"]]
        return keccak(text=f"{name}({','.join(types)})")[:4] + encode(types, list(args))

    def tx(self, sender, name, *args, value=0):
        return self.chain.send(sender, self.address, self.data(name, *args), value)

    def call(self, name, *args):
        raw = self.chain.rpc("eth_call", {"to": self.address, "data": "0x" + self.data(name, *args).hex()}, "latest")
        out = decode([abi_type(o) for o in self.fns[name]["outputs"]], bytes.fromhex(raw[2:]))
        return out[0] if len(out) == 1 else out


class NespOps:
    """Calls a NESP entry point that SPEC §9 does not make public, chosen by the event it must emit."""

    def __init__(self, chain, abi):
        self.chain = chain
        self.topics = {e["name"]: topic(f"{e['name']}({','.join(abi_type(i) for i in e['inputs'])})")
                       for e in abi if e["type"] == "event"}
        self.candidates = [f for f in abi if f["type"] == "function" and f["stateMutability"] in ("nonpayable", "payable")
                           and f["inputs"] and f["inputs"][0]["type"] == "uint256"]
        self.found = {}
        # topic0 -> topic position of `orderId`, for every event that carries one
        self.order_topic = {}
        for e in abi:
            indexed = [i["name"] for i in e.get("inputs", []) if i.get("indexed")]
            if e["type"] == "event" and "orderId" in indexed:
                self.order_topic[self.topics[e["name"]]] = 1 + indexed.index("orderId")

    def __call__(self, nesp, sender, order_id, emits, *extra, value=0):
        want = self.topics[emits]
        tried = [self.found[emits]] if emits in self.found else []
        for f in tried + [f for f in self.candidates if f not in tried]:
            types = [abi_type(i) for i in f["inputs"]]
            if len(types) != 1 + len(extra) or (value and f["stateMutability"] != "payable"):
                continue
            try:
                data = keccak(text=f"{f['name']}({','.join(types)})")[:4] + encode(types, [order_id, *extra])
            except Exception:
                continue
            if self.chain.reverts(sender, nesp.address, data, value):
                continue
            snap = self.chain.rpc("evm_snapshot")
            rc = self.chain.send(sender, nesp.address, data, value, keep=False)
            if any(lg["address"].lower() == nesp.address and lg["topics"][0] == want for lg in rc["logs"]):
                self.found[emits] = f
                self.chain.receipts.append(rc)
                return rc
            self.chain.rpc("evm_revert", snap)
        raise RuntimeError(f"no NESP call by {sender} on order {order_id} emits {emits}")


def sign(key, digest):
    sig = keys.PrivateKey(bytes.fromhex(key[2:])).sign_msg_hash(digest)
    s, v = sig.s, sig.v
    if s > SECP_N // 2:
        s, v = SECP_N - s, v ^ 1
    return sig.r.to_bytes(32, "big") + s.to_bytes(32, "big") + bytes([v + 27])


def registered_log(order_id, nesp, client, kind, uri, h):
    return [tb(T_REGISTERED), word(order_id), word(nesp), word(client)], encode(["uint8", "bytes", "bytes32"], [kind, uri, h])


def bound_log(order_id, registry, agent_id, nesp, role, owner, wallet):
    return ([tb(T_BOUND), word(order_id), word(registry), word(agent_id)],
            encode(["address", "uint8", "address", "address"], [nesp, role, owner, wallet]))


class Market:
    def __init__(self, chain, anvil_cfg):
        self.c = chain
        a = anvil_cfg["available_accounts"]
        self.key = dict(zip((x.lower() for x in a), anvil_cfg["private_keys"]))
        names = ("ms", "gov", "alice", "bob", "carol", "dave", "erin", "oA", "oB", "oC", "wsigner", "third", "rogue")
        for name, addr in zip(names, a):
            setattr(self, name, addr.lower())
        self.chain_id = int(chain.rpc("eth_chainId"), 16)
        self.impl = {}
        self.proxies = {}
        self.edges, self.bindings, self.orders = {}, {}, {}
        self.tags, self.malformed, self.listing_cases, self.lifecycle_cases = [], [], [], []
        self.residuals = []
        self.case = None

    # ------------------------------------------------------------------ setup

    def setup(self):
        c, ms = self.c, self.ms
        nesp_art = json.loads(NESP_ARTIFACT.read_text())
        self.nesp_abi = nesp_art["abi"]
        self.ops = NespOps(c, self.nesp_abi)
        self.nespA = c.deploy(ms, nesp_art, self.gov)
        self.nespB = c.deploy(ms, nesp_art, self.gov)
        self.tl = c.deploy(ms, artifact("TimelockController"), MIN_DELAY, [ms], [ms], ZERO)
        self.implV1 = c.deploy(ms, artifact("Ravenport")).address
        self.implV2 = c.deploy(ms, artifact("RavenportV2")).address
        self.implF = c.deploy(ms, artifact("ForgingRavenport", "MarketHelpers")).address
        rp = artifact("Ravenport")
        self.rp_abi = rp["abi"]
        # SPEC §8 lists the NESP deployments each official proxy supports over time: V2 below moves it to NESP-B.
        self.proxy = self.new_proxy(ms, self.implV1, self.nespA, self.tl.address, listed=[self.nespA, self.nespB],
                                    timelocks=[self.tl])
        self.rogue_proxy = self.new_proxy(self.rogue, self.implV1, self.nespA, self.rogue)
        self.R1 = c.deploy(ms, artifact("MockIdentityRegistry"))
        self.R2 = c.deploy(ms, artifact("MockIdentityRegistry"))
        self.W = c.deploy(ms, artifact("MockERC1271Wallet"), self.wsigner)
        self.token = c.deploy(ms, artifact("MockERC20"))
        self.sw = c.deploy(ms, artifact("CreateAndRegisterWallet", "MarketHelpers"))
        for who in (self.alice, self.carol, self.erin, self.third):
            self.token.tx(ms, "mint", who, 10**24)
        # agent name -> [registry, agentId, current owner]
        self.agents = {
            "A1": [self.R1, 1, self.alice], "A0": [self.R1, 0, self.oA], "B1": [self.R1, 2, self.bob],
            "B2": [self.R1, 3, self.oB], "C1": [self.R1, 4, self.W.address], "T1": [self.R1, 5, self.oA],
            "Big": [self.R1, 2**255 + 7, self.oB], "X1": [self.R2, 1, self.carol],
        }
        for reg, aid, owner in self.agents.values():
            reg.tx(ms, "mint", owner, aid)

    def new_proxy(self, sender, impl, nesp, owner, listed=None, timelocks=()):
        """Deploys an ERC1967Proxy; `listed` makes it official, with the NESP deployments and timelocks SPEC §8
        lists for it."""
        init = Contract(self.c, self.rp_abi, ZERO).data("initialize", nesp.address, owner)
        deployed = self.c.deploy(sender, artifact("ERC1967Proxy"), impl, init)
        proxy = Contract(self.c, self.rp_abi, deployed.address)
        if listed is not None:
            self.proxies[proxy.address] = {"deployment_tx": deployed.deployment_tx, "nesps": [n.address for n in listed],
                                           "timelocks": [t.address for t in timelocks]}
            self.impl[proxy.address] = impl
        return proxy

    def execute(self, calls, timelock=None):
        """Schedules and runs (target, calldata) calls through a timelock: `execute` for one, `executeBatch` for more."""
        tl = timelock or self.tl
        salt, zero = secrets.token_bytes(32), b"\0" * 32
        if len(calls) == 1:
            ((target, data),) = calls
            tl.tx(self.ms, "schedule", target, 0, data, zero, salt, MIN_DELAY)
            self.c.warp(MIN_DELAY)
            rc = tl.tx(self.ms, "execute", target, 0, data, zero, salt)
        else:
            targets, payloads, values = [t for t, _ in calls], [d for _, d in calls], [0] * len(calls)
            tl.tx(self.ms, "scheduleBatch", targets, values, payloads, zero, salt, MIN_DELAY)
            self.c.warp(MIN_DELAY)
            rc = tl.tx(self.ms, "executeBatch", targets, values, payloads, zero, salt)
        executed = [lg for lg in rc["logs"] if lg["address"].lower() == tl.address and lg["topics"][0] == T_CALL_EXECUTED]
        assert [int(lg["topics"][2], 16) for lg in executed] == list(range(len(calls)))
        return rc

    def upgrade(self, impl, init=b"", before=(), after=()):
        """A real upgrade of the official proxy through its timelock (SPEC §8), at index len(before) of the batch."""
        rc = self.execute([*before, (self.proxy.address, self.proxy.data("upgradeToAndCall", impl, init)), *after])
        self.impl[self.proxy.address] = impl
        return rc

    def slot_implementation(self, proxy, block):
        """The implementation in the proxy's ERC-1967 slot at a block: what log readers cannot see (SPEC §7.4)."""
        return "0x" + self.c.rpc("eth_getStorageAt", proxy, IMPL_SLOT, block)[-40:]

    # ------------------------------------------------------------------ NESP

    def create(self, nesp, client, contractor, token=ETH, amount=0, windows=(3 * DAY, 2 * DAY, DAY), policy=0):
        args = [token, contractor, *windows, ZERO, 0, policy]
        if amount and token != ETH:
            self.token.tx(client, "approve", nesp.address, amount)
        if amount:
            rc = nesp.tx(client, "createAndDeposit", *args, amount, value=amount if token == ETH else 0)
        else:
            rc = nesp.tx(client, "createOrder", *args)
        oid = next(int(lg["topics"][1], 16) for lg in rc["logs"] if lg["topics"][0] == T_CREATED)
        self.orders[(nesp.address, oid)] = {"client": client, "contractor": contractor}
        return oid

    def deposit(self, nesp, oid, sender, amount, token=ETH):
        if token != ETH:
            self.token.tx(sender, "approve", nesp.address, amount)
        return self.ops(nesp, sender, oid, "EscrowDeposited", amount, value=amount if token == ETH else 0)

    def accept(self, nesp, oid):
        return nesp.tx(self.orders[(nesp.address, oid)]["contractor"], "acceptOrder", oid)

    # ------------------------------------------------------------------ Ravenport

    def listing(self, tag, kind):
        return (kind, f"https://listings.example/{tag}.json", keccak(text=f"doc:{tag}"))

    def slot(self, agent, role, wallet, nesp, oid, listing, proxy=None):
        if agent is None:
            return (ZERO, 0, b"\0" * 32, b"")
        reg, aid, owner = self.agents[agent]
        nonce = secrets.token_bytes(32)
        if owner == wallet:
            return (reg.address, aid, nonce, b"")
        binding = (role, reg.address, aid, nesp.address, oid, wallet, *listing, nonce)
        signer = self.wsigner if owner == self.W.address else owner
        return (reg.address, aid, nonce, sign(self.key[signer], (proxy or self.proxy).call("bindingDigest", binding)))

    def proxy_logs(self, rc, proxy):
        return [lg for lg in rc["logs"] if lg["address"].lower() == proxy]

    def expect_tag(self, lg, event, expect=None, implementation=None):
        expect = expect or {r: "accepted" for r in BOTH}
        self.tags.append({"case": self.case, "tx_hash": lg["transactionHash"], "log_index": str(int(lg["logIndex"], 16)),
                          "event": event,
                          "implementation": implementation or self.impl[lg["address"].lower()], "expect": expect})

    def pos(self, lg):
        return {"tx_hash": lg["transactionHash"], "block_number": str(int(lg["blockNumber"], 16)),
                "log_index": str(int(lg["logIndex"], 16)), "proxy": lg["address"].lower(),
                "implementation": self.impl[lg["address"].lower()]}

    def expect_binding(self, lg, nesp, oid, role, agent, wallet):
        reg, aid, owner = self.agents[agent]
        self.bindings[(nesp.address, oid, role)] = {
            "chain_id": str(self.chain_id), "nesp": nesp.address, "order_id": str(oid), "role": str(role),
            "agent_registry": f"eip155:{self.chain_id}:{reg.address}", "agent_id": str(aid), "agent_owner": owner,
            "wallet": wallet, **self.pos(lg)}
        self.expect_tag(lg, "AgentBound")

    def register(self, tag, nesp, oid, kind, agent=None, proxy=None, expect=True):
        proxy = proxy or self.proxy
        self.case = tag
        o = self.orders[(nesp.address, oid)]
        listing = self.listing(tag, kind)
        o["listing"], o["tag"] = listing, tag
        slot = self.slot(agent, 0, o["client"], nesp, oid, listing, proxy)
        rc = proxy.tx(o["client"], "registerOrder", nesp.address, oid, slot, listing)
        logs = self.proxy_logs(rc, proxy.address)
        assert [lg["topics"][0] for lg in logs] == [T_REGISTERED] + [T_BOUND] * (agent is not None)
        if expect:
            self.edges[(nesp.address, oid)] = {
                "chain_id": str(self.chain_id), "nesp": nesp.address, "order_id": str(oid), "client": o["client"],
                "contractor": o["contractor"], "listing_kind": str(kind), "listing_uri_hex": "0x" + listing[1].encode().hex(),
                "listing_hash": "0x" + listing[2].hex(), **self.pos(logs[0])}
            self.expect_tag(logs[0], "OrderRegistered")
            if agent:
                self.expect_binding(logs[1], nesp, oid, 0, agent, o["client"])
        return logs

    def bind(self, nesp, oid, agent, proxy=None, expect=True):
        proxy = proxy or self.proxy
        o = self.orders[(nesp.address, oid)]
        self.case = o["tag"]
        slot = self.slot(agent, 1, o["contractor"], nesp, oid, o["listing"], proxy)
        rc = proxy.tx(o["contractor"], "bindContractor", nesp.address, oid, slot, o["listing"])
        (lg,) = self.proxy_logs(rc, proxy.address)
        if expect:
            self.expect_binding(lg, nesp, oid, 1, agent, o["contractor"])
        return lg

    def transfer_agent(self, agent, to):
        reg, aid, owner = self.agents[agent]
        reg.tx(owner, "transferFrom", owner, to, aid)
        self.agents[agent][2] = to

    # ------------------------------------------------------------------ honest flows

    def honest(self):
        A, B, ops, tok, eth = self.nespA, self.nespB, self.ops, self.token.address, 10**18

        # H1 service; client agent by self-call, contractor agent by signature; ETH; full settle.
        h1 = self.create(A, self.alice, self.bob, amount=eth)
        self.register("H1-service", A, h1, 0, "A1")
        self.bind(A, h1, "B2")
        self.accept(A, h1)
        ops(A, self.bob, h1, "ReadyMarked")
        ops(A, self.alice, h1, "Settled")

        # H2 demand; client agent agentId 0 by signature, no contractor agent; ERC-20 funded after creation,
        # topped up by a third party; settled by timeout.
        h2 = self.create(A, self.carol, self.dave, token=tok)
        self.register("H2-demand", A, h2, 1, "A0")
        self.deposit(A, h2, self.carol, 100, tok)
        self.deposit(A, h2, self.third, 50, tok)
        self.accept(A, h2)
        ops(A, self.dave, h2, "ReadyMarked")
        self.c.warp(3 * DAY)
        ops(A, self.third, h2, "Settled")

        # H3 service, no client agent; a non-default forfeit policy, extensions, a dispute by the contractor,
        # forfeit by timeout.
        h3 = self.create(A, self.erin, self.bob, amount=eth, policy=1)
        self.register("H3-service-forfeit", A, h3, 0)
        self.bind(A, h3, "B1")
        self.accept(A, h3)
        ops(A, self.erin, h3, "DueExtended", 4 * DAY)
        ops(A, self.bob, h3, "ReviewExtended", 3 * DAY)
        ops(A, self.bob, h3, "DisputeRaised")
        self.c.warp(2 * DAY)
        ops(A, self.third, h3, "Forfeited")

        # H4 demand on a second registry; ERC-1271 contractor agent; ERC-20; the client's dispute stays open.
        h4 = self.create(A, self.carol, self.dave, token=tok, amount=300)
        self.register("H4-demand-dispute", A, h4, 1, "X1")
        self.bind(A, h4, "C1")
        self.accept(A, h4)
        ops(A, self.carol, h4, "DisputeRaised")

        # H5 registered with a 2^255+7 client agent, cancelled by the client before any binding.
        h5 = self.create(A, self.alice, self.bob, amount=eth // 10)
        self.register("H5-cancel-after-registration", A, h5, 0, "Big")
        ops(A, self.alice, h5, "Cancelled")

        # H6 bound but never accepted.
        h6 = self.create(A, self.erin, self.bob)
        self.register("H6-bound-not-accepted", A, h6, 0)
        self.bind(A, h6, "B1")

        # H7 accepted, then cancelled by the contractor.
        h7 = self.create(A, self.alice, self.dave, amount=eth // 5)
        self.register("H7-accept-then-cancel", A, h7, 1, "A1")
        self.accept(A, h7)
        ops(A, self.dave, h7, "Cancelled")

        # H8, H9: agent T1 changes owner between two orders.
        h8 = self.create(A, self.erin, self.bob)
        self.register("H8-T1-first-owner", A, h8, 0, "T1")
        self.bind(A, h8, "B2")
        self.transfer_agent("T1", self.oC)
        h9 = self.create(A, self.carol, self.bob)
        self.register("H9-T1-second-owner", A, h9, 1, "T1")
        self.bind(A, h9, "B1")
        self.accept(A, h9)

        # S1 a smart wallet creates and registers in one transaction; it is the client.
        self.case = "S1-smart-wallet"
        listing = self.listing("S1-smart-wallet", 0)
        create = A.data("createOrder", ETH, self.dave, DAY, DAY, DAY, ZERO, 0, 0)
        rc = self.sw.tx(self.ms, "createAndRegister", A.address, create, self.proxy.address,
                        (ZERO, 0, b"\0" * 32, b""), listing)
        s1 = next(int(lg["topics"][1], 16) for lg in rc["logs"] if lg["topics"][0] == T_CREATED)
        (lg,) = self.proxy_logs(rc, self.proxy.address)
        self.orders[(A.address, s1)] = {"client": self.sw.address, "contractor": self.dave, "listing": listing}
        self.edges[(A.address, s1)] = {
            "chain_id": str(self.chain_id), "nesp": A.address, "order_id": str(s1), "client": self.sw.address,
            "contractor": self.dave, "listing_kind": "0", "listing_uri_hex": "0x" + listing[1].encode().hex(),
            "listing_hash": "0x" + listing[2].hex(), **self.pos(lg)}
        self.expect_tag(lg, "OrderRegistered")
        self.accept(A, s1)

        # D1 accepted before registration: registerOrder reverts, so the order never enters the graph.
        d1 = self.create(A, self.alice, self.bob)
        self.accept(A, d1)
        slot = (ZERO, 0, b"\0" * 32, b"")
        assert self.c.reverts(self.alice, self.proxy.address,
                              self.proxy.data("registerOrder", A.address, d1, slot, self.listing("D1", 0)))
        # D2 a direct NESP order that nobody registers.
        d2 = self.create(A, self.carol, self.dave)
        ops(A, self.carol, d2, "Cancelled")
        # U1 registered and bound through a proxy the reader does not list as official.
        u1 = self.create(A, self.alice, self.bob, amount=eth // 100)
        self.register("U1-unofficial", A, u1, 0, "A1", proxy=self.rogue_proxy, expect=False)
        self.bind(A, u1, "B1", proxy=self.rogue_proxy, expect=False)
        self.accept(A, u1)

        # H10 registered on NESP-A; after the upgrade below the contractor can no longer bind, and accepts.
        h10 = self.create(A, self.carol, self.bob)
        self.register("H10-unbound-after-upgrade", A, h10, 0, "X1")

        # Upgrade to V2, which moves the proxy to NESP-B; orderIds restart at 1 there. One executeBatch puts the
        # upgrade at index 1 between two read-only calls to the proxy, whose CallExecuted change nothing.
        self.upgrade(self.implV2, Contract(self.c, artifact("RavenportV2")["abi"], ZERO).data("rebindNesp", B.address),
                     before=[(self.proxy.address, self.proxy.data("nesp"))],
                     after=[(self.proxy.address, self.proxy.data("registration", B.address, 1))])
        o = self.orders[(A.address, h10)]
        slot = self.slot("B1", 1, self.bob, A, h10, o["listing"])
        assert self.c.reverts(self.bob, self.proxy.address,
                              self.proxy.data("bindContractor", A.address, h10, slot, o["listing"]))
        self.accept(A, h10)

        b1 = self.create(B, self.alice, self.bob, amount=eth)
        assert b1 == h1 == 1
        self.register("B1-nespB-service", B, b1, 0, "A1")
        self.bind(B, b1, "B2")
        self.accept(B, b1)
        ops(B, self.bob, b1, "ReadyMarked")
        ops(B, self.alice, b1, "Settled")

        b2 = self.create(B, self.carol, self.bob, token=tok, amount=70)
        self.register("B2-nespB-demand", B, b2, 1, "A0")
        self.bind(B, b2, "B1")
        self.accept(B, b2)

        # B3 registered and bound on NESP-B, still open.
        b3 = self.create(B, self.erin, self.bob)
        self.register("B3-nespB-open", B, b3, 0)
        self.bind(B, b3, "B1")
        self.honest_keys = {"b1": b1, "b2": b2, "b3": b3}

    # ------------------------------------------------------------------ malicious implementation

    def forge(self, proxy, logs):
        """Emits raw logs from `proxy` in one transaction; returns them as the chain recorded them."""
        rc = proxy.tx(self.rogue, "forge", [(t, d) for t, d in logs])
        out = self.proxy_logs(rc, proxy.address)
        assert len(out) == len(logs)
        return out

    def expect(self, lg, event, keep_first, reject_all=None, implementation=None):
        self.expect_tag(lg, event, {"keep_first": keep_first, "reject_all": reject_all or keep_first}, implementation)

    def fresh(self, client=None, contractor=None):
        return self.create(self.nespB, client or self.alice, contractor or self.bob)

    def adversarial(self):
        B, ok = self.nespB, "accepted"
        A1, B1, B2, A0, X1 = (self.agents[n] for n in ("A1", "B1", "B2", "A0", "X1"))
        b, alice, bob, carol, dave = B.address, self.alice, self.bob, self.carol, self.dave
        h = keccak(text="forged")

        def reg(oid, client=alice, kind=0, uri=b"https://forged.example/x", nesp=b):
            return registered_log(oid, nesp, client, kind, uri, h)

        def bound(oid, agent, role, wallet, nesp=b, owner=None):
            reg_, aid, own = agent
            return bound_log(oid, reg_.address, aid, nesp, role, owner or own, wallet)

        forging = Contract(self.c, artifact("ForgingRavenport", "MarketHelpers")["abi"], ZERO)

        # The timelock installs the malicious implementation. Its initializer call emits facts after the proxy's
        # Upgraded, where SPEC §7.3 places the change, so they carry the new implementation's tag.
        self.case = "registration emitted inside the timelock's upgrade call"
        oid = self.fresh()
        rc = self.upgrade(self.implF, forging.data("forge", [reg(oid), bound(oid, A1, 0, alice)]))
        r, ab = [lg for lg in self.proxy_logs(rc, self.proxy.address) if lg["topics"][0] != T_UPGRADED]
        self.expect(r, "OrderRegistered", ok)
        self.expect(ab, "AgentBound", ok)
        F = Contract(self.c, forging.abi, self.proxy.address)
        # A second official proxy behind the malicious implementation from its deployment, owned by a timelock of its
        # own; SPEC §8 lists NESP-B and that timelock for it.
        self.tl2 = self.c.deploy(self.ms, artifact("TimelockController"), MIN_DELAY, [self.ms], [self.ms], ZERO)
        P = Contract(self.c, F.abi, self.new_proxy(self.ms, self.implF, B, self.tl2.address, listed=[B],
                                                   timelocks=[self.tl2]).address)
        self.proxy2 = P.address

        self.case = "registration without a NESP order"
        r, ab = self.forge(F, [reg(999), bound(999, A1, 0, alice)])
        self.expect(r, "OrderRegistered", "rejected:no_order_created")
        self.expect(ab, "AgentBound", "rejected:no_edge")

        self.case = "registration whose client differs from OrderCreated"
        oid = self.fresh()
        (r,) = self.forge(F, [reg(oid, client=carol)])
        self.expect(r, "OrderRegistered", "rejected:client_mismatch")

        self.case = "contractor binding after Accepted"
        oid = self.fresh()
        r, ab = self.forge(F, [reg(oid), bound(oid, A1, 0, alice)])
        self.expect(r, "OrderRegistered", ok)
        self.expect(ab, "AgentBound", ok)
        self.accept(B, oid)
        (ab,) = self.forge(F, [bound(oid, B1, 1, bob)])
        self.expect(ab, "AgentBound", "rejected:after_accepted")

        self.case = "bindings with the wrong wallet"
        oid = self.fresh()
        r, ab = self.forge(F, [reg(oid), bound(oid, A1, 0, carol)])
        self.expect(r, "OrderRegistered", ok)
        self.expect(ab, "AgentBound", "rejected:wallet_mismatch")
        (ab,) = self.forge(F, [bound(oid, B1, 1, dave)])
        self.expect(ab, "AgentBound", "rejected:wallet_mismatch")

        self.case = "bindings before the registration; role 0 in another transaction"
        oid = self.fresh()
        (ab1,) = self.forge(F, [bound(oid, B1, 1, bob)])
        ab0, r = self.forge(F, [bound(oid, A1, 0, alice), reg(oid)])
        (ab0b,) = self.forge(F, [bound(oid, A1, 0, alice)])
        self.expect(ab1, "AgentBound", "rejected:before_registration")
        self.expect(ab0, "AgentBound", "rejected:before_registration")
        self.expect(r, "OrderRegistered", ok)
        self.expect(ab0b, "AgentBound", "rejected:not_in_registration_tx")

        self.case = "listing kind 7 makes the registration absent"
        oid = self.fresh()
        r, ab = self.forge(F, [reg(oid, kind=7), bound(oid, A1, 0, alice)])
        self.absent(r, "OrderRegistered")
        self.expect(ab, "AgentBound", "rejected:no_edge")
        self.listing_cases.append({"case": "unknown-kind", "nesp": b, "order_id": str(oid),
                                   "expect": {"keep_first": [], "reject_all": []}})

        self.case = "role 2 and a zero identityRegistry are absent; a binding from the other official proxy"
        oid = self.fresh()
        uri = b"https://forged.example/role-checks"
        r, ab = self.forge(F, [reg(oid, uri=uri), bound(oid, A1, 0, alice)])
        self.expect(r, "OrderRegistered", ok)
        self.expect(ab, "AgentBound", ok)
        (ab,) = self.forge(F, [bound(oid, B1, 2, bob)])
        self.absent(ab, "AgentBound")
        (ab,) = self.forge(F, [bound_log(oid, ZERO, 9, b, 1, bob, bob)])
        self.absent(ab, "AgentBound")
        (ab,) = self.forge(P, [bound(oid, B1, 1, bob)])
        self.expect(ab, "AgentBound", "rejected:other_proxy")
        (ab,) = self.forge(F, [bound(oid, B2, 1, bob)])
        self.expect(ab, "AgentBound", ok)
        row = [f"eip155:{self.chain_id}:{B2[0].address}", str(B2[1]), "0x" + uri.hex(), "0x" + h.hex()]
        self.listing_cases.append({"case": "absent bindings leave the contractor slot open", "nesp": b,
                                   "order_id": str(oid), "expect": {"keep_first": [row], "reject_all": [row]}})

        self.case = "duplicate registrations, each with a client binding (SPEC §10 item 15)"
        oid = self.fresh()
        r1, ab1 = self.forge(F, [reg(oid, kind=1, uri=b"https://forged.example/first"), bound(oid, A0, 0, alice)])
        r2, ab2 = self.forge(F, [reg(oid, kind=1, uri=b"https://forged.example/second"), bound(oid, X1, 0, alice)])
        self.expect(r1, "OrderRegistered", ok, "rejected:duplicate")
        self.expect(ab1, "AgentBound", ok, "rejected:no_edge")
        self.expect(r2, "OrderRegistered", "rejected:duplicate")
        self.expect(ab2, "AgentBound", "rejected:not_in_registration_tx", "rejected:no_edge")
        self.listing_cases.append({"case": "duplicate-registration", "nesp": b, "order_id": str(oid), "expect": {
            "keep_first": [[f"eip155:{self.chain_id}:{A0[0].address}", str(A0[1]),
                            "0x" + b"https://forged.example/first".hex(), "0x" + h.hex()]],
            "reject_all": []}})

        self.case = "duplicate contractor bindings (SPEC §10 item 15)"
        oid = self.fresh()
        (r,) = self.forge(F, [reg(oid, uri=b"https://forged.example/two-sellers")])
        (ab1,) = self.forge(F, [bound(oid, B1, 1, bob)])
        (ab2,) = self.forge(F, [bound(oid, B2, 1, bob)])
        self.expect(r, "OrderRegistered", ok)
        self.expect(ab1, "AgentBound", ok, "rejected:duplicate")
        self.expect(ab2, "AgentBound", "rejected:duplicate")
        self.listing_cases.append({"case": "duplicate-contractor-binding", "nesp": b, "order_id": str(oid), "expect": {
            "keep_first": [[f"eip155:{self.chain_id}:{B1[0].address}", str(B1[1]),
                            "0x" + b"https://forged.example/two-sellers".hex(), "0x" + h.hex()]],
            "reject_all": []}})

        # Forged duplicates of honest edges, from the same proxy and from the second official proxy. b1 and b2
        # are accepted, so the forgery comes after Accepted; b3 is open, so it is a duplicate (SPEC §10 item 15).
        for proxy, key in ((F, "b1"), (P, "b2"), (F, "b3"), (P, "b3")):
            which = "the same" if proxy is F else "the other official"
            self.case = f"forged duplicate of honest edge {key} from {which} proxy"
            hk = self.honest_keys[key]
            (r,) = self.forge(proxy, [reg(hk, client=self.orders[(b, hk)]["client"])])
            if key == "b3":
                self.expect(r, "OrderRegistered", "rejected:duplicate")
                self.retag_honest(b, hk, "rejected:duplicate", "rejected:no_edge")
            else:
                self.expect(r, "OrderRegistered", "rejected:after_accepted")

        self.case = "registration before NESP's OrderCreated"
        pre = max(oid for (n, oid) in self.orders if n == b) + 1
        (r,) = self.forge(F, [reg(pre, uri=b"https://forged.example/early")])
        self.expect(r, "OrderRegistered", "rejected:before_order_created")
        assert self.fresh(contractor=dave) == pre

        self.case = "registration after Accepted"
        oid = self.fresh()
        self.accept(B, oid)
        r, ab = self.forge(F, [reg(oid), bound(oid, A1, 0, alice)])
        self.expect(r, "OrderRegistered", "rejected:after_accepted")
        self.expect(ab, "AgentBound", "rejected:no_edge")

        self.case = "registration from the second proxy naming NESP-A, which SPEC §8 lists only for the first"
        a = self.nespA.address
        oid = self.create(self.nespA, alice, bob)
        r, ab = self.forge(P, [reg(oid, nesp=a), bound(oid, A1, 0, alice, nesp=a)])
        self.expect(r, "OrderRegistered", "rejected:unlisted_nesp")
        self.expect(ab, "AgentBound", "rejected:no_edge")

        E = self.c.deploy(self.ms, artifact("LogEmitter", "MarketHelpers"))
        e = self.fake_nesp = E.address

        def created(oid, client, contractor):
            return ([tb(T_CREATED), word(oid), word(client), word(contractor)],
                    encode(["address", "uint48", "uint48", "uint48", "address", "uint16"], [ETH, DAY, DAY, DAY, ZERO, 0]))

        def deposited(oid, payer, amount, total, via):
            return ([tb(T_DEPOSITED), word(oid), word(payer)], encode(["uint256", "uint256"], [amount, total]) + word(via))

        self.case = "a contract that is not NESP, named as nesp, emitting NESP's events"
        E.tx(self.rogue, "forge", [created(4, alice, bob)])
        r, ab = self.forge(F, [reg(4, nesp=e), bound(4, A1, 0, alice, nesp=e)])
        E.tx(self.rogue, "forge", [([tb(T_ACCEPTED), word(4)], encode(["uint256"], [5]))])
        self.expect(r, "OrderRegistered", "rejected:unlisted_nesp")
        self.expect(ab, "AgentBound", "rejected:no_edge")
        self.lifecycle_cases.append({"case": "fake-nesp", "nesp": e, "order_id": "4", "events": []})

        # The reader's list is the trust root: a reader that lists this contract for the second proxy gets edges
        # from it. That keeps NESP-side strict decoding observable.
        self.proxies[P.address]["nesps"].append(e)
        self.case = "a contract that is not NESP, listed for the second proxy: NESP-side strict decoding"
        E.tx(self.rogue, "forge", [created(1, alice, bob)])
        r, ab = self.forge(P, [reg(1, nesp=e), bound(1, A1, 0, alice, nesp=e)])
        E.tx(self.rogue, "forge", [([tb(T_ACCEPTED), word(1)], encode(["uint256"], [5]))])
        self.expect(r, "OrderRegistered", ok)
        self.expect(ab, "AgentBound", ok)
        # A deposit with a dirty `via` word is absent, the clean one is a fact.
        dirty_via = "0x" + "01" + "00" * 11 + "22" * 20
        E.tx(self.rogue, "forge", [([tb(T_DEPOSITED), word(1), word(alice)],
                                    encode(["uint256", "uint256"], [5, 5]) + bytes.fromhex(dirty_via[2:])),
                                   deposited(1, alice, 5, 10, ZERO)])
        self.lifecycle_cases.append({"case": "listed-non-nesp", "nesp": e, "order_id": "1",
                                     "events": ["OrderCreated", "Accepted", "EscrowDeposited"]})
        self.case = "listed non-NESP contract: OrderCreated with a dirty uint48 word"
        bad = created(2, alice, bob)
        E.tx(self.rogue, "forge", [(bad[0], bad[1][:32 + 25] + b"\x01" + bad[1][32 + 26:])])
        (r,) = self.forge(P, [reg(2, nesp=e)])
        self.expect(r, "OrderRegistered", "rejected:no_order_created")
        self.case = "listed non-NESP contract: two OrderCreated for one orderId"
        E.tx(self.rogue, "forge", [created(3, carol, bob), created(3, alice, dave)])
        (r,) = self.forge(P, [reg(3, nesp=e, uri=b"https://forged.example/second-created")])
        (ab,) = self.forge(P, [bound(3, B1, 1, dave, nesp=e)])
        self.expect(r, "OrderRegistered", ok)
        self.expect(ab, "AgentBound", ok)
        row = [f"eip155:{self.chain_id}:{B1[0].address}", str(B1[1]),
               "0x" + b"https://forged.example/second-created".hex(), "0x" + h.hex()]
        self.listing_cases.append({"case": "second-order-created", "nesp": e, "order_id": "3",
                                   "expect": {"keep_first": [row], "reject_all": [row]}})

        self.dirty_abi(F, reg, bound)
        self.decoding_edges(F, reg, bound)

        self.tag_sources(F, P, reg, bound)

        # Recovery in one executeBatch. Call 0 makes the proxy emit an Upgraded naming V2, then two facts; call 1
        # sends upgradeToAndCall calldata to an account that is not a proxy; call 2 is the real upgrade. The change
        # sits among call 2's own logs, so call 0's facts keep the tag in force before the batch.
        self.case = "facts in an earlier call of the recovery batch, after an Upgraded naming V2"
        oid = self.fresh()
        kept = self.impl[self.proxy.address]
        early = F.data("forge", [([tb(T_UPGRADED), word(self.implV2)], b""), reg(oid), bound(oid, A1, 0, alice)])
        rc = self.upgrade(self.implV2, before=[(self.proxy.address, early),
                                               (self.third, self.proxy.data("upgradeToAndCall", self.implV1, b""))])
        r, ab = [lg for lg in self.proxy_logs(rc, self.proxy.address) if lg["topics"][0] != T_UPGRADED]
        self.expect(r, "OrderRegistered", ok, implementation=kept)
        self.expect(ab, "AgentBound", ok, implementation=kept)
        self.case = "honest registration after recovery, of the order the forged early registration named"
        listing = self.listing("R1-after-forged-early", 0)
        self.orders[(b, pre)]["listing"] = listing
        rc = self.proxy.tx(alice, "registerOrder", b, pre, self.slot("A1", 0, alice, B, pre, listing), listing)
        r, ab = self.proxy_logs(rc, self.proxy.address)
        self.expect(r, "OrderRegistered", ok)
        self.expect(ab, "AgentBound", ok)
        oid = self.fresh(contractor=dave)
        self.register("R2-after-recovery", B, oid, 0, "A1")
        self.bind(B, oid, "C1")
        self.accept(B, oid)

        # The new implementation's initializer ends with an Upgraded naming itself. SPEC §7.3 places the change at
        # the first such Upgraded of the call, the one the upgrade emits before the initializer runs.
        self.case = "initializer facts followed by an Upgraded naming the new implementation"
        oid = self.fresh()
        init = forging.data("forge", [reg(oid), bound(oid, A1, 0, alice), ([tb(T_UPGRADED), word(self.implF)], b"")])
        rc = self.upgrade(self.implF, init)
        r, ab = [lg for lg in self.proxy_logs(rc, self.proxy.address) if lg["topics"][0] != T_UPGRADED]
        self.expect(r, "OrderRegistered", ok)
        self.expect(ab, "AgentBound", ok)

    def tag_sources(self, F, P, reg, bound):
        """SPEC §7.3 implementation changes and the §7.4 decoding of the logs they rest on. The first proxy runs the
        malicious implementation throughout; a registration after each attempt shows the tag in force."""
        ok, proxy, alice = "accepted", self.proxy, self.alice
        a1 = self.agents["A1"]

        def up(impl, data=b""):
            return (proxy.address, proxy.data("upgradeToAndCall", impl, data))

        def upgraded(impl):
            return ([tb(T_UPGRADED), word(impl)], b"")

        def show(on=F):
            (r,) = self.forge(on, [reg(self.fresh())])
            self.expect(r, "OrderRegistered", ok)

        self.case = "forged Upgraded naming V2"
        self.forge(F, [upgraded(self.implV2)])
        show()

        self.case = "CallExecuted naming V2 from a contract that is not a timelock, after the proxy's Upgraded(V2)"
        self.relay = self.c.deploy(self.ms, artifact("Relay", "MarketHelpers"))
        call = proxy.data("upgradeToAndCall", self.implV2, b"")
        self.relay.tx(self.rogue, "relay", proxy.address, F.data("forge", [upgraded(self.implV2)]),
                      [([tb(T_CALL_EXECUTED), b"\x11" * 32, word(0)],
                        encode(["address", "uint256", "bytes"], [proxy.address, 0, call]))])
        show()

        self.case = "timelock upgradeToAndCall that emits no Upgraded, naming what the proxy announced in another tx"
        self.forge(F, [upgraded(ELSEWHERE)])
        show()
        self.execute([up(ELSEWHERE, b"skip")])
        show()

        self.case = "timelock upgradeToAndCall whose matching Upgraded comes after its CallExecuted"
        self.execute([up(self.implV2, b"skip"), (proxy.address, F.data("forge", [upgraded(self.implV2)]))])
        show()

        self.case = "timelock upgradeToAndCall naming V2 whose own call emits Upgraded naming V1"
        self.execute([up(self.implV2, encode(["address"], [self.implV1]))])
        show()

        self.case = "the second proxy's timelock upgrades the first proxy"
        self.execute([up(self.implV1, b"pretend")], timelock=self.tl2)
        show()

        self.case = "timelock calls upgradeTo(address), which announces V1 without installing it"
        self.execute([(proxy.address, F.data("upgradeTo", self.implV1))])
        show()

        # A relay the reader lists as a timelock of the second proxy pairs that proxy's Upgraded with any
        # CallExecuted encoding, in one transaction.
        self.relayP = self.c.deploy(self.ms, artifact("Relay", "MarketHelpers"))
        self.proxies[P.address]["timelocks"].append(self.relayP.address)

        def relayed(upgraded_log, call_log):
            rc = self.relayP.tx(self.rogue, "relay", P.address, P.data("forge", [upgraded_log]), [call_log])
            by = {lg["address"].lower(): lg for lg in rc["logs"]}
            return by[P.address], by[self.relayP.address]

        def executed(calldata, topics=None):
            return (topics or [tb(T_CALL_EXECUTED), b"\x22" * 32, word(0)],
                    encode(["address", "uint256", "bytes"], [P.address, 0, calldata]))

        def patch(data, offset, value):
            return data[:offset] + value + data[offset + len(value):]

        to_v1 = P.data("upgradeToAndCall", self.implV1, b"")
        self.case = "CallExecuted with an extra topic"
        t, d = executed(to_v1)
        _, ce = relayed(upgraded(self.implV1), ([*t, word(0)], d))
        self.absent(ce, "CallExecuted")
        show(P)
        self.case = "CallExecuted whose target word has a high bit set"
        _, ce = relayed(upgraded(self.implV1), (t, patch(d, 0, b"\x01")))
        self.absent(ce, "CallExecuted")
        show(P)
        self.case = "CallExecuted whose bytes padding is not zero"
        _, ce = relayed(upgraded(self.implV1), (t, d[:-1] + b"\x01"))
        self.absent(ce, "CallExecuted")
        show(P)
        self.case = "CallExecuted whose data is 35 bytes, the missing byte zero"
        relayed(upgraded(ANNOUNCED), executed(to_v1[:4] + word(ANNOUNCED)[:31]))
        show(P)
        self.case = "CallExecuted whose first argument word has a high bit set"
        relayed(upgraded(self.implV1), executed(patch(to_v1, 4, b"\x01")))
        show(P)
        self.case = "the matching Upgraded has an extra topic"
        upg, _ = relayed(([tb(T_UPGRADED), word(self.implV1), word(0)], b""), executed(to_v1))
        self.absent(upg, "Upgraded")
        show(P)
        self.case = "the matching Upgraded has a dirty topic"
        upg, _ = relayed(([tb(T_UPGRADED), b"\x01" + word(self.implV1)[1:]], b""), executed(to_v1))
        self.absent(upg, "Upgraded")
        show(P)
        self.case = "CallExecuted upgrading the second proxy, whose call made the first proxy emit the matching Upgraded"
        self.relayP.tx(self.rogue, "relay", proxy.address, F.data("forge", [upgraded(self.implV1)]), [executed(to_v1)])
        show(P)
        self.case = "valid, not canonical: CallExecuted with its bytes offset skipping a word and junk after"
        t, d = executed(P.data("upgradeToAndCall", self.implV2, b""))
        relayed(upgraded(self.implV2), (t, d[:64] + word(128) + b"\0" * 32 + d[96:] + b"\xff" * 5))
        self.impl[P.address] = self.implV2
        show(P)

        # SPEC §7.4 residual, disclosed: the timelock upgrades the proxy away from the malicious implementation,
        # which emits Upgraded without writing the slot. Log readers take the change; the slot says otherwise.
        self.case = "disclosed residual: an Upgraded without the slot write"
        self.execute([up(self.implV1, b"pretend")])
        self.impl[proxy.address] = self.implV1
        oid = self.fresh()
        r, ab = self.forge(F, [reg(oid), bound(oid, a1, 0, alice)])
        slot = self.slot_implementation(proxy.address, r["blockNumber"])
        assert slot == self.implF
        for lg, event in ((r, "OrderRegistered"), (ab, "AgentBound")):
            self.residuals.append({"case": self.case, "tx_hash": lg["transactionHash"],
                                   "log_index": str(int(lg["logIndex"], 16)), "event": event,
                                   "expect": {rule: ok for rule in BOTH}, "spec_implementation": self.implV1,
                                   "slot_implementation": slot})

    def absent(self, lg, event):
        """A log SPEC §7.4 makes absent: neither implementation may tag it."""
        self.malformed.append({"case": self.case, "tx_hash": lg["transactionHash"],
                               "log_index": str(int(lg["logIndex"], 16)), "event": event})

    def retag_honest(self, nesp, oid, registration, bindings):
        """The honest logs of (nesp, oid) under reject_all once a forged duplicate exists."""
        regs = {self.edges[(nesp, oid)]["tx_hash"] + "/" + self.edges[(nesp, oid)]["log_index"]}
        binds = {v["tx_hash"] + "/" + v["log_index"] for k, v in self.bindings.items() if k[:2] == (nesp, oid)}
        for t in self.tags:
            at = t["tx_hash"] + "/" + t["log_index"]
            if at in regs:
                t["expect"] = {"keep_first": "accepted", "reject_all": registration}
            elif at in binds:
                t["expect"] = {"keep_first": "accepted", "reject_all": bindings}

    def decoding_edges(self, F, reg, bound):
        """Values where SQL and eth_abi could part ways: a uint256 above 2^128, empty and unaligned strings,
        a uint8 at its maximum, and Upgraded logs that do not decode."""
        a1, ok = self.agents["A1"], "accepted"
        self.case = "orderId 2^256-1 without a NESP order"
        (r,) = self.forge(F, [reg(2**256 - 1)])
        self.expect(r, "OrderRegistered", "rejected:no_order_created")
        self.case = "empty listingUri"
        oid = self.fresh()
        r, ab = self.forge(F, [reg(oid, uri=b""), bound(oid, a1, 0, self.alice)])
        self.expect(r, "OrderRegistered", ok)
        self.expect(ab, "AgentBound", ok)
        self.case = "string offset 97, not a multiple of 32"
        oid = self.fresh()
        t, d = reg(oid)
        (r,) = self.forge(F, [(t, d[:32] + word(97) + d[64:96] + b"\0" + d[96:])])
        self.expect(r, "OrderRegistered", ok)
        self.case = "listing kind 255 and role 255 are absent, beside a valid registration of the same order"
        oid = self.fresh()
        (r,) = self.forge(F, [reg(oid, kind=255)])
        self.absent(r, "OrderRegistered")
        r, ab = self.forge(F, [reg(oid), bound(oid, a1, 0, self.alice)])
        self.expect(r, "OrderRegistered", ok)
        self.expect(ab, "AgentBound", ok)
        (ab,) = self.forge(F, [bound(oid, self.agents["B1"], 255, self.bob)])
        self.absent(ab, "AgentBound")
        self.case = "Upgraded with a dirty topic, Upgraded with an extra topic; the tag stays"
        for topics in ([tb(T_UPGRADED), b"\x01" + word(self.implV2)[1:]], [tb(T_UPGRADED), word(self.implV2), word(0)]):
            (lg,) = self.forge(F, [(topics, b"")])
            self.absent(lg, "Upgraded")
        oid = self.fresh()
        (r,) = self.forge(F, [reg(oid)])
        self.expect(r, "OrderRegistered", ok)

    def dirty_abi(self, F, reg, bound):
        """SPEC §7.4 strict decoding: each malformed log sits beside a real NESP order, so only decoding decides."""

        def patch(data, offset, value):
            return data[:offset] + value + data[offset + len(value):]

        def malformed(event, topics, data):
            (lg,) = self.forge(F, [(topics, data)])
            self.absent(lg, event)

        # OrderRegistered data: kind (word 0), string offset (word 1), hash (word 2), length (word 3), bytes.
        registrations = {
            "dirty ABI: client topic with a high bit set": lambda t, d: ([*t[:3], b"\x01" + t[3][1:]], d),
            "dirty ABI: client topic missing": lambda t, d: (t[:3], d),
            "dirty ABI: listingKind word holding 256": lambda t, d: (t, patch(d, 30, b"\x01")),
            "dirty ABI: nonzero string padding": lambda t, d: (t, d[:-1] + b"\x01"),
            "dirty ABI: string offset into the head": lambda t, d: (t, patch(d, 32, word(64))),
            "dirty ABI: string length past the data": lambda t, d: (t, patch(d, 96, word(1000))),
            "dirty ABI: string padding cut short": lambda t, d: (t, d[:-1]),
        }
        for label, mutate in registrations.items():
            self.case = label
            malformed("OrderRegistered", *mutate(*reg(self.fresh())))

        self.case = "valid, not canonical: string offset skips a word"
        t, d = reg(self.fresh())
        (lg,) = self.forge(F, [(t, patch(d, 32, word(128))[:96] + b"\0" * 32 + d[96:])])
        self.expect(lg, "OrderRegistered", "accepted")
        self.case = "valid, not canonical: junk after the encoding"
        t, d = reg(self.fresh())
        (lg,) = self.forge(F, [(t, d + b"\xff" * 7)])
        self.expect(lg, "OrderRegistered", "accepted")

        # AgentBound data: nesp (word 0), role (word 1), agentOwner (word 2), wallet (word 3).
        self.case = "dirty ABI: AgentBound beside a valid registration"
        oid = self.fresh()
        (lg,) = self.forge(F, [reg(oid)])
        self.expect(lg, "OrderRegistered", "accepted")
        t, d = bound(oid, self.agents["A1"], 1, self.bob)
        bindings = {
            "dirty ABI: identityRegistry topic with a high bit set": ([*t[:2], b"\x01" + t[2][1:], t[3]], d),
            "dirty ABI: agentId topic missing": (t[:3], d),
            "dirty ABI: role word with a high bit set": (t, patch(d, 32, b"\x01")),
            "dirty ABI: wallet word with a high bit set": (t, patch(d, 96, b"\x01")),
            "dirty ABI: data one word short": (t, d[:96]),
        }
        for label, (vt, vd) in bindings.items():
            self.case = label
            malformed("AgentBound", vt, vd)

    # ------------------------------------------------------------------ ground truth

    def expected(self, dataset):
        tags = [{**t, "tx_hash": t["tx_hash"].lower()} for t in self.tags]
        malformed = [{**m, "tx_hash": m["tx_hash"].lower()} for m in self.malformed]
        residuals = [{**x, "tx_hash": x["tx_hash"].lower()} for x in self.residuals]
        out = {"tags": tags, "malformed": malformed, "residuals": residuals, "listing_cases": self.listing_cases,
               "lifecycle_cases": self.lifecycle_cases, "labels": self.labels()}
        if dataset == "honest":
            out["tables"] = self.honest_tables()
        return out

    def labels(self):
        named = {n: getattr(self, n) for n in ("ms", "alice", "bob", "carol", "dave", "erin", "oA", "oB", "oC", "rogue",
                                               "implV1", "implV2", "implF", "proxy2", "fake_nesp") if hasattr(self, n)}
        named.update({n: getattr(self, n).address for n in ("nespA", "nespB", "proxy", "rogue_proxy", "W", "sw", "tl")})
        named.update({n: getattr(self, n).address for n in ("tl2", "relay", "relayP") if hasattr(self, n)})
        named["announced-only"] = ANNOUNCED
        named["announced-elsewhere"] = ELSEWHERE
        named.update({f"eip155:{self.chain_id}:{c.address}": n for n, c in (("R1", self.R1), ("R2", self.R2))})
        return {(k if k.startswith("eip155") else v): (v if k.startswith("eip155") else k) for k, v in named.items()}

    def honest_tables(self):
        edges = list(self.edges.values())
        bindings = list(self.bindings.values())
        listings = []
        for e in edges:
            owner_role = {"0": 1, "1": 0}[e["listing_kind"]]
            bd = self.bindings.get((e["nesp"], int(e["order_id"]), owner_role))
            if bd:
                listings.append({"agent_registry": bd["agent_registry"], "agent_id": bd["agent_id"],
                                 "listing_uri_hex": e["listing_uri_hex"], "listing_hash": e["listing_hash"]})
        listings = [dict(t) for t in {tuple(x.items()) for x in listings}]
        names = {self.ops.topics[n]: n for n in LIFECYCLE_EVENTS}
        nesps = {self.nespA.address, self.nespB.address}
        lifecycle = []
        for rc in self.c.receipts:
            for lg in rc["logs"]:
                addr, t0 = lg["address"].lower(), lg["topics"][0]
                if addr not in nesps or t0 not in names:
                    continue
                oid = int(lg["topics"][self.ops.order_topic[t0]], 16)
                if (addr, oid) in self.edges:
                    lifecycle.append({"nesp": addr, "order_id": str(oid),
                                      "block_number": str(int(lg["blockNumber"], 16)),
                                      "log_index": str(int(lg["logIndex"], 16)),
                                      "tx_hash": lg["transactionHash"].lower(), "event": names[lg["topics"][0]]})
        return {
            "edges": edges,
            "bindings": bindings,
            "agents": [dict(agent_registry=r, agent_id=i) for r, i in {(x["agent_registry"], x["agent_id"]) for x in bindings}],
            "wallets": [dict(address=w) for w in {e[k] for e in edges for k in ("client", "contractor")}],
            "listings": listings,
            "listing_checks": [{**x, "result": "unchecked"} for x in listings],
            "lifecycle": lifecycle,
        }


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def main():
    dataset = sys.argv[1] if len(sys.argv) > 1 else ""
    if dataset not in ("honest", "adversarial"):
        sys.exit("usage: market.py honest|adversarial")
    if not NESP_ARTIFACT.exists():
        sys.exit("run script/build-nesp.sh first")
    out = HERE / "out" / dataset
    out.mkdir(parents=True, exist_ok=True)
    subprocess.run(["forge", "build", "src", "script", "test/mocks", str(HERE / "contracts")], cwd=ROOT, check=True)
    port = free_port()
    cfg_path = out / "anvil.json"
    cfg_path.unlink(missing_ok=True)
    anvil = subprocess.Popen(["anvil", "--port", str(port), "--accounts", "16", "--config-out", str(cfg_path), "--silent"])
    try:
        for _ in range(100):
            if cfg_path.exists() and cfg_path.stat().st_size:
                break
            time.sleep(0.1)
        time.sleep(0.3)
        chain = Chain(f"http://127.0.0.1:{port}")
        m = Market(chain, json.loads(cfg_path.read_text()))
        m.setup()
        m.honest()
        if dataset == "adversarial":
            m.adversarial()
        logs = chain.rpc("eth_getLogs", {"fromBlock": "0x0", "toBlock": "latest"})
        (out / "logs.json").write_text(json.dumps(logs))
        config = {"chainId": m.chain_id, "proxies": m.proxies}
        (out / "config.json").write_text(json.dumps(config, indent=1))
        (out / "expected.json").write_text(json.dumps(m.expected(dataset), indent=1))
        print(f"{dataset}: {len(logs)} logs, {len(m.edges)} honest edges, {len(m.tags)} tagged Ravenport logs -> {out}")
    finally:
        anvil.terminate()
        cfg_path.unlink(missing_ok=True)


if __name__ == "__main__":
    main()
