"""Runs a scripted Ravenport market on a local anvil and exports the raw logs.

Writes to out/ (gitignored):
  logs.json      eth_getLogs output for the whole chain
  config.json    chain id, the official proxy, and address labels
  expected.json  the fact graph the script meant to produce, by construction

NESP's ABI and bytecode come from .nesp/NESPCore.json (script/build-nesp.sh). The Settlement type string
for settleWithSigs is read at runtime from the NESP checkout and checked against SETTLEMENT_TYPEHASH().
"""

import json
import os
import re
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

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
OUT = HERE / "out"
NESP_ARTIFACT = ROOT / ".nesp" / "NESPCore.json"
ZERO = "0x" + "00" * 20
DAY = 86_400
MIN_DELAY = 7 * DAY
SECP_N = 0xFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFEBAAEDCE6AF48A03BBFD25E8CD0364141
ORDER_PLACED = keccak(
    text="OrderPlaced(uint256,uint256,uint256,address,address,address,address,address,address,address,uint8,string,bytes32)"
)


def artifact(name, file=None):
    return json.loads((ROOT / "out" / f"{file or name}.sol" / f"{name}.json").read_text())


def abi_type(p):
    t = p["type"]
    if t.startswith("tuple"):
        return "(" + ",".join(abi_type(c) for c in p["components"]) + ")" + t[len("tuple") :]
    return t


class Chain:
    def __init__(self, url):
        self.url, self.n = url, 0

    def rpc(self, method, *params):
        self.n += 1
        body = json.dumps({"jsonrpc": "2.0", "id": self.n, "method": method, "params": list(params)}).encode()
        req = urllib.request.Request(self.url, body, {"Content-Type": "application/json"})
        r = json.load(urllib.request.urlopen(req))
        if "error" in r:
            raise RuntimeError(f"{method}: {r['error']}")
        return r["result"]

    def send(self, sender, to, data, value=0):
        tx = {"from": sender, "data": "0x" + data.hex(), "value": hex(value)}
        if to:
            tx["to"] = to
        h = self.rpc("eth_sendTransaction", tx)
        while (rc := self.rpc("eth_getTransactionReceipt", h)) is None:
            time.sleep(0.01)
        assert rc["status"] == "0x1", rc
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
        return Contract(self, art["abi"], self.send(sender, None, code)["contractAddress"])

    def warp(self, seconds):
        self.rpc("evm_increaseTime", seconds)
        self.rpc("evm_mine")

    def now(self):
        return int(self.rpc("eth_getBlockByNumber", "latest", False)["timestamp"], 16)


class Contract:
    def __init__(self, chain, abi, address):
        self.chain, self.abi, self.address = chain, abi, address.lower()
        self.fns = {f["name"]: f for f in abi if f["type"] == "function"}

    def at(self, address):
        return Contract(self.chain, self.abi, address)

    def data(self, name, *args, **kw):
        f = self.fns[name]
        if kw:
            args = [kw[i["name"]] for i in f["inputs"]]
        types = [abi_type(i) for i in f["inputs"]]
        return keccak(text=f"{name}({','.join(types)})")[:4] + encode(types, list(args))

    def tx(self, sender, name, *args, value=0, **kw):
        return self.chain.send(sender, self.address, self.data(name, *args, **kw), value)

    def call(self, name, *args, **kw):
        raw = self.chain.rpc("eth_call", {"to": self.address, "data": "0x" + self.data(name, *args, **kw).hex()}, "latest")
        out = decode([abi_type(o) for o in self.fns[name]["outputs"]], bytes.fromhex(raw[2:]))
        return out[0] if len(out) == 1 else out


def sign(key, digest):
    sig = keys.PrivateKey(bytes.fromhex(key[2:])).sign_msg_hash(digest)
    s, v = sig.s, sig.v
    if s > SECP_N // 2:
        s, v = SECP_N - s, v ^ 1
    return sig.r.to_bytes(32, "big") + s.to_bytes(32, "big") + bytes([v + 27])


