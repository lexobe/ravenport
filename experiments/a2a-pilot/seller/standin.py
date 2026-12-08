"""A stand-in buyer (role buyer, agent 0 owned by its own wallet), written from the spec for the seller's self-test.

It publishes the buyer's registration file, Agent Card and the `demand-eth` listing, answers bids on its A2A
endpoint from a small policy, and offers, accepts, declines, places, notifies and cancels when a test calls it.
It is deliberately thin: it keeps its state in memory and checks what it receives only as far as a test needs.
"""

import os
import re
import tempfile
import time
import uuid

from eth_abi import encode

import transport

from . import a2a, discovery
from .chain import ORDER_CREATED, ORDER_REGISTERED, Chain, selector, word
from .codec import (KIND_DEMAND, KIND_SERVICE, Accept, AgentRef, Decline, FormatError, NespRef, Offer, Registered,
                    Terms, hx, parse_message)
from .eip712 import REPLY_TO_ACCEPT, REPLY_TO_OFFER, address_of, deal_digest, decline_digest, sign
from .publish import A2A_PATH, make_listing, site

ETH = "0x" + "00" * 20


class Buyer:
    def __init__(self, env: dict):
        p = env["parties"]["buyer"]
        self.env, self.key = env, p["walletKey"]
        self.wallet = address_of(self.key)
        self.chain = Chain(env["rpcUrl"], env["chainId"], env["nespArtifact"])
        self.agent = AgentRef(env["chainId"], env["contracts"]["identityRegistry"].lower(), int(p["agentId"]))
        self.nesp = env["contracts"]["nesp"].lower()
        self.demand = make_listing(p["baseUrl"], self.agent, KIND_DEMAND, "demand-eth", "Wanted: a small ETH job.",
                                   3 * 10**15, NespRef(env["chainId"], self.nesp), ETH, (3600, 3600, 600),
                                   env["startTime"] + 86400)
        self.files = site(p["baseUrl"], self.agent, self.key, "pilot buyer (stand-in)", [self.demand])
        self.max_price, self.counter_price = self.demand.price, None
        self.offers: dict[str, dict] = {}   # id -> {offer, sentByMe, status, endpoint}
        self.accepts: dict[str, dict] = {}  # id -> {replyTo, verdict, decline}
        self.seen: set[str] = set()
        self.inbox: list[dict] = []
        self.cli_dir = tempfile.mkdtemp(prefix="standin-cli-", dir=os.path.dirname(p["stateDir"]))
        self.server = transport.serve(p["port"], self.handle)

    def close(self) -> None:
        self.server.shutdown()
        self.server.server_close()

    # ---------- signing ----------

    def signer(self, agent: AgentRef | None, wallet: str) -> str | None:
        return self.chain.signer_of(agent, wallet)

    def my_sig(self, digest: bytes) -> bytes:
        return sign(digest, self.key)  # the wallet owns agent 0, so it signs for either form

    def _contractor_ok(self, o: Offer, digest: bytes, sig: bytes) -> bool:
        s = self.signer(o.terms.contractor_agent, o.terms.contractor)
        return s is not None and self.chain.signature_valid(s, digest, sig)

    # ---------- A2A endpoint ----------

    def handle(self, method: str, path: str, body: bytes):
        if method == "GET" and path in self.files:
            return 200, "application/json", self.files[path]
        if method == "POST" and path == A2A_PATH:
            rid, msg = a2a.parse_request(body)
            replies = [r for r in (self.receive(m, None) for m in a2a.data_parts(msg)) if r]
            return 200, "application/json", a2a.response(rid, replies, msg.get("contextId"))
        return 404, "application/json", b"{}"

    def receive(self, raw: dict, endpoint: str | None) -> dict | None:
        """One message received in a request (endpoint None) or in a response; the reply, if any."""
        self.inbox.append(raw)
        try:
            m = parse_message(raw)
        except FormatError:
            return None
        if m.id in self.seen:
            prior = self.accepts.get(m.id)
            return prior["decline"] if prior and prior["verdict"] == "rejected" else None
        if isinstance(m, Offer):
            if not self._contractor_ok(m, deal_digest(m), m.deal_sig) or time.time() > m.expires_at:
                return None
            self.seen.add(m.id)
            self.offers[m.id] = {"offer": m, "sentByMe": False, "status": "valid", "endpoint": endpoint}
            if endpoint is not None:
                return None
            return self._answer_bid(m)
        if isinstance(m, Accept):
            self.seen.add(m.id)
            rec = self.offers.get(m.reply_to)
            ok = (rec and rec["sentByMe"] and rec["status"] == "valid" and time.time() <= rec["offer"].expires_at
                  and self._contractor_ok(rec["offer"], deal_digest(rec["offer"]), m.deal_sig))
            if ok:
                rec["status"] = "deal"
                self.accepts[m.id] = {"replyTo": m.reply_to, "verdict": "deal", "decline": None}
                return None
            d = Decline(hx(os.urandom(32)), m.id, self.agent, self.my_sig(decline_digest(m.id, REPLY_TO_ACCEPT)),
                        "accept not received").json()
            self.accepts[m.id] = {"replyTo": m.reply_to, "verdict": "rejected", "decline": d}
            return d
        if isinstance(m, Decline):
            rec = self.offers.get(m.reply_to)
            if rec and rec["sentByMe"] and self._contractor_ok(rec["offer"], decline_digest(m.reply_to, REPLY_TO_OFFER), m.sig):
                self.seen.add(m.id)
                if rec["status"] == "valid":
                    rec["status"] = "declined"
            return None
        return None

    def _answer_bid(self, o: Offer) -> dict | None:
        if o.terms.price <= self.max_price:
            self.offers[o.id]["status"] = "deal"
            return Accept(hx(os.urandom(32)), o.id, o.terms.client_agent, self.my_sig(deal_digest(o))).json()
        if self.counter_price is not None:
            c = self._signed(Offer(hx(os.urandom(32)), o.id, self.agent, o.listing,
                                   Terms(**{**o.terms.__dict__, "price": self.counter_price}), None, int(time.time()) + 60, b""))
            self.offers[c.id] = {"offer": c, "sentByMe": True, "status": "valid", "endpoint": None}
            return c.json()
        return Decline(hx(os.urandom(32)), o.id, o.terms.client_agent, self.my_sig(decline_digest(o.id, REPLY_TO_OFFER)),
                       "too expensive").json()

    def _signed(self, o: Offer) -> Offer:
        self.seen.add(o.id)
        return Offer(**{**o.__dict__, "deal_sig": self.my_sig(deal_digest(o))})

    # ---------- talking to the seller ----------

    def post(self, url: str, msgs: list[dict] | None = None, body: bytes | None = None) -> tuple[bytes, list[dict]]:
        """Send one request (or the exact bytes given) and return (request bytes, Ravenport messages answered)."""
        body = body if body is not None else a2a.request(msgs, str(uuid.uuid4()))
        status, raw = transport.request("POST", url, body, sender="buyer")
        res = a2a.parse_response(raw) if status == 200 else None
        return body, a2a.data_parts(res) if res else []

    def offer(self, seller: AgentRef, listing_uri: str, price: int, expires_in: int = 60, with_agent: bool = True,
              send: bool = True, task_hash: str | None = None, **term_overrides) -> dict:
        found, bad = discovery.listings(self.chain, seller, KIND_SERVICE, "buyer")
        lst = next(x for x in found if x.ref.uri == listing_uri)
        url = discovery.endpoint(self.chain, seller, "buyer")
        terms = Terms(lst.nesp, lst.token, price, lst.due, lst.rev, lst.dis, self.wallet,
                      self.chain.agent_wallet(seller), self.agent if with_agent else None, seller)
        if term_overrides:
            terms = Terms(**{**terms.__dict__, **term_overrides})
        o = self._signed(Offer(hx(os.urandom(32)), None, self.agent if with_agent else None, lst.ref, terms, task_hash,
                               int(time.time()) + expires_in, b""))
        self.offers[o.id] = {"offer": o, "sentByMe": True, "status": "valid", "endpoint": url}
        if not send:
            return {"offer": o.json(), "envelope": a2a.request([o.json()], str(uuid.uuid4())), "endpoint": url}
        body, replies = self.post(url, [o.json()])
        for r in replies:
            self.receive(r, url)
        return {"offer": o.json(), "body": body, "reply": replies[0] if replies else None,
                "deal": self.offers[o.id]["status"] == "deal" or any(r.get("type") == "ravenport.accept" and r.get("replyTo") == o.id for r in replies)}

    def mark_deal(self, offer_id: str) -> None:
        self.offers[offer_id]["status"] = "deal"

    def accept(self, offer_id: str, endpoint: str) -> dict:
        o = self.offers[offer_id]["offer"]
        acc = Accept(hx(os.urandom(32)), o.id, o.terms.client_agent, self.my_sig(deal_digest(o)))
        self.seen.add(acc.id)
        body, replies = self.post(endpoint, [acc.json()])
        declined = any(r.get("type") == "ravenport.decline" and r.get("replyTo") == acc.id for r in replies)
        if not declined:
            self.offers[offer_id]["status"] = "deal"
        return {"accept": acc.json(), "body": body, "reply": replies[0] if replies else None, "deal": not declined}

    def decline(self, offer_id: str, endpoint: str, bad_sig: bool = False, reply_type: int = REPLY_TO_OFFER) -> dict:
        """Decline an offer; `reply_type` REPLY_TO_ACCEPT signs as if declining an accept with that id."""
        o = self.offers[offer_id]["offer"]
        sig = self.my_sig(decline_digest(offer_id, reply_type))
        if bad_sig:
            sig = sig[:10] + bytes([sig[10] ^ 1]) + sig[11:]
        d = Decline(hx(os.urandom(32)), offer_id, o.terms.client_agent, sig, "no thanks")
        body, replies = self.post(endpoint, [d.json()])
        return {"decline": d.json(), "body": body, "reply": replies[0] if replies else None}

    # ---------- chain ----------

    def cli(self, *args: str) -> tuple[int, str]:
        code, out, err = transport.cli(self.env["cli"]["argv"] + list(args) + [
            "--rpc", self.env["rpcUrl"], "--ravenport", self.env["contracts"]["ravenport"], "--state-dir", self.cli_dir,
            "--wait", "30"], sender="buyer", cwd=self.env["cli"]["cwd"], env={"RAVENPORT_KEY": self.key})
        return code, out + err

    def create(self, offer_id: str, amount: int | None = None, windows: tuple | None = None) -> int:
        o = self.offers[offer_id]["offer"]
        t = o.terms
        due, rev, dis = windows or (t.due, t.rev, t.dis)
        intent = "i" + uuid.uuid4().hex[:12]
        code, out = self.cli("client", "create", "--intent", intent, "--contractor", t.contractor,
                             "--token", "eth" if t.token == ETH else t.token, "--amount", str(t.price if amount is None else amount),
                             "--due", str(due), "--rev", str(rev), "--dis", str(dis))
        assert code == 0, out
        return int(re.search(r"order (\d+) created", out).group(1))

    def register(self, offer_id: str, order_id: int, listing: dict | None = None) -> str:
        o = self.offers[offer_id]["offer"]
        lst = listing or o.listing.json()
        args = ["client", "register", "--order-id", str(order_id), "--listing-kind", ("service", "demand")[lst["kind"]],
                "--listing-uri", lst["uri"], "--listing-hash", lst["contentHash"]]
        if o.terms.client_agent:
            args += ["--agent", o.terms.client_agent.cli()]
        code, out = self.cli(*args)
        assert code == 0, out
        return self.registered_tx(order_id)

    def registered_tx(self, order_id: int) -> str:
        logs = self.chain.logs(self.env["contracts"]["ravenport"], [ORDER_REGISTERED, word(order_id), word(self.nesp)])
        return logs[0]["transactionHash"]

    def notify(self, offer_id: str, order_id: int, endpoint: str, tx_hash: str | None = None) -> list[dict]:
        r = Registered(hx(os.urandom(32)), offer_id, self.offers[offer_id]["offer"].terms.client_agent, order_id,
                       tx_hash or self.registered_tx(order_id))
        return self.post(endpoint, [r.json()])[1]

    def place(self, offer_id: str, endpoint: str | None, notify: bool = True, **kw) -> int:
        oid = self.create(offer_id, kw.get("amount"), kw.get("windows"))
        self.register(offer_id, oid, kw.get("listing"))
        if notify and endpoint:
            self.notify(offer_id, oid, endpoint)
        return oid

    def cancel(self, order_id: int) -> None:
        self.chain.send(self.key, self.nesp, self.chain.abi_calldata("cancelOrder", order_id))

    def top_up(self, order_id: int, amount: int, key: str) -> None:
        self.chain.send(key, self.nesp, self.chain.abi_calldata("depositEscrow", order_id, amount), value=amount)

    def create_with_fee(self, offer_id: str, fee_recipient: str, fee_bps: int) -> int:
        """SPEC §9 createAndDeposit with a fee; the CLI never sets one, so this is a plain transaction."""
        t = self.offers[offer_id]["offer"].terms
        data = selector("createAndDeposit(address,address,uint48,uint48,uint48,address,uint16,uint8,uint256)") + encode(
            ["address", "address", "uint48", "uint48", "uint48", "address", "uint16", "uint8", "uint256"],
            [t.token, t.contractor, t.due, t.rev, t.dis, fee_recipient, fee_bps, 0, t.price])
        r = self.chain.send(self.key, self.nesp, data, value=t.price)
        return next(int(lg["topics"][1], 16) for lg in r["logs"] if lg["topics"][0] == ORDER_CREATED)

