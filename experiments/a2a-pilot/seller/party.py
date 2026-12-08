"""The selling party, in two roles (control-api.md):

- seller: agent 1 with one service listing; answers offers on its A2A endpoint by policy.
- bidder: no agent; bids on a buyer's demand and learns of orders from chain events.

Both run the SPEC §6.3 / negotiation §5 self-check before acceptOrder. Every decision lands in `log`.
"""

import json
import threading
import time
import uuid

from eth_account import Account

import transport

from . import protocol as P
from .eth import ORDER_PLACED, RAVENPORT, REGISTRY, ZERO_ADDR, Abi, Chain, ChainError, checksum, keccak, word

MAX48 = 2**48 - 1
ORDER_STATES = ["Initialized", "Executing", "Reviewing", "Disputing", "Settled", "Forfeited", "Cancelled"]
OPS = {"seller": {"policy", "check", "scan", "deliver", "dispute", "withdraw"},
       "bidder": {"bid", "check", "scan", "deliver", "dispute", "withdraw"}}
# The fixed service listing of control-api.md
LISTING_PRICE = 1_000_000_000_000_000
SETTLEMENT = {"token": ZERO_ADDR, "dueSec": 3600, "revSec": 3600, "disSec": 600}


def chk(name: str, ok: bool, detail: str = "", waiting: bool = False) -> dict:
    return {"check": name, "ok": bool(ok), "detail": detail, **({"waiting": True} if waiting else {})}


def counterparty(terms: dict) -> tuple:
    """The buyer an offer is between, for negotiation §2 supersession: its agent, else its wallet."""
    ca = terms["clientAgent"]
    return ("agent", ca["agentRegistry"], ca["agentId"]) if ca else ("wallet", terms["client"])


def a2a_message(role: str, context_id: str, data: dict | None, text: str | None) -> dict:
    parts = [{"kind": "text", "text": text}] if text else []
    if data is not None:
        # A2A 0.3.0 marks a DataPart with kind; negotiation §6 names mediaType. Send both.
        parts.append({"kind": "data", "data": data, "mediaType": "application/json"})
    msg = {"kind": "message", "role": role, "messageId": str(uuid.uuid4()), "contextId": context_id, "parts": parts}
    if data is not None:
        msg["extensions"] = [P.SPEC_URI]
    return msg


def ravenport_part(message) -> dict | None:
    for part in (message or {}).get("parts") or []:
        if not isinstance(part, dict) or not isinstance(part.get("data"), dict):
            continue
        if part.get("kind") == "data" or part.get("mediaType") == "application/json":
            if str(part["data"].get("type", "")).startswith("ravenport."):
                return part["data"]
    return None