def settlement_type(nesp_repo, commit):
    src = subprocess.run(
        ["git", "-C", nesp_repo, "show", f"{commit}:CONTRACTS/core/NESPCore.sol"],
        check=True, capture_output=True, text=True,
    ).stdout
    return re.search(r'"(Settlement\([^"]*\))"', src).group(1)


def orderplaced_log_data(nesp, client, contractor, regs, owners, kind, uri: bytes, h, pad_words=0):
    """ABI-encode OrderPlaced's data; pad_words moves the string tail to a non-canonical offset."""
    head = encode(["address"] * 7 + ["uint8"], [nesp, client, contractor, *regs, *owners, kind])
    offset = 32 * (10 + pad_words)
    tail = encode(["uint256"], [len(uri)]) + uri + b"\0" * (-len(uri) % 32)
    return head + encode(["uint256", "bytes32"], [offset, h]) + b"\0" * (32 * pad_words) + tail


class Market:
    def __init__(self, chain, cfg, nesp_repo):
        self.c = chain
        a = cfg["available_accounts"]
        self.key = dict(zip(a, cfg["private_keys"]))
        (self.ms, self.gov, self.alice, self.bob, self.carol, self.dave, self.oA, self.oB, self.oC, self.wsigner,
         self.third, self.rogue, self.direct) = a[:13]
        self.labels = {}
        self.expected = {"edges": [], "non_edges": [], "owner_changes": [], "malformed": []}
        self.nesp_repo = nesp_repo
        self.commit = (ROOT / ".nesp" / "commit").read_text().strip()

    def label(self, name, addr):
        self.labels[addr.lower()] = name
        return addr

    # ------------------------------------------------------------ setup

    def setup(self):
        c, ms = self.c, self.ms
        for k in ("ms", "gov", "alice", "bob", "carol", "dave", "oA", "oB", "oC", "wsigner", "third", "rogue", "direct"):
            self.label(k, getattr(self, k))
        nesp_art = json.loads(NESP_ARTIFACT.read_text())
        self.nespA = c.deploy(ms, nesp_art, self.gov)
        self.nespB = c.deploy(ms, nesp_art, self.gov)
        self.label("nespA", self.nespA.address)
        self.label("nespB", self.nespB.address)
        self.eth = self.nespA.call("ETH_ADDRESS")
        assert self.eth.lower() == ZERO

        tl_art = artifact("TimelockController")
        self.tl = c.deploy(ms, tl_art, MIN_DELAY, [ms], [ms], ZERO)
        self.implV1 = c.deploy(ms, artifact("Ravenport"))
        self.implV2 = c.deploy(ms, artifact("RavenportV2"))
        self.implF = c.deploy(ms, artifact("ForgingRavenport", "MarketHelpers"))
        rp = artifact("Ravenport")
        init = Contract(c, rp["abi"], ZERO).data("initialize", self.nespA.address, self.tl.address)
        proxy = c.deploy(ms, artifact("ERC1967Proxy"), self.implV1.address, init)
        self.proxy = Contract(c, rp["abi"], proxy.address)
        rogue_init = Contract(c, rp["abi"], ZERO).data("initialize", self.nespA.address, self.rogue)
        self.rogue_proxy = Contract(c, rp["abi"], c.deploy(self.rogue, artifact("ERC1967Proxy"), self.implV1.address, rogue_init).address)
        for n in ("tl", "implV1", "implV2", "implF", "proxy", "rogue_proxy"):
            self.label(n, getattr(self, n).address)

        self.R1 = c.deploy(ms, artifact("MockIdentityRegistry"))
        self.R2 = c.deploy(ms, artifact("MockIdentityRegistry"))
        self.W = c.deploy(ms, artifact("MockERC1271Wallet"), self.wsigner)
        self.token = c.deploy(ms, artifact("MockERC20"))
        self.batch = c.deploy(ms, artifact("Batch", "MarketHelpers"))
        for n in ("R1", "R2", "W", "token", "batch"):
            self.label(n, getattr(self, n).address)
        for who in (self.alice, self.carol, self.third, self.direct, self.batch.address):
            self.token.tx(ms, "mint", who, 10**24)

        big = 2**255 + 7
        # agent name -> (registry, agentId, owner)
        self.agents = {
            "A1": (self.R1, 1, self.oA), "A0": (self.R1, 0, self.oA), "B1": (self.R1, 2, self.oB),
            "A2": (self.R1, 3, self.oA), "C1": (self.R1, 4, self.W.address), "Big": (self.R1, big, self.oB),
            "X1": (self.R2, 1, self.oB),
        }
        for reg, aid, owner in self.agents.values():
            reg.tx(ms, "mint", owner, aid)

    def chain_id(self):
        return int(self.c.rpc("eth_chainId"), 16)

    def signer_key(self, owner):
        return self.key[self.wsigner if owner == self.W.address else owner]

    # ------------------------------------------------------------ Ravenport orders

    def slot(self, proxy, agent, role, client, order, kind, uri, h, nesp):
        if agent is None:
            return (ZERO, 0, b"\0" * 32, b"")
        reg, aid, owner = self.agents[agent]
        nonce = secrets.token_bytes(32)
        auth = (role, reg.address, aid, nesp, client, order[0], order[1], order[2], order[3], order[4], kind, uri, h, nonce)
        return (reg.address, aid, nonce, sign(self.signer_key(owner), proxy.call("authDigest", auth)))

    def order_args(self, buyer, contractor, client_agent, contractor_agent, kind, uri, token, amount, windows, proxy=None):
        proxy = proxy or self.proxy
        nesp = proxy.call("nesp")
        order = (contractor, token, *windows)
        h = keccak(text=f"doc:{uri}")
        ca = self.slot(proxy, client_agent, 0, buyer, order, kind, uri, h, nesp)
        sa = self.slot(proxy, contractor_agent, 1, buyer, order, kind, uri, h, nesp)
        return (order, ca, sa, (kind, uri, h), amount), nesp

    def expect_edge(self, nesp, oid, impl, client, contractor, client_agent, contractor_agent, kind, uri, tag):
        def bind(agent, role, wallet):
            if agent is None:
                return None
            reg, aid, owner = self.agents[agent]
            return {"role": role, "registry": reg.address, "agentId": str(aid), "wallet": wallet.lower(), "owner": owner.lower()}

        self.expected["edges"].append({
            "tag": tag, "nesp": nesp.lower(), "orderId": str(oid), "implementation": impl.lower(),
            "client": client.lower(), "contractor": contractor.lower(), "listingKind": kind, "listingUri": uri,
            "bindings": [b for b in (bind(client_agent, "client", client), bind(contractor_agent, "contractor", contractor)) if b],
        })

    def place(self, tag, buyer, contractor, *, client_agent=None, contractor_agent=None, kind=0, token=None,
              amount=0, windows=(3 * DAY, 2 * DAY, DAY), proxy=None, impl=None, expect=True):
        token = token or self.eth
        proxy = proxy or self.proxy
        uri = f"https://listings.example/{tag}.json"
        args, nesp = self.order_args(buyer, contractor, client_agent, contractor_agent, kind, uri, token, amount, windows, proxy)
        if token != self.eth and amount:
            self.token.tx(buyer, "approve", proxy.address, amount)
        rc = proxy.tx(buyer, "placeOrder", *args, value=amount if token == self.eth else 0)
        oid = next(int(lg["topics"][1], 16) for lg in rc["logs"] if lg["topics"][0] == "0x" + ORDER_PLACED.hex())
        if expect:
            self.expect_edge(nesp, oid, impl or self.implV1.address, buyer, contractor, client_agent, contractor_agent, kind, uri, tag)
        return oid

    def transfer_agent(self, agent, to):
        reg, aid, owner = self.agents[agent]
        reg.tx(owner, "transferFrom", owner, to, aid)
        self.agents[agent] = (reg, aid, to)
        return owner

    def upgrade(self, impl, init=b""):
        data = self.proxy.data("upgradeToAndCall", impl, init)
        salt = secrets.token_bytes(32)
        self.tl.tx(self.ms, "schedule", self.proxy.address, 0, data, b"\0" * 32, salt, MIN_DELAY)
        self.c.warp(MIN_DELAY)
        self.tl.tx(self.ms, "execute", self.proxy.address, 0, data, b"\0" * 32, salt)

    def settle_sigs(self, nesp, oid, amount, proposer, acceptor):
        typestr = settlement_type(self.nesp_repo, self.commit)
        typehash = keccak(text=typestr)
        assert typehash == nesp.call("SETTLEMENT_TYPEHASH")
        fields = re.findall(r"(\w+) (\w+)", typestr[typestr.index("(") + 1 : -1])
        deadline = self.c.now() + 3600
        values = {"orderId": oid, "tokenAddr": nesp.call("getOrder", oid)[2], "amountToSeller": amount,
                  "proposer": proposer, "acceptor": acceptor, "nonce": nesp.call("nonces", oid, proposer),
                  "deadline": deadline}
        struct = keccak(typehash + encode([t for t, _ in fields], [values[n] for _, n in fields]))
        digest = keccak(b"\x19\x01" + nesp.call("DOMAIN_SEPARATOR") + struct)
        nesp.tx(self.third, "settleWithSigs", oid, amount, proposer, acceptor, values["nonce"], deadline,
                sign(self.key[proposer], digest), sign(self.key[acceptor], digest))

    # ------------------------------------------------------------ scenario

    def run(self):
        A, c, tok = self.nespA, self.c, self.token.address
        eth = 10**18

        # O_A1: service, both slots, ETH, third-party top-up, accept -> ready -> approveReceipt, withdraw.
        o1 = self.place("A1-service-both", self.alice, self.bob, client_agent="A1", contractor_agent="B1", amount=eth)
        A.tx(self.third, "depositEscrow", o1, eth // 10, value=eth // 10)
        A.tx(self.bob, "acceptOrder", o1)
        A.tx(self.bob, "markReady", o1)
        A.tx(self.alice, "approveReceipt", o1)
        A.tx(self.bob, "withdraw", self.eth)

        # O_A2: demand, agentId 0, contractor slot empty, ERC-20, amount 0; client and third party fund later.
        o2 = self.place("A2-demand-agent0", self.carol, self.dave, client_agent="A0", kind=1, token=tok)
        self.token.tx(self.carol, "approve", A.address, 100)
        A.tx(self.carol, "depositEscrow", o2, 100)
        self.token.tx(self.third, "approve", A.address, 50)
        A.tx(self.third, "depositEscrow", o2, 50)
        A.tx(self.dave, "acceptOrder", o2)
        A.tx(self.dave, "markReady", o2)
        c.warp(2 * DAY)
        A.tx(self.third, "timeoutSettle", o2)

        # O_A3: service, client slot empty, ERC-1271 contractor agent; extensions, client dispute, negotiated settle.
        o3 = self.place("A3-service-1271", self.carol, self.dave, contractor_agent="C1", amount=2 * eth)
        A.tx(self.dave, "acceptOrder", o3)
        A.tx(self.carol, "extendDue", o3, 4 * DAY)
        A.tx(self.dave, "extendReview", o3, 3 * DAY)
        A.tx(self.carol, "raiseDispute", o3)
        self.settle_sigs(A, o3, eth // 2, self.dave, self.carol)

        # O_A4: huge agentId as contractor; contractor raises the dispute; forfeited by timeout.
        o4 = self.place("A4-forfeit-bigid", self.alice, self.bob, client_agent="A2", contractor_agent="Big", token=tok, amount=300)
        A.tx(self.bob, "acceptOrder", o4)
        A.tx(self.bob, "raiseDispute", o4)
        c.warp(DAY)
        A.tx(self.third, "timeoutForfeit", o4)

        # O_A5: demand, same owner on both slots across two registries; client cancels before acceptance.
        o5 = self.place("A5-same-owner", self.alice, self.bob, client_agent="X1", contractor_agent="B1", kind=1, amount=eth // 10)
        A.tx(self.alice, "cancelOrder", o5)

        # A2 changes hands oA -> oC between orders.
        prev = self.transfer_agent("A2", self.oC)
        self.expected["owner_changes"].append({"agent": "A2", "from": prev.lower(), "to": self.oC.lower()})
        o6 = self.place("A6-after-transfer", self.carol, self.bob, client_agent="A2", contractor_agent="B1", amount=eth // 5)
        A.tx(self.bob, "acceptOrder", o6)
        A.tx(self.bob, "cancelOrder", o6)

        # O_A7 + O_A8: a smart wallet approves and places two orders in one transaction.
        b = self.batch.address
        args7, _ = self.order_args(b, self.bob, None, "B1", 0, "https://listings.example/A7-batch.json", tok, 40, (3 * DAY, 2 * DAY, DAY))
        args8, _ = self.order_args(b, self.dave, None, "A1", 0, "https://listings.example/A8-batch.json", tok, 60, (0, 0, 0))
        calls = [(tok, 0, self.token.data("approve", self.proxy.address, 100)),
                 (self.proxy.address, 0, self.proxy.data("placeOrder", *args7)),
                 (self.proxy.address, 0, self.proxy.data("placeOrder", *args8))]
        rc = self.batch.tx(self.ms, "run", calls)
        o7, o8 = [int(lg["topics"][1], 16) for lg in rc["logs"] if lg["topics"][0] == "0x" + ORDER_PLACED.hex()]
        self.expect_edge(A.address, o7, self.implV1.address, b, self.bob, None, "B1", 0, "https://listings.example/A7-batch.json", "A7-batch")
        self.expect_edge(A.address, o8, self.implV1.address, b, self.dave, None, "A1", 0, "https://listings.example/A8-batch.json", "A8-batch")
        A.tx(self.dave, "acceptOrder", o8)

        # A2 changes hands again, to the ERC-1271 wallet.
        prev = self.transfer_agent("A2", self.W.address)
        self.expected["owner_changes"].append({"agent": "A2", "from": prev.lower(), "to": self.W.address.lower()})
        self.place("A9-1271-client", self.alice, self.bob, client_agent="A2", contractor_agent="B1")

        # revokeAuth: the revoked authorization cannot place an order; a non-owner cannot revoke.
        args, _ = self.order_args(self.alice, self.bob, None, "B1", 0, "https://listings.example/revoked.json", self.eth, 0, (DAY, DAY, DAY))
        nonce = args[2][2]
        assert self.c.reverts(self.carol, self.proxy.address, self.proxy.data("revokeAuth", self.R1.address, 2, nonce))
        self.proxy.tx(self.oB, "revokeAuth", self.R1.address, 2, nonce)
        assert self.c.reverts(self.alice, self.proxy.address, self.proxy.data("placeOrder", *args))

        # Direct NESP orders and an order through an unofficial proxy: none of them may enter the graph.
        rc = A.tx(self.direct, "createAndDeposit", tokenAddr=self.eth, contractor=self.bob, dueSec=DAY, revSec=DAY,
                  disSec=DAY, feeRecipient=ZERO, feeBps=0, amount=eth, value=eth)
        d1 = int(rc["logs"][0]["topics"][1], 16)
        A.tx(self.bob, "acceptOrder", d1)
        A.tx(self.direct, "approveReceipt", d1)
        rc = A.tx(self.third, "createOrderFor", client=self.carol, tokenAddr=self.eth, contractor=self.dave, dueSec=DAY,
                  revSec=DAY, disSec=DAY, feeRecipient=ZERO, feeBps=0)
        d2 = int(rc["logs"][0]["topics"][1], 16)
        A.tx(self.carol, "cancelOrder", d2)
        u1 = self.place("U1-unofficial", self.alice, self.bob, contractor_agent="B1", amount=eth // 100,
                        proxy=self.rogue_proxy, expect=False)
        A.tx(self.bob, "acceptOrder", u1)
        self.expected["non_edges"] += [
            {"tag": "D1-direct", "nesp": A.address, "orderId": str(d1)},
            {"tag": "D2-createOrderFor-third", "nesp": A.address, "orderId": str(d2)},
            {"tag": "U1-unofficial-proxy", "nesp": A.address, "orderId": str(u1)},
        ]

        # Upgrade to V2 and rebind to NESP-B; orderIds restart at 1 there.
        self.upgrade(self.implV2.address, Contract(c, artifact("RavenportV2")["abi"], ZERO).data("rebindNesp", self.nespB.address))
        B = self.nespB
        V2 = self.implV2.address
        b1 = self.place("B1-nespB", self.alice, self.bob, client_agent="A1", contractor_agent="B1", amount=eth, impl=V2)
        assert b1 == 1 and o1 == 1
        B.tx(self.bob, "acceptOrder", b1)
        B.tx(self.bob, "markReady", b1)
        B.tx(self.alice, "approveReceipt", b1)
        self.batch.tx(self.ms, "run", [(A.address, 0, A.data("approveReceipt", o8))])
        self.place("B2-nespB-demand", self.carol, self.dave, client_agent="A0", kind=1, impl=V2)

        self.forgeries(A, B)

        # Recover: upgrade back to V2; the next order is tagged V2 again.
        self.upgrade(V2)
        b5 = self.place("B5-after-recovery", self.alice, self.dave, client_agent="A2", contractor_agent="C1", amount=1, impl=V2)
        B.tx(self.dave, "acceptOrder", b5)

    def forgeries(self, A, B):
        """A malicious implementation behind the official proxy (SPEC §7.4)."""
        self.upgrade(self.implF.address)
        F = Contract(self.c, artifact("ForgingRavenport", "MarketHelpers")["abi"], self.proxy.address)
        R1, oB = self.R1.address, self.oB
        h = keccak(text="forged")

        def placed(oid, nesp, client=None, contractor=None, regs=(ZERO, ZERO), ids=(0, 0), owners=(ZERO, ZERO),
                   uri=b"https://forged.example", pad=0):
            topics = [ORDER_PLACED, oid.to_bytes(32, "big"), ids[0].to_bytes(32, "big"), ids[1].to_bytes(32, "big")]
            data = orderplaced_log_data(nesp, client or self.alice, contractor or self.bob, regs, owners, 0, uri, h, pad)
            return topics, data

        def create_for(nesp):
            return nesp.data("createOrderFor", client=self.alice, tokenAddr=self.eth, contractor=self.bob, dueSec=DAY,
                             revSec=DAY, disSec=DAY, feeRecipient=ZERO, feeBps=0)

        def non_edge(tag, nesp, oid):
            self.expected["non_edges"].append({"tag": tag, "nesp": nesp.lower(), "orderId": str(oid)})

        # F1: no NESP order at all; invalid UTF-8 listingUri at a non-canonical string offset.
        t, d = placed(999, B.address, regs=(ZERO, R1), ids=(0, 2), owners=(ZERO, oB), uri=b"\xff\xfebad", pad=1)
        F.tx(self.rogue, "forge", ZERO, b"", t, d)
        non_edge("F1-no-nesp-order", B.address, 999)

        # F2: the proxy creates an order on NESP-A, but OrderPlaced names NESP-B.
        oid = A.call("nextOrderId")
        t, d = placed(oid, B.address, regs=(ZERO, R1), ids=(0, 2), owners=(ZERO, oB))
        F.tx(self.rogue, "forge", A.address, create_for(A), t, d)
        non_edge("F2-wrong-nesp", B.address, oid)
        non_edge("F2-wrong-nesp-orderCreatedFor-side", A.address, oid)

        # F3: a well-formed edge with an unsigned binding. Only the implementation tag tells readers apart.
        # The client slot has registry 0 but a nonzero agentId and owner: it is an empty slot.
        oid = B.call("nextOrderId")
        uri = "https://例え.example/ø"
        t, d = placed(oid, B.address, regs=(ZERO, R1), ids=(77, 2), owners=("0x" + "de" * 20, oB), uri=uri.encode(), pad=2)
        F.tx(self.rogue, "forge", B.address, create_for(B), t, d)
        self.expected["edges"].append({
            "tag": "F3-forged-edge", "nesp": B.address, "orderId": str(oid), "implementation": self.implF.address,
            "client": self.alice.lower(), "contractor": self.bob.lower(), "listingKind": 0, "listingUri": uri,
            "bindings": [{"role": "contractor", "registry": R1, "agentId": "2", "wallet": self.bob.lower(), "owner": oB.lower()}],
        })

        # F4: same transaction, but NESP's creator is the batch contract, not the proxy.
        oid = B.call("nextOrderId")
        t, d = placed(oid, B.address)
        self.batch.tx(self.ms, "run", [(B.address, 0, create_for(B)), (self.proxy.address, 0, F.data("forge", ZERO, b"", t, d))])
        non_edge("F4-creator-not-proxy", B.address, oid)

        # F5: reuses orderId 1 on NESP-B (a real edge) in another transaction.
        t, d = placed(1, B.address, contractor=self.dave)
        F.tx(self.rogue, "forge", ZERO, b"", t, d)

        # F6: two OrderPlaced for the same new NESP order in one transaction.
        oid = B.call("nextOrderId")
        t1, d1 = placed(oid, B.address, regs=(ZERO, R1), ids=(0, 2), owners=(ZERO, oB), uri=b"https://forged.example/first")
        t2, d2 = placed(oid, B.address, regs=(R1, ZERO), ids=(1, 0), owners=(self.oA, ZERO), uri=b"https://forged.example/second")
        self.batch.tx(self.ms, "run", [(self.proxy.address, 0, F.data("forge", B.address, create_for(B), t1, d1)),
                                       (self.proxy.address, 0, F.data("forge", ZERO, b"", t2, d2))])
        self.expected["duplicate_key"] = {"tag": "F6-two-orderplaced-one-order", "nesp": B.address, "orderId": str(oid)}

        # F7: non-canonical ABI encodings, each beside a real NESP order, so only decoding decides.
        # Data layout: head words 0-9, then the string's length word (10) and padded bytes (11).
        def word_byte(w, b, v):
            return lambda d: d[: 32 * w + b] + bytes([v]) + d[32 * w + b + 1 :]

        malformed = {
            "F7a-dirty-address": word_byte(2, 0, 1),
            "F7b-uint8-over-255": word_byte(7, 30, 1),
            "F7c-dirty-string-padding": lambda d: d[:-1] + b"\x01",
            "F7d-offset-into-head": lambda d: d[: 32 * 8] + (32 * 7).to_bytes(32, "big") + d[32 * 9 :],
        }
        for tag, mutate in malformed.items():
            oid = B.call("nextOrderId")
            t, d = placed(oid, B.address, regs=(ZERO, R1), ids=(0, 2), owners=(ZERO, oB))
            F.tx(self.rogue, "forge", B.address, create_for(B), t, mutate(d))
            self.expected["malformed"].append({"tag": tag, "nesp": B.address, "orderId": str(oid)})


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def main():
    nesp_repo = os.environ.get("NESP_REPO") or sys.exit("set NESP_REPO to the NESP checkout")
    if not NESP_ARTIFACT.exists():
        sys.exit("run script/build-nesp.sh first")
    OUT.mkdir(exist_ok=True)
    subprocess.run(["forge", "build", "src", "test", str(HERE / "contracts")], cwd=ROOT, check=True)
    port = free_port()
    cfg_path = OUT / "anvil.json"
    cfg_path.unlink(missing_ok=True)
    anvil = subprocess.Popen(["anvil", "--port", str(port), "--accounts", "16", "--config-out", str(cfg_path), "--silent"])
    try:
        for _ in range(100):
            if cfg_path.exists() and cfg_path.stat().st_size:
                break
            time.sleep(0.1)
        time.sleep(0.3)
        chain = Chain(f"http://127.0.0.1:{port}")
        m = Market(chain, json.loads(cfg_path.read_text()), nesp_repo)
        m.setup()
        m.run()
        logs = chain.rpc("eth_getLogs", {"fromBlock": "0x0", "toBlock": "latest"})
        (OUT / "logs.json").write_text(json.dumps(logs))
        (OUT / "config.json").write_text(json.dumps({
            "chainId": m.chain_id(), "proxies": [m.proxy.address], "labels": m.labels,
        }, indent=1))
        (OUT / "expected.json").write_text(json.dumps(m.expected, indent=1))
        print(f"{len(logs)} logs, {len(m.expected['edges'])} expected edges -> {OUT}")
    finally:
        anvil.terminate()
        cfg_path.unlink(missing_ok=True)


if __name__ == "__main__":
    main()
