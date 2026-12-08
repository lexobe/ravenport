"""Offers, accepts and declines (negotiation §2, §4, §5) for a party that is always the contractor.

Every message this party receives comes from the client side of the offer it concerns, and every message it
sends speaks for the contractor side. That fixes who must have signed what:
  received offer      dealSig by the client's signer of its terms;
  received accept     dealSig by the client's signer of the offer it accepts (an offer this party sent);
  received decline    sig by the client's signer of the offer it declines, or of the offer this party's
                      accept answered;
  anything we sign    by the contractor's signer: the agent owner when terms.contractorAgent is set, else the wallet.
So `from` of every message received MUST be terms.clientAgent of the offer concerned (negotiation §3.1).
"""

import os
import time
import uuid
from dataclasses import dataclass, replace

import transport

from . import a2a, discovery
from .chain import Chain
from .codec import (KIND_DEMAND, Accept, AgentRef, Decline, FormatError, ListingRef, NespRef, Offer, Registered,
                    Terms, hx, message_id, parse_message)
from .eip712 import REPLY_TO_ACCEPT, REPLY_TO_OFFER, deal_digest, decline_digest, sign
from .publish import MyListing
from .store import Store, order_key


@dataclass(frozen=True)
class Me:
    role: str
    wallet: str
    wallet_key: str
    agent: AgentRef | None
    owner_key: str | None

    def key_for(self, agent_in_terms: AgentRef | None) -> str:
        return self.owner_key if agent_in_terms is not None and agent_in_terms == self.agent else self.wallet_key


@dataclass
class Policy:
    """control-api `policy`; every call replaces the whole policy, omitted fields take their defaults."""
    min_price: int | None = None
    on_low: str = "counter"
    counter_expires_in: int = 60
    crash: str | None = None


def now() -> int:
    """negotiation §2: expiry is judged by the receiver's local clock."""
    return int(time.time())


def new_id() -> str:
    return hx(os.urandom(32))