class Party:
    def __init__(self, env: dict, role: str):
        me = env["parties"][role]
        self.role, self.chain_id = role, env["chainId"]
        with open(env["nespAbi"]) as f:
            self.nesp_abi = Abi(json.load(f)["abi"])
        self.chain = Chain(env["rpcUrl"], self.chain_id, self.nesp_abi.errors)
        self.proxy = env["contracts"]["ravenport"].lower()
        self.nesp = self.chain.call(self.proxy, RAVENPORT["nesp"]).lower()
        self.defaults = {k: self.nesp_call(f"DEFAULT_{k[:3].upper()}_SEC") for k in ("dueSec", "revSec", "disSec")}
        self.wallet_key, self.owner_key = me["walletKey"], me["ownerKey"]
        self.wallet = Account.from_key(self.wallet_key).address.lower()
        self.base, self.port = me["baseUrl"], me["port"]
        registry = env["contracts"]["identityRegistry"].lower()
        self.agent = None if me["agentId"] is None else {
            "agentRegistry": f"eip155:{self.chain_id}:{registry}", "agentId": int(me["agentId"])}
        self.lock = threading.RLock()
        self.offers: dict[str, dict] = {}  # id -> {dir, msg, m, state, at}; state: valid|accepted|declined|superseded
        self.deals: dict[str, dict] = {}   # offer id -> deal
        self.auths: dict[str, str] = {}    # auth nonce -> id of the offer whose terms it signs
        self.orders: dict[int, dict] = {}  # order id -> last judgment
        self.log: list[dict] = []
        self.policy = {"minPrice": LISTING_PRICE, "counterPrice": LISTING_PRICE, "counterExpiresIn": 60}
        if self.agent:
            self._publish()

    # ---------- helpers

    def now(self) -> int:
        return int(time.time())

    def note(self, kind: str, **fields) -> None:
        self.log.append({"t": self.now(), "kind": kind, **{k: v for k, v in fields.items() if v is not None}})

    def nesp_call(self, fn: str, *args):
        return self.chain.call(self.nesp, self.nesp_abi.fns[fn], *args)

    def nesp_tx(self, fn: str, *args) -> dict:
        return self.chain.send(self.wallet_key, self.nesp, self.nesp_abi.fns[fn].calldata(*args))

    def nesp_order(self, oid: int) -> dict:
        raw = self.nesp_call("getOrder", oid)
        return {k: v.lower() if isinstance(v, str) else v for k, v in zip(self.nesp_abi.fns["getOrder"].out_names, raw)}

    def state_of(self, rec: dict) -> str:
        if rec["state"] == "valid" and self.now() > rec["m"]["expiresAt"]:
            return "expired"
        return rec["state"]

    def deal_key(self) -> str:
        """negotiation §4: an agent side signs with the agent's owner, an agentless side with its wallet."""
        return self.owner_key if self.agent else self.wallet_key

    def client_signer(self, terms: dict) -> str:
        ca = terms["clientAgent"]
        if ca is None:
            return terms["client"]
        try:
            return self.chain.call(P.registry_address(ca), REGISTRY["ownerOf"], ca["agentId"]).lower()
        except ChainError as e:
            raise P.Bad(f"cannot read ownerOf for the client agent: {e}")

    def require_deal_sig(self, signer: str, offer: dict, sig: str) -> None:
        why = P.check_signature(self.chain, signer, P.digest("RavenportDeal", P.SHORT_DOMAIN, P.deal_values(offer)), sig)
        if why:
            raise P.Bad(f"dealSig invalid: {why}")

    def make_auth(self, offer: dict, nonce: str) -> dict:
        values = P.auth_values(P.ROLE_CONTRACTOR, self.agent, offer["terms"], offer["listing"], nonce)
        sig = P.sign("AgentOrderAuth", P.auth_domain(self.chain_id, self.proxy), values, self.owner_key)
        self.auths[nonce] = offer["id"]
        return {"nonce": nonce, "signature": sig}

    # ---------- publishing (role seller)

    def _publish(self) -> None:
        reg_8004 = f"eip155:{self.chain_id}:{checksum(P.registry_address(self.agent))}"  # control-api: checksummed
        uri = f"{self.base}/listing/service.json"
        doc = {
            "registrations": [{"agentRegistry": reg_8004, "agentId": self.agent["agentId"]}],
            "name": "Pilot translation",
            "description": "Translates a short text into the requested language.",
            "inputs": {"type": "object", "required": ["text", "to"],
                       "properties": {"text": {"type": "string"}, "to": {"type": "string"}}},
            "outputs": {"type": "object", "required": ["text"], "properties": {"text": {"type": "string"}}},
            "price": str(LISTING_PRICE),
            "settlement": {"nesp": f"eip155:{self.chain_id}:{checksum(self.nesp)}", **SETTLEMENT},
        }
        self.listing_bytes = (json.dumps(doc, indent=2) + "\n").encode()
        self.listing = {"kind": P.KIND_SERVICE, "uri": uri, "contentHash": "0x" + keccak(self.listing_bytes).hex()}
        owner = Account.from_key(self.owner_key).address
        onchain = self.chain.call(P.registry_address(self.agent), REGISTRY["ownerOf"], self.agent["agentId"])
        if onchain.lower() != owner.lower():
            self.note("startup", warning=f"ownerKey is {owner} but ownerOf(agent) is {onchain}")
        sig = P.sign("RavenportListing", P.SHORT_DOMAIN,
                     P.listing_values(P.KIND_SERVICE, self.agent, uri, self.listing["contentHash"]), self.owner_key)
        card_url = f"{self.base}/.well-known/agent-card.json"
        self.registration = {
            "type": P.REGISTRATION_TYPE,
            "name": "Pilot seller",
            "description": "Sells translations through Ravenport.",
            "services": [
                {"name": "A2A", "endpoint": card_url, "version": "0.3.0"},
                {"name": "Ravenport", "endpoint": uri, "version": "1", "contentHash": self.listing["contentHash"],
                 "signer": owner, "signature": sig},
            ],
            "active": True,
            "registrations": [{"agentId": self.agent["agentId"], "agentRegistry": reg_8004}],
        }
        self.card = {
            "protocolVersion": "0.3.0", "name": "Pilot seller", "description": "Ravenport seller agent",
            "url": f"{self.base}/a2a", "preferredTransport": "JSONRPC", "version": "1",
            "capabilities": {"extensions": [{"uri": P.SPEC_URI, "description": "Ravenport negotiation messages",
                                             "required": False}]},
            "defaultInputModes": ["application/json", "text/plain"],
            "defaultOutputModes": ["application/json", "text/plain"],
            "skills": [{"id": "translate", "name": "Translate", "description": doc["description"], "tags": ["ravenport"]}],
        }
        self.static = {
            "/registration.json": json.dumps(self.registration, indent=2).encode(),
            "/.well-known/agent-card.json": json.dumps(self.card, indent=2).encode(),
            "/listing/service.json": self.listing_bytes,
        }

    # ---------- HTTP

    def handle(self, method: str, path: str, body: bytes):
        path = path.split("?")[0]
        if path.startswith("/control/"):
            return self._control(method, path[len("/control/"):], body)
        if self.agent and method == "GET" and path in self.static:
            return 200, "application/json", self.static[path]
        if self.agent and method == "POST" and path == "/a2a":
            return 200, "application/json", json.dumps(self.on_a2a(body)).encode()
        return 404, "application/json", b'{"error":"not found"}'

    def _control(self, method: str, op: str, body: bytes):
        if method == "GET" and op == "state":
            with self.lock:
                return 200, "application/json", json.dumps(self.state(), indent=1).encode()
        if method != "POST" or op not in OPS[self.role]:
            return 404, "application/json", json.dumps({"ok": False, "error": f"no op {op} for {self.role}"}).encode()
        args = None
        try:
            args = json.loads(body or b"{}")
            if op == "bid":  # takes the lock itself, so it is free while the buyer answers
                out = {"ok": True, **self.op_bid(args)}
            else:
                with self.lock:
                    out = {"ok": True, **getattr(self, "op_" + op)(args)}
        except Exception as e:
            out = {"ok": False, "error": f"{type(e).__name__}: {e}"}
        with self.lock:
            self.note("control", op=op, args=args, ok=out["ok"], error=out.get("error"))
        return 200, "application/json", json.dumps(out).encode()

    def on_a2a(self, body: bytes) -> dict:
        try:
            req = json.loads(body)
        except ValueError:
            return {"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "parse error"}}
        rid = req.get("id") if isinstance(req, dict) else None
        if not isinstance(req, dict) or req.get("method") != "message/send":
            return {"jsonrpc": "2.0", "id": rid, "error": {"code": -32601, "message": "only message/send"}}
        msg = (req.get("params") or {}).get("message")
        if not isinstance(msg, dict):
            return {"jsonrpc": "2.0", "id": rid, "error": {"code": -32602, "message": "params.message missing"}}
        ctx = msg.get("contextId") or str(uuid.uuid4())
        data = ravenport_part(msg)
        with self.lock:
            if data is None:
                self.note("message", via="request", verdict="ignored", reason="no Ravenport DataPart")
                out, text = None, "no Ravenport message found"
            else:
                out, text = self.receive(data, "request")
        return {"jsonrpc": "2.0", "id": rid, "result": a2a_message("agent", ctx, out, text)}

    # ---------- negotiation (negotiation §2, §3, §5)

    def receive(self, data: dict, via: str):
        """Return (message to answer with or None, text). A failed check means: not received, no state change."""
        handlers = {"ravenport.offer": self.on_offer, "ravenport.accept": self.on_accept,
                    "ravenport.decline": self.on_decline, "ravenport.placed": self.on_placed}
        try:
            m = P.parse(data)
            out, action = handlers[m["type"]](m, data)
        except (P.Bad, ChainError) as e:  # handlers read the chain before they change any state
            self.note("message", via=via, type=data.get("type"), id=data.get("id"), replyTo=data.get("replyTo"),
                      verdict="not received", reason=str(e))
            return None, f"not received: {e}"
        self.note("message", via=via, type=m["type"], id=m["id"], replyTo=m.get("replyTo"), verdict="received",
                  action=action, answer=out and {"type": out["type"], "id": out["id"]})
        return out, action

    def on_offer(self, m: dict, raw: dict):
        t = m["terms"]
        if m["id"] in self.offers:
            raise P.Bad(f"offer id {m['id']} was seen before")
        if P.sender_side(m) != "client":
            raise P.Bad("the offer comes from the contractor side, and this party only sells")
        if m["auth"] is not None:
            raise P.Bad("a buyer's message must not carry auth (negotiation §3.6)")
        if (t["nespChainId"], t["nesp"]) != (self.chain_id, self.nesp):
            raise P.Bad("terms.nesp is not the NESP the official Ravenport proxy is bound to (negotiation §3.2)")
        self.require_deal_sig(self.client_signer(t), m, m["dealSig"])
        if self.now() > m["expiresAt"]:
            raise P.Bad(f"the offer expired at {m['expiresAt']}")
        self.supersede("received", m)
        rec = self.offers[m["id"]] = {"dir": "received", "msg": raw, "m": m, "state": "valid", "at": self.now()}
        if self.role == "bidder":
            return None, "stored; the bidder has no policy for offers it receives"
        return self.decide(rec)

    def supersede(self, direction: str, m: dict) -> None:
        """negotiation §2: a sender's new offer on a listing to the same counterparty replaces its valid ones."""
        key = (counterparty(m["terms"]), m["listing"]["kind"], m["listing"]["uri"])
        for rec in self.offers.values():
            o = rec["m"]
            if rec["dir"] == direction and self.state_of(rec) == "valid" and \
                    (counterparty(o["terms"]), o["listing"]["kind"], o["listing"]["uri"]) == key:
                rec["state"] = "superseded"
                rec["supersededBy"] = m["id"]

    def decide(self, rec: dict):
        m, t = rec["m"], rec["m"]["terms"]
        problems = []
        if m["listing"] != self.listing:
            problems.append("the listing is not this seller's current service listing")
        if t["contractorAgent"] != self.agent:
            problems.append("contractorAgent is not this seller's agent")
        if t["contractor"] != self.wallet:
            problems.append(f"contractor {t['contractor']} is not this seller's wallet")
        for k, v in SETTLEMENT.items():
            if t[k] != v:
                problems.append(f"terms.{k} {t[k]} differs from the listing's {v}")
        if problems:
            return self.decline(rec, "; ".join(problems))
        if t["price"] >= self.policy["minPrice"]:
            return self.accept(rec)
        if self.policy["counterPrice"] is not None:
            return self.counter(rec)
        return self.decline(rec, f"price {t['price']} is below {self.policy['minPrice']}")

    def accept(self, rec: dict):
        m = rec["m"]
        msg = {"type": "ravenport.accept", "id": P.rand32(), "replyTo": rec["msg"]["id"], "from": P.agent_json(self.agent),
               "dealSig": P.sign("RavenportDeal", P.SHORT_DOMAIN, P.deal_values(m), self.deal_key())}
        if self.agent:
            msg["auth"] = self.make_auth(m, P.rand32())
        rec["state"] = "accepted"
        self.add_deal(m, seller_sig=msg["dealSig"], buyer_sig=m["dealSig"], nonce=msg.get("auth", {}).get("nonce"))
        return msg, f"accepted offer {m['id']} at {m['terms']['price']}"

    def counter(self, rec: dict):
        m = rec["m"]
        offer = self.send_offer(listing=m["listing"], terms={**m["terms"], "price": self.policy["counterPrice"]},
                                expires_in=self.policy["counterExpiresIn"], reply_to=rec["msg"]["id"], task_hash=m["taskHash"])
        return offer, f"countered offer {m['id']} at {self.policy['counterPrice']} (below minPrice {self.policy['minPrice']})"

    def decline(self, rec: dict, reason: str):
        rec["state"] = "declined"
        msg = {"type": "ravenport.decline", "id": P.rand32(), "replyTo": rec["msg"]["id"],
               "from": P.agent_json(self.agent), "reason": reason}
        return msg, f"declined offer {rec['m']['id']}: {reason}"

    def send_offer(self, *, listing, terms, expires_in, reply_to=None, task_hash=None) -> dict:
        """Build, sign and record an offer this party sends (a counter, or a bid)."""
        nonce = P.rand32()
        offer = P.build_offer(frm=self.agent, listing=listing, terms=terms, expires_at=self.now() + expires_in,
                              deal_key=self.deal_key(), reply_to=reply_to, task_hash=task_hash,
                              auth=(lambda o: self.make_auth(o, nonce)) if self.agent else None)
        m = P.parse(offer)
        self.supersede("sent", m)
        self.offers[m["id"]] = {"dir": "sent", "msg": offer, "m": m, "state": "valid", "at": self.now()}
        return offer

    def add_deal(self, offer: dict, *, seller_sig: str, buyer_sig: str, nonce: str | None) -> None:
        self.deals[offer["id"]] = {"offerId": offer["id"], "price": str(offer["terms"]["price"]), "authNonce": nonce,
                                   "sellerDealSig": seller_sig, "buyerDealSig": buyer_sig, "orderId": None,
                                   "at": self.now()}

    def sent_offer(self, m: dict) -> dict:
        rec = self.offers.get(m["replyTo"])
        if rec is None or rec["dir"] != "sent":
            raise P.Bad(f"replyTo {m['replyTo']} is not an offer this party sent")
        st = self.state_of(rec)
        if st != "valid":
            raise P.Bad(f"offer {m['replyTo']} is {st}; only a valid offer can be answered (negotiation §2)")
        if m["from"] != rec["m"]["terms"]["clientAgent"]:
            raise P.Bad("the message does not come from the offer's counterparty agent")
        return rec

    def on_accept(self, m: dict, raw: dict):
        rec = self.sent_offer(m)
        o = rec["m"]
        if m["auth"] is not None:
            raise P.Bad("a buyer's message must not carry auth (negotiation §3.6)")
        self.require_deal_sig(self.client_signer(o["terms"]), o, m["dealSig"])
        rec["state"] = "accepted"
        self.add_deal(o, seller_sig=o["dealSig"], buyer_sig=m["dealSig"], nonce=o["auth"] and o["auth"]["nonce"])
        return None, f"deal made: the buyer accepted offer {o['id']} at {o['terms']['price']}"

    def on_decline(self, m: dict, raw: dict):
        rec = self.sent_offer(m)
        rec["state"] = "declined"
        return None, f"the buyer declined offer {rec['m']['id']}: {m['reason']}"

    def on_placed(self, m: dict, raw: dict):
        r = self.check(m["orderId"])
        verdict = "accepted" if r["accepted"] else "did not accept"
        return None, f"{verdict} order {m['orderId']}: " + "; ".join(r["reasons"])

    # ---------- pre-accept self-check (SPEC §6.3, negotiation §5)

    def find_placement(self, oid: int):
        """SPEC §7.3: OrderPlaced from the official proxy plus OrderCreatedFor(creator = proxy) in the same tx."""
        created_ev, for_ev = self.nesp_abi.events["OrderCreated"], self.nesp_abi.events["OrderCreatedFor"]
        for log in self.chain.logs(self.proxy, [ORDER_PLACED.topic, word(oid)]):
            ev = ORDER_PLACED.decode(log)
            if ev["nesp"] != self.nesp:
                continue
            logs = [x for x in self.chain.receipt(log["transactionHash"])["logs"]
                    if x["address"].lower() == self.nesp and len(x["topics"]) > 1 and x["topics"][1] == word(oid)]
            has_for = any(x["topics"][0] == for_ev.topic and x["topics"][2] == word(self.proxy) for x in logs)
            created = next((created_ev.decode(x) for x in logs if x["topics"][0] == created_ev.topic), None)
            if has_for and created:
                return ev, created, log["transactionHash"]
        return None

    def contractor_nonce(self, tx_hash: str) -> str | None:
        """The seller slot's auth nonce, read from placeOrder calldata (OrderPlaced does not carry it)."""
        tx = self.chain.rpc("eth_getTransactionByHash", tx_hash)
        data, fn = bytes.fromhex(tx["input"][2:]), RAVENPORT["placeOrder"]
        if (tx.get("to") or "").lower() != self.proxy or data[:4] != fn.selector:
            return None
        return "0x" + fn.decode_input(data)[2][2].hex()

    def match_deal(self, oid: int, ev: dict, created: dict, order: dict, tx_hash: str):
        """Pick the deal this order claims to carry out and compare it field by field."""
        name = "the order corresponds to a deal (negotiation §3.6, §5)"
        if ev["contractorRegistry"] != ZERO_ADDR:
            nonce = self.contractor_nonce(tx_hash)
            if nonce is None:
                return None, [chk(name, False, "placeOrder was not called directly on the proxy; cannot read which seller auth it used")]
            offer_id = self.auths.get(nonce)
            if offer_id is None:
                return None, [chk(name, False, f"seller auth nonce {nonce} was not issued by this party")]
            if offer_id not in self.deals:
                st = self.state_of(self.offers[offer_id])
                return None, [chk(name, False, f"the seller auth used (nonce {nonce}) came with offer {offer_id}, which is {st}, not a deal")]
            candidates = [self.deals[offer_id]]
        else:
            candidates = list(self.deals.values())
            if not candidates:
                return None, [chk(name, False, "this party has no deals")]
        scored = sorted(((d, self.compare(d, ev, created, order, oid)) for d in candidates),
                        key=lambda dc: sum(not c["ok"] for c in dc[1]))
        deal, checks = scored[0]
        return deal, [chk(name, True, f"compared with the deal on offer {deal['offerId']}")] + checks

    def compare(self, deal: dict, ev: dict, created: dict, order: dict, oid: int) -> list[dict]:
        o = self.offers[deal["offerId"]]["m"]
        t, li = o["terms"], o["listing"]

        def slot(reg, aid):
            return None if reg == ZERO_ADDR else {"agentRegistry": f"eip155:{self.chain_id}:{reg}", "agentId": aid}

        def window(k):  # 0 in the terms means the NESP default (SPEC §2.2)
            return created[k] == t[k] or (t[k] == 0 and created[k] == self.defaults[k])

        cs, ks = slot(ev["clientRegistry"], ev["clientAgentId"]), slot(ev["contractorRegistry"], ev["contractorAgentId"])
        used = deal["orderId"] not in (None, str(oid))
        wins = lambda src: "/".join(str(src[k]) for k in ("dueSec", "revSec", "disSec"))
        return [
            chk("OrderPlaced.nesp is the deal's NESP", (ev["nesp"], self.chain_id) == (t["nesp"], t["nespChainId"]), ev["nesp"]),
            chk("client wallet in OrderPlaced and OrderCreated equals terms.client",
                ev["client"] == created["client"] == t["client"], f"{ev['client']} / {created['client']} vs {t['client']}"),
            chk("contractor wallet in OrderPlaced and OrderCreated equals terms.contractor",
                ev["contractor"] == created["contractor"] == t["contractor"], f"{ev['contractor']} vs {t['contractor']}"),
            chk("token equals terms.token", created["tokenAddr"] == t["token"], created["tokenAddr"]),
            chk("time windows equal the terms", all(window(k) for k in ("dueSec", "revSec", "disSec")),
                f"order {wins(created)} vs terms {wins(t)}"),
            chk("listing equals the deal's listing",
                (ev["listingKind"], ev["listingUri"], ev["listingHash"]) == (li["kind"], li["uri"], li["contentHash"]),
                f"{ev['listingKind']} {ev['listingUri']} {ev['listingHash']}"),
            chk("client agent slot equals terms.clientAgent", cs == t["clientAgent"], f"{json.dumps(cs)} vs {json.dumps(t['clientAgent'])}"),
            chk("contractor agent slot equals terms.contractorAgent", ks == t["contractorAgent"],
                f"{json.dumps(ks)} vs {json.dumps(t['contractorAgent'])}"),
            chk("NESP escrow equals the deal price", order["escrow"] == t["price"],
                f"escrow {order['escrow']} vs price {t['price']}", waiting=order["escrow"] < t["price"]),
            chk("the deal is not already carried out by another order", not used,
                f"order {deal['orderId']} already used it" if used else ""),
        ]

    def check(self, oid: int) -> dict:
        prior = self.orders.get(oid)
        if prior and prior["status"] == "accepted":
            return {"accepted": True, "reasons": [f"already accepted in {prior['acceptTx']}"]}
        if not 0 < oid < self.nesp_call("nextOrderId"):
            self.note("check", orderId=str(oid), status="unknown", reasons=["NESP has no such order yet"])
            return {"accepted": False, "reasons": [f"NESP has no order {oid} yet"]}
        checks, deal = [], None
        placed = self.find_placement(oid)
        checks.append(chk("placed through the official Ravenport proxy (SPEC §6.3, §7.3)", placed is not None,
                          "" if placed else "no OrderPlaced + OrderCreatedFor pair for this order"))
        if placed:
            ev, created, tx_hash = placed
            order = self.nesp_order(oid)
            deal, deal_checks = self.match_deal(oid, ev, created, order, tx_hash)
            checks += deal_checks
            checks.append(chk("the NESP order is Initialized", order["state"] == 0, ORDER_STATES[order["state"]]))
            latest = max(self.now(), self.chain.timestamp()) + order["dueSec"] + order["revSec"] + order["disSec"]
            checks.append(chk("now + dueSec + revSec + disSec <= 2^48-1 (SPEC §6.3)", latest <= MAX48, str(latest)))
        failed = [c for c in checks if not c["ok"]]
        rec = {"orderId": str(oid), "deal": deal and deal["offerId"], "checks": checks, "at": self.now()}
        if not failed:
            try:
                rec["acceptTx"] = self.nesp_tx("acceptOrder", oid)["transactionHash"]
                deal["orderId"] = str(oid)
            except ChainError as e:
                failed = [chk("acceptOrder succeeds", False, str(e))]
                checks += failed
        rec["status"] = ("accepted" if not failed else
                         "waiting" if len(failed) == 1 and failed[0].get("waiting") else "refused")
        self.orders[oid] = rec
        reasons = [f"{c['check']}: {c['detail']}" for c in failed] or \
                  [f"matches the deal on offer {deal['offerId']}; acceptOrder {rec['acceptTx']}"]
        self.note("check", orderId=str(oid), status=rec["status"], reasons=reasons)
        return {"accepted": rec["status"] == "accepted", "reasons": reasons}

    # ---------- control ops

    def op_policy(self, a: dict) -> dict:
        cp = a.get("counterPrice")
        self.policy = {"minPrice": int(a["minPrice"]), "counterPrice": None if cp is None else int(cp),
                       "counterExpiresIn": int(a.get("counterExpiresIn", 60))}
        return {"policy": self.policy_json()}

    def op_check(self, a: dict) -> dict:
        return self.check(int(a["orderId"]))

    def op_scan(self, a: dict) -> dict:
        """Orders NESP records for this wallet as contractor, not yet accepted or refused."""
        topic = self.nesp_abi.events["OrderCreated"].topic
        ids = sorted({int(x["topics"][1], 16) for x in self.chain.logs(self.nesp, [topic, None, None, word(self.wallet)])})
        out = []
        for oid in ids:
            if self.orders.get(oid, {}).get("status") in ("accepted", "refused"):
                continue
            out.append({"orderId": str(oid), **self.check(oid)})
        return {"orders": out}

    def op_deliver(self, a: dict) -> dict:
        oid = int(a["orderId"])
        h = self.nesp_tx("markReady", oid)["transactionHash"]
        return {"txHash": h, "state": ORDER_STATES[self.nesp_order(oid)["state"]]}

    def op_dispute(self, a: dict) -> dict:
        oid = int(a["orderId"])
        h = self.nesp_tx("raiseDispute", oid)["transactionHash"]
        return {"txHash": h, "state": ORDER_STATES[self.nesp_order(oid)["state"]]}

    def op_withdraw(self, a: dict) -> dict:
        token = a.get("token") or ZERO_ADDR
        if self.nesp_call("withdrawableOf", token, self.wallet) == 0:
            return {"amount": "0"}
        receipt = self.nesp_tx("withdraw", token)
        ev = self.nesp_abi.events["BalanceWithdrawn"]
        amount = sum(ev.decode(x)["amount"] for x in receipt["logs"] if x["topics"][0] == ev.topic)
        return {"amount": str(amount), "txHash": receipt["transactionHash"]}

    def op_bid(self, a: dict) -> dict:
        agent = {"agentRegistry": P.canonical_registry(a["agent"]["agentRegistry"]), "agentId": int(a["agent"]["agentId"])}
        found = self.discover(agent, P.KIND_DEMAND)
        s, doc = found["settlement"], found["doc"]
        if (s["nespChainId"], s["nesp"]) != (self.chain_id, self.nesp):
            raise P.Bad("the demand settles on a NESP other than the official Ravenport proxy's")
        if isinstance(doc.get("expiresAt"), int) and self.now() > doc["expiresAt"]:
            raise P.Bad(f"the demand expired at {doc['expiresAt']}")
        client = self.chain.call(P.registry_address(agent), REGISTRY["getAgentWallet"], agent["agentId"]).lower()
        if client == ZERO_ADDR:
            raise P.Bad("the buyer agent has no agentWallet, and this party cannot ask in natural language")
        terms = {"nespChainId": s["nespChainId"], "nesp": s["nesp"], "token": s["token"], "price": int(a["price"]),
                 "dueSec": s["dueSec"], "revSec": s["revSec"], "disSec": s["disSec"], "client": client,
                 "contractor": self.wallet, "clientAgent": agent, "contractorAgent": self.agent}
        with self.lock:
            offer = self.send_offer(listing=found["listing"], terms=terms, expires_in=int(a["expiresIn"]))
        body = {"jsonrpc": "2.0", "id": str(uuid.uuid4()), "method": "message/send",
                "params": {"message": a2a_message("user", str(uuid.uuid4()), offer, None)}}
        _, raw = transport.request("POST", found["a2a"], json.dumps(body).encode(), sender=self.role)
        try:
            reply = ravenport_part(json.loads(raw).get("result"))
        except (ValueError, AttributeError):
            reply = None
        with self.lock:
            if reply is not None:
                self.receive(reply, "reply")
            else:
                self.note("message", via="reply", verdict="ignored", reason="the answer carries no Ravenport message")
        return {"offer": offer, "reply": reply}

    # ---------- discovery (SPEC §3, §4.1, §6.3)

    def fetch(self, url: str) -> bytes:
        status, raw = transport.request("GET", url, sender=self.role)
        if status != 200:
            raise P.Bad(f"GET {url} returned {status}")
        return raw

    def discover(self, agent: dict, kind: int) -> dict:
        """Find and verify the agent's Ravenport listing of this kind, and its A2A endpoint."""
        if P.registry_chain(agent) != self.chain_id:
            raise P.Bad("the agent's registry is on another chain (SPEC §10 item 3)")
        reg = P.registry_address(agent)
        regfile = json.loads(self.fetch(self.chain.call(reg, REGISTRY["tokenURI"], agent["agentId"])))
        if regfile.get("type") != P.REGISTRATION_TYPE:
            raise P.Bad(f"registration file type is {regfile.get('type')!r}")
        owner = self.chain.call(reg, REGISTRY["ownerOf"], agent["agentId"]).lower()
        entries = [e for e in regfile.get("demands" if kind == P.KIND_DEMAND else "services") or []
                   if isinstance(e, dict) and e.get("name") == "Ravenport"]
        problems = []
        for e in entries:
            found = self.verify_entry(e, kind, agent, owner)
            if isinstance(found, dict):
                break
            problems.append(found)
        else:
            raise P.Bad("no verified Ravenport listing: " + ("; ".join(problems) or "none published"))
        card_url = next((e.get("endpoint") for e in regfile.get("services") or []
                         if isinstance(e, dict) and e.get("name") == "A2A"), None)
        if not card_url:
            raise P.Bad("the registration file names no A2A endpoint")
        return {**found, "a2a": json.loads(self.fetch(card_url))["url"]}

    def verify_entry(self, e: dict, kind: int, agent: dict, owner: str):
        """A listing entry: signer is the owner, RavenportListing signature valid, hash and backlink hold."""
        uri = e.get("endpoint")
        try:
            h, signer = P._hex32(e.get("contentHash"), "contentHash"), P._addr(e.get("signer"), "signer")
            sig = P._sig(e.get("signature"), "signature")
        except P.Bad as x:
            return f"{uri}: {x}"
        if signer != owner:
            return f"{uri}: signer {signer} is not the agent's owner {owner}"
        why = P.check_signature(self.chain, owner, P.digest("RavenportListing", P.SHORT_DOMAIN,
                                                             P.listing_values(kind, agent, uri, h)), sig)
        if why:
            return f"{uri}: entry signature invalid: {why}"
        raw = self.fetch(uri)
        if "0x" + keccak(raw).hex() != h:
            return f"{uri}: keccak of the document is not contentHash"
        doc = json.loads(raw)
        if not any(P.agent_matches(r, agent) for r in doc.get("registrations") or []):
            return f"{uri}: the document does not point back to the agent"
        st = doc.get("settlement") or {}
        m = P.NESP_REF.match(str(st.get("nesp")))
        if not m:
            return f"{uri}: settlement.nesp is malformed"
        settlement = {"nespChainId": int(m.group(1)), "nesp": m.group(2).lower(),
                      "token": P._addr(st.get("token"), "settlement.token"),
                      **{k: P._int(st.get(k), f"settlement.{k}", 48) for k in ("dueSec", "revSec", "disSec")}}
        return {"listing": {"kind": kind, "uri": uri, "contentHash": h}, "doc": doc, "settlement": settlement}

    # ---------- state view

    def policy_json(self) -> dict:
        return {k: (str(v) if k != "counterExpiresIn" and v is not None else v) for k, v in self.policy.items()}

    def state(self) -> dict:
        offers = [{"id": k, "dir": r["dir"], "replyTo": r["m"]["replyTo"], "counterparty": list(counterparty(r["m"]["terms"])),
                   "price": str(r["m"]["terms"]["price"]), "expiresAt": r["m"]["expiresAt"], "state": self.state_of(r),
                   **({"supersededBy": r["supersededBy"]} if "supersededBy" in r else {}), "message": r["msg"]}
                  for k, r in self.offers.items()]
        auths = []
        for nonce, offer_id in self.auths.items():
            used = self.chain.call(self.proxy, RAVENPORT["usedNonce"], P.registry_address(self.agent),
                                   self.agent["agentId"], P.b32(nonce))
            auths.append({"nonce": nonce, "offerId": offer_id, "usedOnChain": used})
        return {
            "role": self.role, "agent": P.agent_json(self.agent), "wallet": self.wallet, "nesp": self.nesp,
            "ravenport": self.proxy, **({"policy": self.policy_json(), "listing": self.listing} if self.agent else {}),
            "offers": offers, "deals": list(self.deals.values()), "auths": auths,
            "orders": [self.orders[k] for k in sorted(self.orders)], "log": self.log,
        }
