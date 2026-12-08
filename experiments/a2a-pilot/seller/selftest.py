"""Self-test of the seller party against a stand-in buyer, on a fresh private anvil.

Run from experiments/a2a-pilot/:  .venv/bin/python -m seller.selftest

It starts anvil on 8546 (harness/devchain.sh), the seller (8811) and bidder (8812) as real processes, and
a stand-in buyer on 8821 written from my own reading of the spec. It drives both roles over HTTP only,
asserts what a counterparty or the chain can observe, then stops everything it started.
"""

import json
import os
import pathlib
import subprocess
import sys
import time
import uuid

from eth_account import Account
from eth_account.messages import encode_typed_data

import transport

from . import protocol as P
from .eth import ORDER_PLACED, RAVENPORT, REGISTRY, ZERO32, ZERO_ADDR, Abi, Chain, checksum, keccak

HERE = pathlib.Path(__file__).resolve().parent
PILOT = HERE.parent
ENV = HERE / "dev-env.json"
PRICE = 1_000_000_000_000_000
BUDGET = 3_000_000_000_000_000
passed = 0


def ok(cond, what: str, detail="") -> None:
    global passed
    if not cond:
        print(f"FAIL {what} {detail}", flush=True)
        raise SystemExit(1)
    passed += 1
    print(f"ok   {what}", flush=True)


def post(url: str, body: dict) -> dict:
    status, raw = transport.request("POST", url, json.dumps(body).encode(), sender="standin")
    return json.loads(raw)