class Negotiation:
    def __init__(self, store: Store, chain: Chain, me: Me, listings: dict[str, MyListing], policy: Policy,
                 supported_nesp: str):
        self.store, self.chain, self.me, self.listings, self.policy = store, chain, me, listings, policy
        self.supported_nesp = supported_nesp

    # ---------- records ----------

    def offer(self, rec: dict) -> Offer:
        return parse_message(rec["msg"])

    def offer_state(self, rec: dict) -> str:
        """negotiation §2 table; superseded counts as expired."""
        s = rec["status"]
        if s == "superseded":
            return "expired"
        if s == "valid" and now() > rec["msg"]["expiresAt"]:
            return "expired"
        return s

    def _keep(self, msg: dict, sent_by_me: bool, **extra) -> dict:
        rec = {"type": msg["type"], "sentByMe": sent_by_me, "msg": msg, "t": time.time(), **extra}
        with self.store.lock:
            self.store.msgs[msg["id"]] = rec
            self.store.save()
        return rec

    def _keep_offer(self, o: Offer, sent_by_me: bool, endpoint: str | None, context_id: str | None,
                    supersede: bool = True) -> dict:
        """Store an offer; with `supersede`, it also replaces the sender's earlier offers (see _supersede). An
        offer this party builds before sending is stored with supersede False and supersedes once delivered."""
        with self.store.lock:
            if supersede:
                self._supersede(o, sent_by_me)
            return self._keep(o.json(), sent_by_me, status="valid", endpoint=endpoint, contextId=context_id,
                              acceptId=None, orderKey=None)

    def _supersede(self, o: Offer, sent_by_me: bool) -> None:
        """negotiation §2: a sent offer replaces the same sender's earlier unaccepted offers on the same listing
        (kind, uri and contentHash equal) to the same counterparty (the terms wallets, agent or not)."""
        wallets = (o.terms.client, o.terms.contractor)
        with self.store.lock:
            for rid, rec in self.store.msgs.items():
                if rid == o.id or rec["type"] != "ravenport.offer" or rec["sentByMe"] != sent_by_me \
                        or rec["status"] != "valid":
                    continue
                old = self.offer(rec)
                if old.listing == o.listing and (old.terms.client, old.terms.contractor) == wallets:
                    rec["status"] = "superseded"
                    self.store.log("offer-superseded", rid, f"by {o.id}")
            self.store.save()

    # ---------- signing ----------

    def _sign_offer(self, o: Offer) -> Offer:
        return replace(o, deal_sig=sign(deal_digest(o), self.me.key_for(o.terms.contractor_agent)))

    def make_accept(self, o: Offer) -> Accept:
        return Accept(new_id(), o.id, o.terms.contractor_agent,
                      sign(deal_digest(o), self.me.key_for(o.terms.contractor_agent)))

    def make_decline(self, reply_to: str, reply_type: int, o: Offer, reason: str | None) -> Decline:
        """negotiation §4: the decliner signs as it would sign the deal of the offer concerned, over replyTo and
        the type of the message declined (REPLY_TO_OFFER or REPLY_TO_ACCEPT)."""
        agent = o.terms.contractor_agent
        return Decline(new_id(), reply_to, agent, sign(decline_digest(reply_to, reply_type), self.me.key_for(agent)),
                       reason)

    def _client_signature_ok(self, o: Offer, digest: bytes, sig: bytes) -> str | None:
        if o.terms.nesp.chain_id != self.chain.chain_id:
            return f"terms.nesp is on chain {o.terms.nesp.chain_id}; signatures are verified on chain {self.chain.chain_id} only"
        signer = self.chain.signer_of(o.terms.client_agent, o.terms.client)
        if signer is None:
            return "the client agent has no owner"
        return None if self.chain.signature_valid(signer, digest, sig) else f"signature does not verify for {signer}"

    # ---------- receiving (negotiation §5) ----------

    def listing_nesp(self, ref: ListingRef) -> NespRef | None:
        """settlement.nesp of the listing document an offer names, as this party knows it: its own listing at that
        URI, or a listing it bid on (a bid copies the verified settlement.nesp into terms.nesp). None if neither."""
        mine = self.listings.get(ref.uri)
        if mine is not None and mine.ref.kind == ref.kind:
            return mine.nesp
        for rec in self.store.msgs.values():
            if rec["type"] == "ravenport.offer" and rec["sentByMe"] and (o := self.offer(rec)).listing == ref:
                return o.terms.nesp
        return None

    def offer_problem(self, o: Offer) -> str | None:
        """Why a received offer is treated as not received, or None. Checks run in the order of negotiation §5."""
        if o.sender != o.terms.client_agent:
            return "format: from is not terms.clientAgent (negotiation §3.1)"
        if (nesp := self.listing_nesp(o.listing)) is None:
            return ("format: terms.nesp cannot be checked: the listing is neither mine nor one I bid on "
                    "(negotiation §3.2)")
        if o.terms.nesp != nesp:
            return f"format: terms.nesp {o.terms.nesp} is not the listing's settlement.nesp {nesp} (negotiation §3.2)"
        if o.id in self.store.msgs:
            return "id already sent, or taken by a message that passed the checks"
        if (why := self._client_signature_ok(o, deal_digest(o), o.deal_sig)) is not None:
            return f"dealSig: {why}"
        if now() > o.expires_at:
            return f"expired at {o.expires_at}"
        return None

    def receive_offer(self, raw: dict, endpoint: str | None, context_id: str | None) -> tuple[dict | None, str]:
        """Validate and store a received offer. (record or None, note)."""
        try:
            o = parse_message(raw)
        except FormatError as e:
            self.store.log("offer-not-received", message_id(raw), f"format: {e}")
            return None, f"offer not received: {e}"
        if (why := self.offer_problem(o)) is not None:
            self.store.log("offer-not-received", o.id, why)
            return None, f"offer not received: {why}"
        rec = self._keep_offer(o, False, endpoint, context_id)
        self.store.log("offer-received", o.id, f"{o.listing.uri} price {o.terms.price}")
        return rec, ""

    def judge(self, o: Offer) -> tuple[str, str]:
        """This party's answer to a valid offer: accept | counter | decline | hold, with the reason."""
        mine = self.listings.get(o.listing.uri)
        if mine is None:
            if o.listing.kind == KIND_DEMAND:
                return "hold", "an offer on a demand listing waits for the accept or decline control op"
            return "decline", f"{o.listing.uri} is not one of my listings"
        t = o.terms
        wrong = [name for name, ok in (
            ("listing version", o.listing == mine.ref),
            ("token", t.token == mine.token),
            ("windows", (t.due, t.rev, t.dis) == (mine.due, mine.rev, mine.dis)),
            ("contractor wallet", t.contractor == self.me.wallet),
            ("contractor agent", t.contractor_agent == self.me.agent),
        ) if not ok]
        if wrong:
            return "decline", f"terms differ from listing {mine.name}: {', '.join(wrong)}"
        floor = mine.price if self.policy.min_price is None else self.policy.min_price
        if t.price >= floor:
            return "accept", f"price {t.price} >= {floor}"
        return self.policy.on_low, f"price {t.price} < {floor}"

    def answer_offer(self, rec: dict) -> dict | None:
        """Apply the policy to an offer received in a request; the reply message (or None)."""
        o = self.offer(rec)
        decision, why = self.judge(o)
        self.store.log(f"offer-{decision}", o.id, why)
        if decision == "accept":
            acc = self.make_accept(o)
            with self.store.lock:
                rec.update(status="deal", acceptId=acc.id, dealAt=time.time())
                self._keep(acc.json(), True, verdict="deal")
            return acc.json()
        if decision == "counter":
            c = self._sign_offer(replace(o, id=new_id(), reply_to=o.id, sender=o.terms.contractor_agent,
                                         terms=replace(o.terms, price=self.listings[o.listing.uri].price),
                                         expires_at=now() + self.policy.counter_expires_in))
            self._keep_offer(c, True, rec.get("endpoint"), rec.get("contextId"))
            self.store.log("counter-sent", c.id, f"replyTo {o.id} price {c.terms.price} expiresAt {c.expires_at}")
            return c.json()
        if decision == "decline":
            d = self.make_decline(o.id, REPLY_TO_OFFER, o, why)
            with self.store.lock:
                rec["status"] = "declined"
                self._keep(d.json(), True)
            return d.json()
        return None

    def receive_accept(self, raw: dict) -> tuple[bool | None, dict | None, str]:
        """The offerer's side of an accept (negotiation §5): (deal?, decline to send back or None, note).

        deal is None when the accept is treated as not received: malformed (the `from` rule included), not for an
        offer this party sent, or with an invalid dealSig. Nothing is recorded for it and nothing is answered.
        Every other accept is answered from the offer's state alone, whatever its id: valid makes the deal; deal
        is the same deal; declined or expired gets a decline of that accept."""
        try:
            a = parse_message(raw)
            if not isinstance(a, Accept):
                raise FormatError("not an accept")
        except FormatError as e:
            return self._accept_not_received(message_id(raw), f"format: {e}")
        rec = self.store.msgs.get(a.reply_to)
        if rec is None or rec["type"] != "ravenport.offer" or not rec["sentByMe"]:
            return self._accept_not_received(a.id, "replyTo is not an offer this party sent")
        o = self.offer(rec)
        if a.sender != o.terms.client_agent:
            return self._accept_not_received(a.id, "format: from is not terms.clientAgent of the offer accepted "
                                                   "(negotiation §3.1)")
        if (why := self._client_signature_ok(o, deal_digest(o), a.deal_sig)) is not None:
            return self._accept_not_received(a.id, f"dealSig: {why}")
        state = self.offer_state(rec)
        with self.store.lock:
            if state == "valid":
                rec.update(status="deal", acceptId=a.id, dealAt=time.time())
            if a.id not in self.store.msgs:  # every accept answered here takes its id (negotiation §5 item 2)
                self._keep(a.json(), False, verdict={"valid": "deal", "deal": "same-deal"}.get(state, "declined"))
            self.store.save()
        if state == "valid":
            self.store.log("deal", o.id, f"accept {a.id}")
            return True, None, ""
        if state == "deal":
            self.store.log("accept-same-deal", a.id, f"offer {o.id} is already a deal (accept {rec['acceptId']}); "
                                                     "no decline")
            return True, None, "the offer is already a deal"
        return False, self._decline_accept(a.id, o, state), f"the offer is {state}"

    def _accept_not_received(self, mid: str | None, why: str) -> tuple[None, None, str]:
        self.store.log("accept-not-received", mid, f"{why}; no decline (negotiation §5)")
        return None, None, f"accept not received: {why}"

    def _decline_accept(self, accept_id: str, o: Offer, state: str) -> dict:
        """The decline of a valid accept of an offer that is declined or expired. An accept id already declined
        gets that same decline again, byte for byte."""
        for rec in self.store.msgs.values():
            if rec["type"] == "ravenport.decline" and rec["sentByMe"] and rec.get("replyType") == REPLY_TO_ACCEPT \
                    and rec["msg"]["replyTo"] == accept_id:
                self.store.log("accept-declined", accept_id, f"the offer is {state}; the same decline {rec['msg']['id']}")
                return rec["msg"]
        d = self.make_decline(accept_id, REPLY_TO_ACCEPT, o, f"the offer is {state}")
        self._keep(d.json(), True, replyType=REPLY_TO_ACCEPT)
        self.store.log("accept-declined", accept_id, f"the offer is {state}; decline {d.id}")
        return d.json()

    def receive_decline(self, raw: dict) -> str:
        """negotiation §5: an invalid decline is ignored; a valid one declines our valid offer, or undoes the deal
        our accept made."""
        try:
            d = parse_message(raw)
            if not isinstance(d, Decline):
                raise FormatError("not a decline")
        except FormatError as e:
            self.store.log("decline-ignored", message_id(raw), f"format: {e}")
            return f"decline ignored: {e}"
        target = self.store.msgs.get(d.reply_to)
        if target is None or not target["sentByMe"] or target["type"] not in ("ravenport.offer", "ravenport.accept"):
            self.store.log("decline-ignored", d.id, "replyTo is not an offer or accept this party sent")
            return "decline ignored: unknown replyTo"
        is_offer = target["type"] == "ravenport.offer"
        offer_rec = target if is_offer else self.store.msgs.get(target["msg"]["replyTo"])
        o = self.offer(offer_rec)
        if d.sender != o.terms.client_agent:
            why = "format: from is not terms.clientAgent of the offer concerned (negotiation §3.1)"
        elif d.id in self.store.msgs:
            why = "id already sent, or taken by a message that passed the checks"
        else:
            sig_problem = self._client_signature_ok(
                o, decline_digest(d.reply_to, REPLY_TO_OFFER if is_offer else REPLY_TO_ACCEPT), d.sig)
            why = sig_problem and f"sig: {sig_problem}"
        if why is not None:
            self.store.log("decline-ignored", d.id, why)
            return f"decline ignored: {why}"
        with self.store.lock:
            self._keep(raw, False)
            if is_offer:
                if self.offer_state(target) == "valid":
                    target["status"] = "declined"
                    note = f"offer {d.reply_to} declined"
                else:
                    note = f"offer {d.reply_to} is {self.offer_state(target)}; decline has no effect"
            else:
                target["verdict"] = "declined"
                if offer_rec.get("acceptId") == target["msg"]["id"]:
                    offer_rec.update(status="valid", acceptId=None, dealAt=None)
                note = f"our accept {d.reply_to} was treated as not received: no deal"
            self.store.save()
        self.store.log("decline-received", d.id, note + (f" ({d.reason})" if d.reason else ""))
        return note

    def receive_registered(self, raw: dict) -> str | None:
        """Record the notice and the order it names; the order key to check, or None."""
        try:
            r = parse_message(raw)
            if not isinstance(r, Registered):
                raise FormatError("not a registered notice")
        except FormatError as e:
            self.store.log("registered-ignored", message_id(raw), f"format: {e}")
            return None
        deal = self.store.msgs.get(r.reply_to)
        is_deal = bool(deal and deal["type"] == "ravenport.offer" and deal["status"] == "deal")
        deal_offer = self.offer(deal) if is_deal else None
        if deal_offer is not None and r.sender != deal_offer.terms.client_agent:
            self.store.log("registered-ignored", r.id, "format: from is not terms.clientAgent of the deal (negotiation §3.1)")
            return None
        if r.id in self.store.msgs:
            self.store.log("registered-ignored", r.id, "id already sent, or taken by a message that passed the checks")
            return None
        nesp = deal_offer.terms.nesp if deal_offer else None
        key = order_key(nesp.chain_id if nesp else self.chain.chain_id, nesp.address if nesp else self.supported_nesp,
                        r.order_id)
        with self.store.lock:
            if is_deal:  # a notice naming no deal of ours passed no check that could tie it to anyone: no id taken
                self._keep(raw, False)
            rec = self.store.orders.setdefault(key, {"chainId": int(key.split(":")[0]), "nesp": key.split(":")[1],
                                                     "orderId": str(r.order_id), "offerId": None, "status": "new",
                                                     "reasons": [], "binding": None})
            if is_deal and rec["status"] != "accepted":
                rec.update(offerId=r.reply_to, noticeOfferId=r.reply_to)
            self.store.save()
        self.store.log("registered-received", r.id, f"order {r.order_id} tx {r.tx_hash}"
                       + ("" if is_deal else f"; replyTo {r.reply_to} is not a deal of mine"))
        return key

    # ---------- the A2A endpoint ----------

    def on_request(self, msgs: list[dict], context_id: str | None) -> tuple[list[dict], list[str], list[str]]:
        """(reply messages, order keys to check, notes) for the Ravenport message of one request."""
        if self._several(msgs):
            return [], [], ["several Ravenport messages in one A2A Message: none received (negotiation §6)"]
        replies, orders, notes = [], [], []
        for raw in msgs:
            with self.store.lock:  # one message at a time: id uniqueness and offer state are check-then-act
                note = self._on_one(raw, context_id, replies, orders)
            if note:
                notes.append(note)
        return replies, orders, notes

    def _on_one(self, raw: dict, context_id: str | None, replies: list, orders: list) -> str:
        kind = raw.get("type")
        if kind == "ravenport.offer":
            rec, note = self.receive_offer(raw, None, context_id)
            if rec is not None and (reply := self.answer_offer(rec)) is not None:
                replies.append(reply)
            return note
        if kind == "ravenport.accept":
            _, decline, note = self.receive_accept(raw)
            if decline is not None:
                replies.append(decline)
            return note
        if kind == "ravenport.decline":
            return self.receive_decline(raw)
        if kind == "ravenport.registered":
            key = self.receive_registered(raw)
            if key:
                orders.append(key)
            return "" if key else "registered notice ignored"
        return f"unknown type {kind!r} ignored"

    # ---------- sending ----------

    def _several(self, msgs: list[dict]) -> bool:
        """negotiation §6: an A2A Message with more than one Ravenport message carries none that is received."""
        if len(msgs) < 2:
            return False
        for raw in msgs:
            self.store.log("not-received", message_id(raw),
                           f"one of {len(msgs)} Ravenport messages in one A2A Message (negotiation §6)")
        return True

    def send(self, url: str, msgs: list[dict], context_id: str | None) -> tuple[list[dict] | None, bool]:
        """POST one request: (the Ravenport messages of the result Message, or None when no usable answer came
        back; whether the request was delivered, i.e. any HTTP response came back). Without a response the same
        bytes are sent again (negotiation §5 lets an acceptor resend its accept)."""
        body = a2a.request(msgs, context_id)
        for _ in range(3):
            try:
                status, raw = transport.request("POST", url, body, sender=self.me.role)
            except OSError:
                continue
            result = a2a.parse_response(raw) if status == 200 else None
            if result is None:
                return None, True
            parts = a2a.data_parts(result)
            return ([] if self._several(parts) else parts), True
        return None, False

    def endpoint_of(self, rec: dict) -> str | None:
        if rec.get("endpoint"):
            return rec["endpoint"]
        agent = self.offer(rec).terms.client_agent
        if agent is None:
            return None
        try:
            url = discovery.endpoint(self.chain, agent, self.me.role)
        except discovery.DiscoveryError:
            return None
        with self.store.lock:
            rec["endpoint"] = url
            self.store.save()
        return url

    def _deliver_decline(self, decline: dict, offer_rec: dict | None) -> None:
        """negotiation §5: a decline of an accept that came in a response goes in a request of its own."""
        url = self.endpoint_of(offer_rec) if offer_rec else None
        if url is None:
            self.store.log("decline-undeliverable", decline["id"], "the acceptor has no endpoint")
            return
        self.send(url, [decline], offer_rec.get("contextId"))
        self.store.log("decline-sent", decline["id"], f"replyTo {decline['replyTo']} to {url}")

    def bid(self, agent: AgentRef, price: int, expires_in: int, with_agent: bool) -> dict:
        if with_agent and self.me.agent is None:
            raise ValueError("this party has no agent; bid with withAgent false")
        found, bad = discovery.listings(self.chain, agent, KIND_DEMAND, self.me.role)
        live = [x for x in found if x.expires_at is None or x.expires_at >= now()]
        if not live:
            raise ValueError(f"no verified live demand listing: {bad or 'none listed'}")
        lst = live[0]
        if 0 in (lst.due, lst.rev, lst.dis):
            raise ValueError(f"demand windows {(lst.due, lst.rev, lst.dis)}: an offer's windows MUST be > 0 (negotiation §3.2)")
        if lst.nesp.chain_id != self.chain.chain_id or lst.nesp.address != self.supported_nesp:
            raise ValueError(f"demand settles on {lst.nesp}, not the NESP the official Ravenport supports")
        url = discovery.endpoint(self.chain, agent, self.me.role)
        mine = self.me.agent if with_agent else None
        o = self._sign_offer(Offer(
            new_id(), None, mine, lst.ref,
            Terms(lst.nesp, lst.token, price, lst.due, lst.rev, lst.dis, self.chain.agent_wallet(agent),
                  self.me.wallet, agent, mine),
            None, now() + expires_in, b""))
        context_id = str(uuid.uuid4())
        rec = self._keep_offer(o, True, url, context_id, supersede=False)
        replies, delivered = self.send(url, [o.json()], context_id)
        if delivered:  # negotiation §2: only an offer actually sent supersedes
            self._supersede(o, True)
        self.store.log("bid-sent" if delivered else "bid-undelivered", o.id, f"{lst.ref.uri} price {price}")
        reply = self._take_replies(replies or [], rec)
        return {"offer": o.json(), "reply": reply, "deal": self.offer_state(rec) == "deal"}

    def _take_replies(self, replies: list[dict], offer_rec: dict) -> dict | None:
        """Process the Ravenport messages found in the response to our offer."""
        for raw in replies:
            kind = raw.get("type")
            if kind == "ravenport.accept":
                with self.store.lock:
                    _, decline, _ = self.receive_accept(raw)
                if decline is not None:
                    self._deliver_decline(decline, offer_rec)
            elif kind == "ravenport.offer":
                self.receive_offer(raw, offer_rec.get("endpoint"), offer_rec.get("contextId"))
            elif kind == "ravenport.decline":
                self.receive_decline(raw)
        return replies[0] if replies else None

    def accept(self, offer_id: str, force: bool) -> dict:
        rec = self.store.msgs.get(offer_id)
        if rec is None or rec["type"] != "ravenport.offer" or rec["sentByMe"]:
            raise ValueError(f"{offer_id} is not an offer this party received")
        state = self.offer_state(rec)
        if state != "valid" and not force:
            raise ValueError(f"offer is {state}; pass force to send the accept anyway")
        url = self.endpoint_of(rec)
        if url is None:
            raise ValueError("the offerer has no endpoint to send the accept to")
        o = self.offer(rec)
        acc = self.make_accept(o)
        sent = self._keep(acc.json(), True, verdict="unknown")
        self.store.log("accept-sent", acc.id, f"replyTo {o.id}" + (" (forced)" if force else ""))
        replies, _ = self.send(url, [acc.json()], rec.get("contextId"))
        if replies is None:
            self.store.log("accept-unanswered", acc.id, "no response; deal unknown")
            return {"accept": acc.json(), "reply": None, "deal": False}
        for raw in replies:
            if raw.get("type") == "ravenport.decline":
                self.receive_decline(raw)
        with self.store.lock:
            if sent["verdict"] == "unknown":
                sent["verdict"] = "deal"
                rec.update(status="deal", acceptId=acc.id, dealAt=time.time())
                self.store.save()
        deal = sent["verdict"] == "deal"
        self.store.log("deal" if deal else "no-deal", o.id, f"accept {acc.id}")
        return {"accept": acc.json(), "reply": replies[0] if replies else None, "deal": deal}

    def decline(self, offer_id: str, reason: str | None) -> dict:
        rec = self.store.msgs.get(offer_id)
        if rec is None or rec["type"] != "ravenport.offer" or rec["sentByMe"]:
            raise ValueError(f"{offer_id} is not an offer this party received")
        url = self.endpoint_of(rec)
        if url is None:
            raise ValueError("the offerer has no endpoint to send the decline to")
        d = self.make_decline(offer_id, REPLY_TO_OFFER, self.offer(rec), reason)
        with self.store.lock:
            self._keep(d.json(), True)
            if rec["status"] == "valid":
                rec["status"] = "declined"
            self.store.save()
        self.store.log("decline-sent", d.id, f"replyTo {offer_id}")
        replies, _ = self.send(url, [d.json()], rec.get("contextId"))
        return {"decline": d.json(), "reply": (replies or [None])[0]}