class StandInBuyer:
    """The buyer side, from SPEC §6.2-§6.3 and negotiation §3-§5, kept minimal."""

    def __init__(self, env: dict):
        self.env = env
        me = env["parties"]["buyer"]
        self.chain = Chain(env["rpcUrl"], env["chainId"])
        with open(env["nespAbi"]) as f:
            self.nesp_abi = Abi(json.load(f)["abi"])
        self.proxy, self.nesp = env["contracts"]["ravenport"], env["contracts"]["nesp"]
        self.registry = env["contracts"]["identityRegistry"]
        self.owner_key, self.wallet_key = me["ownerKey"], me["walletKey"]
        self.wallet = Account.from_key(self.wallet_key).address.lower()
        reg = f"eip155:{env['chainId']}:{self.registry.lower()}"
        self.agent = {"agentRegistry": reg, "agentId": int(me["agentId"])}
        self.seller_agent = {"agentRegistry": reg, "agentId": int(env["parties"]["seller"]["agentId"])}
        self.seller = env["parties"]["seller"]["baseUrl"]
        self.bidder = env["parties"]["bidder"]["baseUrl"]
        self.base = me["baseUrl"]
        self._publish_demand()
        transport.serve(me["port"], self.handle)

    # --- the buyer's own demand listing and endpoint, for the bidder flow

    def _publish_demand(self) -> None:
        reg8004 = f"eip155:{self.env['chainId']}:{checksum(self.registry)}"
        doc = {"registrations": [{"agentRegistry": reg8004, "agentId": self.agent["agentId"]}],
               "name": "Need a summary", "description": "Summarize one page.",
               "inputs": {"type": "object"}, "outputs": {"type": "object"}, "price": str(BUDGET),
               "settlement": {"nesp": f"eip155:{self.env['chainId']}:{self.nesp}", "token": ZERO_ADDR,
                              "dueSec": 3600, "revSec": 3600, "disSec": 600},
               "expiresAt": int(time.time()) + 86400}
        self.demand_bytes = json.dumps(doc).encode()
        uri = f"{self.base}/demand.json"
        h = "0x" + keccak(self.demand_bytes).hex()
        self.demand = {"kind": P.KIND_DEMAND, "uri": uri, "contentHash": h}
        sig = P.sign("RavenportListing", P.SHORT_DOMAIN, P.listing_values(1, self.agent, uri, h), self.owner_key)
        self.regfile = {"type": P.REGISTRATION_TYPE, "name": "stand-in buyer", "description": "",
                        "services": [{"name": "A2A", "endpoint": f"{self.base}/card.json", "version": "0.3.0"}],
                        "demands": [{"name": "Ravenport", "endpoint": uri, "version": "1", "contentHash": h,
                                     "signer": Account.from_key(self.owner_key).address, "signature": sig}],
                        "active": True, "registrations": [{"agentId": 0, "agentRegistry": reg8004}]}
        self.bids = {}

    def handle(self, method, path, body):
        files = {"/registration.json": json.dumps(self.regfile).encode(), "/demand.json": self.demand_bytes,
                 "/card.json": json.dumps({"url": f"{self.base}/a2a"}).encode()}
        if method == "GET" and path in files:
            return 200, "application/json", files[path]
        req = json.loads(body)
        data = next(p["data"] for p in req["params"]["message"]["parts"] if p.get("kind") == "data")
        m = P.parse(data)
        dig = P.digest("RavenportDeal", P.SHORT_DOMAIN, P.deal_values(m))
        assert P.check_signature(self.chain, m["terms"]["contractor"], dig, m["dealSig"]) is None
        assert m["auth"] is None and m["expiresAt"] >= time.time() and m["terms"]["price"] <= BUDGET
        self.bids[m["id"]] = data
        acc = {"type": "ravenport.accept", "id": P.rand32(), "replyTo": m["id"], "from": P.agent_json(self.agent),
               "dealSig": P.sign("RavenportDeal", P.SHORT_DOMAIN, P.deal_values(m), self.owner_key)}
        result = {"kind": "message", "role": "agent", "messageId": str(uuid.uuid4()),
                  "parts": [{"kind": "data", "data": acc}]}
        return 200, "application/json", json.dumps({"jsonrpc": "2.0", "id": req["id"], "result": result}).encode()

    # --- talking to the seller

    def ctl(self, base: str, op: str, body: dict = None) -> dict:
        return post(f"{base}/control/{op}", body or {})

    def state(self, base: str) -> dict:
        return json.loads(transport.request("GET", f"{base}/control/state", sender="standin")[1])

    def send(self, data: dict):
        """Send one Ravenport message to the seller; return (Ravenport reply or None, full A2A result)."""
        msg = {"kind": "message", "role": "user", "messageId": str(uuid.uuid4()), "contextId": "selftest",
               "parts": [{"kind": "data", "data": data}], "extensions": [P.SPEC_URI]}
        res = post(self.a2a, {"jsonrpc": "2.0", "id": 1, "method": "message/send", "params": {"message": msg}})["result"]
        part = next((p["data"] for p in res["parts"] if p.get("kind") == "data"), None)
        return part, res

    def discover_seller(self) -> dict:
        """SPEC §6.3 buyer check, written independently of the seller's own verifier."""
        aid = self.seller_agent["agentId"]
        uri = self.chain.call(self.registry, REGISTRY["tokenURI"], aid)
        reg = json.loads(transport.request("GET", uri, sender="standin")[1])
        entry = next(e for e in reg["services"] if e["name"] == "Ravenport")
        owner = self.chain.call(self.registry, REGISTRY["ownerOf"], aid).lower()
        typed = {"types": {"EIP712Domain": [{"name": "name", "type": "string"}, {"name": "version", "type": "string"}],
                           "RavenportListing": [{"name": "kind", "type": "uint8"}, {"name": "agentRegistry", "type": "string"},
                                                {"name": "agentId", "type": "uint256"}, {"name": "uri", "type": "string"},
                                                {"name": "contentHash", "type": "bytes32"}]},
                 "primaryType": "RavenportListing", "domain": {"name": "Ravenport", "version": "1"},
                 "message": {"kind": 0, "agentRegistry": self.seller_agent["agentRegistry"], "agentId": aid,
                             "uri": entry["endpoint"], "contentHash": entry["contentHash"]}}
        recovered = Account.recover_message(encode_typed_data(full_message=typed), signature=entry["signature"])
        raw = transport.request("GET", entry["endpoint"], sender="standin")[1]
        doc = json.loads(raw)
        back = doc["registrations"][0]
        card = json.loads(transport.request("GET", next(e for e in reg["services"] if e["name"] == "A2A")["endpoint"],
                                            sender="standin")[1])
        self.a2a = card["url"]
        self.listing = {"kind": 0, "uri": entry["endpoint"], "contentHash": entry["contentHash"]}
        self.seller_wallet = self.chain.call(self.registry, REGISTRY["getAgentWallet"], aid).lower()
        return {"signerIsOwner": entry["signer"].lower() == owner, "recovered": recovered.lower() == owner,
                "hash": "0x" + keccak(raw).hex() == entry["contentHash"],
                "backlink": back["agentRegistry"] == f"eip155:{self.env['chainId']}:{checksum(self.registry)}"
                and back["agentId"] == aid, "doc": doc}

    def offer(self, price: int, expires_in: int = 60) -> dict:
        terms = {"nespChainId": self.env["chainId"], "nesp": self.nesp.lower(), "token": ZERO_ADDR, "price": price,
                 "dueSec": 3600, "revSec": 3600, "disSec": 600, "client": self.wallet, "contractor": self.seller_wallet,
                 "clientAgent": self.agent, "contractorAgent": self.seller_agent}
        return P.build_offer(frm=self.agent, listing=self.listing, terms=terms, expires_at=int(time.time()) + expires_in,
                             deal_key=self.owner_key)

    def accept(self, offer: dict) -> dict:
        m = P.parse(offer)
        return {"type": "ravenport.accept", "id": P.rand32(), "replyTo": m["id"], "from": P.agent_json(self.agent),
                "dealSig": P.sign("RavenportDeal", P.SHORT_DOMAIN, P.deal_values(m), self.owner_key)}

    def chain_auth_digest(self, offer: dict, nonce: str) -> bytes:
        m = P.parse(offer)
        v = P.auth_values(P.ROLE_CONTRACTOR, m["terms"]["contractorAgent"], m["terms"], m["listing"], nonce)
        return self.chain.call(self.proxy, RAVENPORT["authDigest"], tuple(v[f["name"]] for f in P.struct_fields("AgentOrderAuth")))

    def place(self, offer: dict, seller_auth: dict | None, amount: int, with_client_agent: bool = True):
        m = P.parse(offer)
        t, li = m["terms"], m["listing"]
        empty = (ZERO_ADDR, 0, bytes(32), b"")
        client_slot = empty
        if with_client_agent:
            nonce = P.rand32()
            sig = P.sign("AgentOrderAuth", P.auth_domain(self.env["chainId"], self.proxy),
                         P.auth_values(P.ROLE_CLIENT, self.agent, t, li, nonce), self.owner_key)
            client_slot = (P.registry_address(self.agent), self.agent["agentId"], P.b32(nonce), P.b32(sig))
        ka = t["contractorAgent"]
        seller_slot = empty if seller_auth is None else (
            P.registry_address(ka), ka["agentId"], P.b32(seller_auth["nonce"]), P.b32(seller_auth["signature"]))
        data = RAVENPORT["placeOrder"].calldata((t["contractor"], t["token"], t["dueSec"], t["revSec"], t["disSec"]),
                                                client_slot, seller_slot, (li["kind"], li["uri"], P.b32(li["contentHash"])),
                                                amount)
        rc = self.chain.send(self.wallet_key, self.proxy, data, value=amount)
        oid = next(int(x["topics"][1], 16) for x in rc["logs"] if x["topics"][0] == ORDER_PLACED.topic)
        return oid, rc["transactionHash"]

    def placed(self, offer_id: str, oid: int, tx: str):
        return self.send({"type": "ravenport.placed", "id": P.rand32(), "replyTo": offer_id,
                          "from": P.agent_json(self.agent), "orderId": str(oid), "txHash": tx})

    def nesp_tx(self, fn: str, *args, value: int = 0):
        return self.chain.send(self.wallet_key, self.nesp, self.nesp_abi.fns[fn].calldata(*args), value=value)

    def order_state(self, oid: int) -> int:
        out = self.chain.call(self.nesp, self.nesp_abi.fns["getOrder"], oid)
        return out[self.nesp_abi.fns["getOrder"].out_names.index("state")]


def sig_ok(chain, signer, dig, sig) -> bool:
    return P.check_signature(chain, signer, dig, sig) is None


def deal_digest(offer: dict) -> bytes:
    return P.digest("RavenportDeal", P.SHORT_DOMAIN, P.deal_values(P.parse(offer)))


def snapshot(b: StandInBuyer) -> str:
    s = b.state(b.seller)
    return json.dumps({"offers": s["offers"], "deals": s["deals"], "orders": s["orders"]}, sort_keys=True)


def run(b: StandInBuyer) -> None:
    S = b.seller
    seller_owner = Account.from_key(b.env["parties"]["seller"]["ownerKey"]).address.lower()

    # listing
    d = b.discover_seller()
    ok(d["signerIsOwner"] and d["recovered"], "listing entry: signer is ownerOf(agent) and the RavenportListing signature recovers to it", d)
    ok(d["hash"], "listing entry: keccak(document bytes) == contentHash")
    ok(d["backlink"], "listing document points back to the agent (checksummed agentRegistry, integer agentId)")
    ok(d["doc"]["settlement"]["dueSec"] == 3600 and d["doc"]["price"] == str(PRICE), "listing carries the fixed price and settlement")

    # offer at price -> accept
    o1 = b.offer(PRICE)
    r, _ = b.send(o1)
    ok(r and r["type"] == "ravenport.accept" and r["replyTo"] == o1["id"], "offer at listing price is accepted")
    ok(sig_ok(b.chain, seller_owner, deal_digest(o1), r["dealSig"]), "accept dealSig is the seller owner's signature on the same RavenportDeal")
    local = P.digest("AgentOrderAuth", P.auth_domain(b.env["chainId"], b.proxy),
                     P.auth_values(1, b.seller_agent, P.parse(o1)["terms"], b.listing, r["auth"]["nonce"]))
    onchain = b.chain_auth_digest(o1, r["auth"]["nonce"])
    ok(local == onchain, "seller auth digest equals the chain's authDigest", f"{local.hex()} {onchain.hex()}")
    ok(sig_ok(b.chain, seller_owner, onchain, r["auth"]["signature"]), "accept auth is the owner's signature over authDigest")
    deal1 = (o1, r["auth"])
    ox = b.offer(PRICE)
    ox["x-note"], ox["terms"]["x-terms"], ox["listing"]["x-listing"] = "hi", 1, None
    r, _ = b.send(ox)
    ok(r and r["type"] == "ravenport.accept", "unknown fields are ignored (negotiation §3.1, §8)")

    # low offer -> counter
    o2 = b.offer(PRICE // 2)
    c2, _ = b.send(o2)
    ok(c2 and c2["type"] == "ravenport.offer" and c2["replyTo"] == o2["id"] and c2["terms"]["price"] == str(PRICE),
       "offer below minPrice gets a counter-offer at the listing price")
    ok(sig_ok(b.chain, seller_owner, deal_digest(c2), c2["dealSig"]) and
       sig_ok(b.chain, seller_owner, b.chain_auth_digest(c2, c2["auth"]["nonce"]), c2["auth"]["signature"]),
       "counter-offer carries a valid dealSig and a valid auth")

    # tampered, replayed and expired messages change nothing
    before = snapshot(b)
    t = b.offer(PRICE // 2)
    t["terms"]["price"] = str(PRICE)
    r, res = b.send(t)
    s = b.state(S)
    ok(r is None and snapshot(b) == before, "tampered offer: no Ravenport answer, no state change")
    ok(s["log"][-1]["verdict"] == "not received" and "dealSig" in s["log"][-1]["reason"],
       "tampered offer is logged as not received, with the reason", s["log"][-1])
    r, _ = b.send(o1)
    ok(r is None and snapshot(b) == before, "replayed offer id: no answer, no state change")
    r, _ = b.send(b.offer(PRICE, expires_in=-5))
    ok(r is None and snapshot(b) == before and "expired" in b.state(S)["log"][-1]["reason"],
       "expired offer: not received, no state change")
    bad_acc = b.accept(c2)
    bad_acc["dealSig"] = b.accept(o1)["dealSig"]
    r, _ = b.send(bad_acc)
    ok(r is None and snapshot(b) == before, "accept with a dealSig over another offer: not received")

    # accept that arrives after the counter expired
    ok(b.ctl(S, "policy", {"minPrice": str(PRICE), "counterPrice": str(PRICE), "counterExpiresIn": 1})["ok"], "policy op")
    c3, _ = b.send(b.offer(PRICE // 2))
    time.sleep(2.2)
    n_deals = len(b.state(S)["deals"])
    r, _ = b.send(b.accept(c3))
    s = b.state(S)
    ok(r is None and len(s["deals"]) == n_deals and next(x for x in s["offers"] if x["id"] == c3["id"])["state"] == "expired",
       "accept after the counter expired: not received, no deal")
    b.ctl(S, "policy", {"minPrice": str(PRICE), "counterPrice": str(PRICE)})

    # buyer declines a counter; a later accept of it is not received
    c4, _ = b.send(b.offer(PRICE // 3))
    b.send({"type": "ravenport.decline", "id": P.rand32(), "replyTo": c4["id"], "from": P.agent_json(b.agent)})
    r, _ = b.send(b.accept(c4))
    s = b.state(S)
    ok(next(x for x in s["offers"] if x["id"] == c4["id"])["state"] == "declined" and c4["id"] not in [x["offerId"] for x in s["deals"]],
       "declined counter stays declined; accepting it later makes no deal")

    # policy without counterPrice declines
    b.ctl(S, "policy", {"minPrice": str(PRICE)})
    r, _ = b.send(b.offer(PRICE // 2))
    ok(r and r["type"] == "ravenport.decline", "with no counterPrice, a low offer is declined")
    b.ctl(S, "policy", {"minPrice": str(PRICE), "counterPrice": str(PRICE)})

    # a new buyer offer supersedes the buyer's older one; the seller's new counter supersedes its older one
    c5, _ = b.send(b.offer(PRICE // 2))
    c6, _ = b.send(b.offer(PRICE // 4))
    s = b.state(S)
    ok(next(x for x in s["offers"] if x["id"] == c5["id"])["state"] == "superseded", "a newer counter supersedes the older one")
    r, _ = b.send(b.accept(c5))
    ok(r is None and c5["id"] not in [x["offerId"] for x in b.state(S)["deals"]], "accepting a superseded counter makes no deal")
    r, _ = b.send(b.accept(c6))
    ok(c6["id"] in [x["offerId"] for x in b.state(S)["deals"]], "accepting the live counter makes a deal")

    # order for deal 1, placed through the real proxy -> seller accepts after its check
    oid1, tx1 = b.place(deal1[0], deal1[1], PRICE)
    r, res = b.placed(deal1[0]["id"], oid1, tx1)
    rec = next(x for x in b.state(S)["orders"] if x["orderId"] == str(oid1))
    ok(rec["status"] == "accepted" and b.order_state(oid1) == 1, "matching order: check passes, acceptOrder runs (NESP Executing)",
       rec)

    # mismatched orders
    o7 = b.offer(PRICE)
    r7, _ = b.send(o7)
    oid7, tx7 = b.place(o7, r7["auth"], PRICE - 1)
    b.placed(o7["id"], oid7, tx7)
    out = b.ctl(S, "check", {"orderId": str(oid7)})
    ok(out["ok"] and not out["accepted"] and "escrow" in out["reasons"][0], "order with escrow below the price is not accepted", out)
    o8 = b.offer(PRICE)
    r8, _ = b.send(o8)
    oid8, tx8 = b.place(o8, r8["auth"], PRICE, with_client_agent=False)
    b.placed(o8["id"], oid8, tx8)
    out = b.ctl(S, "check", {"orderId": str(oid8)})
    ok(not out["accepted"] and any("client agent slot" in x for x in out["reasons"]), "order without the agreed client agent is refused", out)

    # order placed with the auth from a counter the buyer never accepted (o8's deal has identical terms and is unused)
    o9 = b.offer(PRICE // 2)
    c9, _ = b.send(o9)
    oid9, tx9 = b.place(c9, c9["auth"], PRICE)
    r, _ = b.placed(c9["id"], oid9, tx9)
    out = b.ctl(S, "check", {"orderId": str(oid9)})
    ok(not out["accepted"] and "not a deal" in out["reasons"][0] and b.order_state(oid9) == 0,
       "order using the auth of a never-accepted counter is refused", out)

    # an order created on NESP directly, not through Ravenport
    rc = b.nesp_tx("createAndDeposit", ZERO_ADDR, b.seller_wallet, 3600, 3600, 600, ZERO_ADDR, 0, PRICE, value=PRICE)
    direct = int(rc["logs"][0]["topics"][1], 16)
    out = b.ctl(S, "check", {"orderId": str(direct)})
    ok(not out["accepted"] and "official Ravenport proxy" in out["reasons"][0], "order not placed through Ravenport is refused", out)
    out = b.ctl(S, "check", {"orderId": str(direct + 50)})
    ok(not out["accepted"] and str(direct + 50) not in [x["orderId"] for x in b.state(S)["orders"]],
       "a check on an order NESP has not created yet records no verdict", out)

    # escrow topped up later: scan picks the waiting order up and accepts it
    b.nesp_tx("depositEscrow", oid7, 1, value=1)
    out = b.ctl(S, "scan")
    got = {x["orderId"]: x["accepted"] for x in out["orders"]}
    ok(got.get(str(oid7)) is True and str(oid1) not in got and str(oid8) not in got, "scan re-checks the waiting order and accepts it", out)

    # deliver, approve, withdraw
    ok(b.ctl(S, "deliver", {"orderId": str(oid1)})["state"] == "Reviewing", "deliver: markReady on NESP")
    b.nesp_tx("approveReceipt", oid1)
    w = b.ctl(S, "withdraw", {"token": ZERO_ADDR})
    ok(b.order_state(oid1) == 4 and w["amount"] == str(PRICE), "buyer approves; seller withdraws the price", w)

    # bidder: bid on the stand-in buyer's demand, learn of the order from chain events
    B = b.bidder
    bid = b.ctl(B, "bid", {"agent": P.agent_json(b.agent), "price": str(2 * PRICE), "expiresIn": 60})
    ok(bid["ok"] and bid["reply"]["type"] == "ravenport.accept" and "auth" not in bid["offer"]
       and bid["offer"]["from"] is None and bid["offer"]["terms"]["contractorAgent"] is None,
       "bidder: offer on the demand without agent or auth gets accepted", bid)
    bs = b.state(B)
    ok(bs["deals"] and bs["deals"][0]["offerId"] == bid["offer"]["id"], "bidder records the deal")
    oidb, _ = b.place(bid["offer"], None, 2 * PRICE)
    out = b.ctl(B, "scan")
    ok(out["orders"] and out["orders"][0]["orderId"] == str(oidb) and out["orders"][0]["accepted"] and b.order_state(oidb) == 1,
       "bidder: scan finds the order from chain events and accepts it", out)

    # dispute, then forfeit after disSec
    ok(b.ctl(S, "dispute", {"orderId": str(oid7)})["state"] == "Disputing", "dispute: raiseDispute on NESP")
    b.chain.rpc("evm_increaseTime", 601)
    b.chain.rpc("evm_mine")
    b.nesp_tx("timeoutForfeit", oid7)
    ok(b.order_state(oid7) == 5, "forfeit after the dispute window (NESP Forfeited)")
    s = b.state(S)
    ok(all(c["detail"] is not None for x in s["orders"] for c in x["checks"]) and
       all("reasons" in x for x in s["log"] if x["kind"] == "check") and
       all("reason" in x for x in s["log"] if x.get("verdict") == "not received"),
       "state shows every check result and every not-received reason")
    for base, role in ((S, "seller"), (B, "bidder")):
        pathlib.Path(f"{ENV}.{role}-state.json").write_text(json.dumps(b.state(base), indent=1))


def main() -> None:
    os.chdir(PILOT)
    subprocess.run(["harness/devchain.sh", "8546", "8811,8812,8821", str(ENV)], check=True, stdout=subprocess.DEVNULL)
    env = json.loads(ENV.read_text())
    procs = []
    try:
        for role in ("seller", "bidder"):
            log = open(f"{ENV}.{role}.log", "w")
            procs.append(subprocess.Popen([sys.executable, "-m", "seller", "--env", str(ENV), "--role", role],
                                          stdout=log, stderr=subprocess.STDOUT))
        for base in (env["parties"]["seller"]["baseUrl"], env["parties"]["bidder"]["baseUrl"]):
            for _ in range(100):
                try:
                    if transport.request("GET", f"{base}/control/state", sender="standin", timeout=1)[0] == 200:
                        break
                except OSError:
                    time.sleep(0.1)
        run(StandInBuyer(env))
        print(f"{passed} checks passed")
    finally:
        for p in procs:
            p.terminate()
        pid = pathlib.Path(f"{ENV}.anvil.pid")
        if pid.exists():
            subprocess.run(["kill", pid.read_text().strip()])


if __name__ == "__main__":
    main()
