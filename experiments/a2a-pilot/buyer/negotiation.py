"""One negotiating party: the receive rules of negotiation §5, the offer states of §2, signing by §4, A2A by §6.

`Party` is written for either side of the terms (`side` is "client" or "contractor"); the buyer and the test
stand-in seller subclass it and add their control operations and policies. Every received Ravenport object goes
through `receive`, which returns the Ravenport reply to put in the response (or None).
"""

import http.client
import json
import os
import time
import urllib.error
import uuid
from dataclasses import replace
from pathlib import Path

import transport

from . import a2a, eip712
from .chain import Rpc, RpcError
from .listings import ListingError, Published, a2a_endpoint
from .model import (Accept, Agent, Decline, FormatError, ListingRef, Offer, Registered, Terms, check_offer_rules,
                    message_id, parse_message, split_caip)
from .store import Store

OTHER = {"client": "contractor", "contractor": "client"}


class OpError(Exception):
    """A control operation refused or failed; the message goes back as `error`."""


def rand32() -> str:
    return "0x" + os.urandom(32).hex()


def now() -> int:
    return int(time.time())


class Party:
    side = "client"

    def __init__(self, env: dict, role: str, published: Published | None):
        self.env, self.role = env, role
        me = env["parties"][role]
        self.wallet_key, self.owner_key = me["walletKey"], me["ownerKey"]
        self.wallet = eip712.key_address(self.wallet_key)
        self.agent = (Agent(env["chainId"], env["contracts"]["identityRegistry"].lower(), int(me["agentId"]))
                      if me["agentId"] is not None else None)
        self.rpc = Rpc(env["rpcUrl"])
        self.chain_id = env["chainId"]
        self.ravenport = env["contracts"]["ravenport"].lower()
        self.nesp = env["contracts"]["nesp"].lower()
        self.state_dir = Path(me["stateDir"])
        self.store = Store(self.state_dir / f"{role}.json")
        self.published = published

    # ---------- identity and signing ----------
    def official_nesp(self) -> str:
        return self.rpc.ravenport_nesp(self.ravenport)

    def signer_of(self, terms: Terms, side: str) -> str:
        """negotiation §4: a side with an agent signs as the agent's current owner, else as its wallet."""
        agent = terms.agent_of(side)
        return self.rpc.owner_of(agent.registry, agent.agent_id) if agent else terms.wallet_of(side)

    def signable(self, o: Offer) -> None:
        """Nothing this party signs breaks negotiation §3.2, so it never sends an offer or accept a receiver must drop."""
        try:
            check_offer_rules(o)
        except FormatError as e:
            raise OpError(f"refusing to sign: {e}") from None

    def key_for(self, terms: Terms) -> str:
        agent = terms.agent_of(self.side)
        if agent is None:
            if terms.wallet_of(self.side) != self.wallet:
                raise OpError(f"terms name {terms.wallet_of(self.side)} as {self.side}, not my wallet")
            return self.wallet_key
        if agent != self.agent or self.owner_key is None:
            raise OpError(f"terms name agent {agent.canonical} {agent.agent_id} as {self.side}; it is not mine")
        if self.rpc.owner_of(agent.registry, agent.agent_id) != eip712.key_address(self.owner_key):
            raise OpError("my owner key is no longer my agent's owner")
        return self.owner_key

    def valid_sig(self, terms: Terms, side: str, digest: bytes, sig: str) -> bool:
        try:
            signer = self.signer_of(terms, side)
        except RpcError:
            return False
        return self.rpc.signature_valid(terms.chain_id, signer, digest, sig)

    # ---------- transport ----------
    def fetch(self, url: str) -> bytes:
        try:
            status, raw = transport.request("GET", url, sender=self.role)
        except (urllib.error.URLError, OSError, ValueError, http.client.HTTPException) as e:
            raise ListingError(f"GET {url}: {e}") from None
        if status != 200:
            raise ListingError(f"GET {url}: HTTP {status}")
        return raw

    def post(self, endpoint: str, body: bytes, timeout: float = 60) -> tuple[bool, dict | None]:
        """(delivered, Ravenport object in the reply). Delivered means a JSON-RPC result came back."""
        try:
            status, raw = transport.request("POST", endpoint, body, sender=self.role, timeout=timeout)
        except (urllib.error.URLError, OSError, ValueError, http.client.HTTPException) as e:
            self.store.log("send.failed", None, f"POST {endpoint}: {e}")
            return False, None
        message = a2a.parse_response(raw) if status == 200 else None
        if message is None:
            self.store.log("send.failed", None, f"POST {endpoint}: HTTP {status}, no A2A result")
            return False, None
        return True, self.one_message(message)

    def one_message(self, message: dict) -> dict | None:
        """negotiation §6: an A2A Message carries at most one Ravenport message; with several, none is received
        (no answer, no record, no id)."""
        parts = a2a.ravenport_parts(message)
        if len(parts) > 1:
            for p in parts:
                self.store.log("not-received", message_id(p), f"{p.get('type')}: one of {len(parts)} Ravenport "
                                                              "messages in one A2A Message (§6)")
            return None
        return parts[0] if parts else None

    def peer_endpoint(self, o: Offer) -> str | None:
        agent = o.terms.agent_of(OTHER[self.side])
        if agent is None:
            return None
        try:
            return a2a_endpoint(self.rpc, agent, self.fetch)
        except (ListingError, RpcError) as e:
            self.store.log("endpoint.unknown", o.id, str(e))
            return None

    def exchange(self, endpoint: str, obj: dict, context: str, retry: bool = False,
                 timeout: float = 60) -> tuple[bool, dict | None]:
        """Send one message in a request and apply negotiation §5 to the Ravenport object in the response.
        A reply that must travel in a new request (a decline of an accept found in a response) is sent on."""
        body = a2a.request(obj, context)
        delivered, reply = self.post(endpoint, body, timeout)
        if not delivered and retry:
            delivered, reply = self.post(endpoint, body, timeout)
        if delivered:
            self.went_out(obj)
        if reply is not None:
            onward = self.receive(reply, context)
            if onward is not None and self.post(endpoint, a2a.request(onward, context))[0]:
                self.went_out(onward)
        return delivered, reply

    def went_out(self, obj: dict) -> None:
        """negotiation §2: an offer of mine supersedes my earlier ones only once it is sent, that is, once a
        request carrying it got an A2A response, or once it leaves in my response to a request."""
        if obj.get("type") != "ravenport.offer":
            return
        with self.store.lock:
            rec = self.offer_rec(obj["id"])
            if rec is None or not rec["sentByMe"] or rec.get("delivered"):
                return
            rec["delivered"] = True
            self._supersede(self.offer_of(rec), self.side)
            self.store.log("offer.delivered", obj["id"], "sent: it supersedes my earlier offers on this listing")

    # ---------- records ----------
    def offer_rec(self, oid: str) -> dict | None:
        return self.store["offers"].get(oid.lower())

    def offer_of(self, rec: dict) -> Offer:
        return parse_message(rec["msg"], rules=False)

    def state_of(self, rec: dict) -> str:
        """negotiation §2 as the state record shows it: superseded counts as expired."""
        s = rec["state"]
        if s == "superseded" or (s == "valid" and now() > rec["msg"]["expiresAt"]):
            return "expired"
        return s

    def _supersede(self, o: Offer, sender_side: str) -> None:
        """A new offer from one sender on one listing to one counterparty supersedes its unaccepted earlier ones."""
        key = (o.terms.wallet_of(sender_side), o.terms.wallet_of(OTHER[sender_side]), o.listing)
        for oid, rec in self.store["offers"].items():
            if oid == o.id or rec["state"] != "valid" or rec["sentByMe"] != (sender_side == self.side):
                continue
            old = self.offer_of(rec)
            if (old.terms.wallet_of(sender_side), old.terms.wallet_of(OTHER[sender_side]), old.listing) == key:
                rec["state"] = "superseded"
                self.store["log"].append({"t": time.time(), "event": "offer.superseded", "id": oid,
                                          "detail": f"by {o.id}"})

    def _seen(self, mid: str, direction: str, mtype: str, outcome: str) -> None:
        self.store["seen"][mid] = {"dir": direction, "type": mtype, "outcome": outcome}

    def new_offer(self, listing: ListingRef, terms: Terms, expires_at: int, context: str, reply_to: str | None = None,
                  task_hash: str | None = None) -> Offer:
        o = Offer(rand32(), terms.agent_of(self.side), reply_to, listing, terms, task_hash, expires_at, "0x")
        self.signable(o)
        o = replace(o, deal_sig=eip712.sign(eip712.deal_digest(o), self.key_for(terms)))
        with self.store.lock:
            self.store["offers"][o.id] = {"msg": o.wire(), "sentByMe": True, "state": "valid", "contextId": context,
                                          "t": time.time()}
            self._seen(o.id, "out", "ravenport.offer", "sent")
            self.store.log("offer.built", o.id, f"price {terms.price} on {listing.uri}, expires {expires_at}")
        return o

    def new_accept(self, o: Offer, outcome: str) -> Accept:
        self.signable(o)
        a = Accept(rand32(), o.terms.agent_of(self.side), o.id, eip712.sign(eip712.deal_digest(o), self.key_for(o.terms)))
        with self.store.lock:
            rec = self.offer_rec(o.id)
            rec["myAccept"] = {"msg": a.wire(), "outcome": outcome}
            if outcome == "deal":
                self._conclude(rec, a.wire())
            self._seen(a.id, "out", "ravenport.accept", "sent")
            self.store.log("accept.sent", a.id, f"of offer {o.id} ({outcome})")
        return a

    def new_decline(self, reply_to: str, o: Offer, reason: str | None) -> Decline:
        """Decline offer o (reply_to is o's id) or an accept of o (reply_to is the accept's id), negotiation §4."""
        reply_type = eip712.DECLINES_OFFER if reply_to == o.id else eip712.DECLINES_ACCEPT
        d = Decline(rand32(), o.terms.agent_of(self.side), reply_to,
                    eip712.sign(eip712.decline_digest(reply_to, reply_type), self.key_for(o.terms)), reason)
        with self.store.lock:
            self._seen(d.id, "out", "ravenport.decline", "sent")
            self.store.log("decline.sent", d.id, f"of {reply_to}: {reason}")
        return d

    def _conclude(self, rec: dict, accept_wire: dict) -> None:
        rec["state"] = "deal"
        oid = rec["msg"]["id"]
        self.store["deals"][oid] = {"offer": rec["msg"], "accept": accept_wire, "t": time.time()}
        self.store["log"].append({"t": time.time(), "event": "deal", "id": oid, "detail": "deal concluded"})

    # ---------- negotiation §5 ----------
    def receive(self, obj, context: str) -> dict | None:
        with self.store.lock:
            out = self._receive(obj, context)
            self.store.save()
            return out

    def _not_received(self, mid: str | None, mtype, why: str) -> None:
        """negotiation §5: a message that fails a check gets no reply, takes no id and changes nothing."""
        self.store.log("not-received", mid, f"{mtype}: {why}")

    def _from_error(self, m, o: Offer) -> str | None:
        """negotiation §3.1: `from` is the sender's agent in the terms of the offer concerned. Every message I
        receive comes from the side of those terms that is not me."""
        want = o.terms.agent_of(OTHER[self.side])
        if m.sender == want:
            return None
        return f"format: from {m.sender and m.sender.wire()} is not terms.{OTHER[self.side]}Agent {want and want.wire()}"

    def _receive(self, obj, context: str) -> dict | None:
        mid = message_id(obj)
        mtype = obj.get("type") if isinstance(obj, dict) else None
        if mid is None:
            return self._not_received(None, mtype, "no well-formed 32-byte id")
        prior = self.store["seen"].get(mid)
        if prior is not None and mtype != "ravenport.accept":  # an accept's id is not looked at (§5)
            self.store.log("not-received", mid, f"{mtype}: id already {'sent' if prior['dir'] == 'out' else 'received'}"
                                                f" as a {prior['type']}")
            return None
        try:
            m = parse_message(obj)
        except FormatError as e:
            return self._not_received(mid, mtype, f"format: {e}")
        handler = {Offer: self._on_offer, Accept: self._on_accept, Decline: self._on_decline,
                   Registered: self._on_registered}[type(m)]
        return handler(m, obj, context)

    def listing_nesp(self, ref: ListingRef) -> tuple[int, str] | None:
        """negotiation §3.2: settlement.nesp of the listing document at ref.uri, as (chainId, address). My own
        document when the uri is mine, else the document fetched from the uri now. None when unreadable."""
        mine = self.published is not None and ref.uri.startswith(self.published.base_url + "/")
        try:
            raw = (self.published.files.get(ref.uri[len(self.published.base_url):]) if mine
                   else self.fetch(ref.uri))
            return split_caip(json.loads(raw)["settlement"]["nesp"], strict=False)
        except (ListingError, FormatError, ValueError, KeyError, TypeError):
            return None

    def _on_offer(self, o: Offer, obj: dict, context: str) -> dict | None:
        me, peer = self.side, OTHER[self.side]
        if o.terms.wallet_of(me) != self.wallet:
            return self._not_received(o.id, "ravenport.offer", f"terms.{me} is not my wallet {self.wallet}")
        settled = self.listing_nesp(o.listing)
        if settled != (o.terms.chain_id, o.terms.nesp):
            return self._not_received(o.id, "ravenport.offer", "format: terms.nesp is not the listing document's "
                                                               f"settlement.nesp ({settled or 'unreadable'})")
        if (o.terms.chain_id, o.terms.nesp) != (self.chain_id, self.official_nesp()):
            return self._not_received(o.id, "ravenport.offer", "terms.nesp is not the official proxy's NESP")
        if o.terms.agent_of(me) not in (None, self.agent):
            return self._not_received(o.id, "ravenport.offer", f"terms.{me}Agent is an agent that is not mine")
        if (why := self._from_error(o, o)) is not None:
            return self._not_received(o.id, "ravenport.offer", why)
        if not self.valid_sig(o.terms, peer, eip712.deal_digest(o), o.deal_sig):
            return self._not_received(o.id, "ravenport.offer", "dealSig is not the sender's valid signature")
        if now() > o.expires_at:
            return self._not_received(o.id, "ravenport.offer", f"expired at {o.expires_at}")
        self._supersede(o, peer)
        self.store["offers"][o.id] = {"msg": obj, "sentByMe": False, "state": "valid", "contextId": context,
                                      "t": time.time()}
        self._seen(o.id, "in", "ravenport.offer", "received")
        self.store.log("offer.received", o.id, f"price {o.terms.price} on {o.listing.uri}"
                                               + (f", counter to {o.reply_to}" if o.reply_to else ""))
        return self.answer_offer(o)

    def _on_accept(self, a: Accept, obj: dict, context: str) -> dict | None:
        """negotiation §5: an accept my counterparty signed is answered from my offer's state alone, whatever
        its id; any other accept is not received and gets no decline."""
        rec = self.offer_rec(a.reply_to)
        if rec is None or not rec["sentByMe"]:
            return self._not_received(a.id, "ravenport.accept", f"replyTo {a.reply_to} is not an offer I sent")
        o = self.offer_of(rec)
        if (why := self._from_error(a, o)) is not None:
            return self._not_received(a.id, "ravenport.accept", why)
        if not self.valid_sig(o.terms, OTHER[self.side], eip712.deal_digest(o), a.deal_sig):
            return self._not_received(a.id, "ravenport.accept", "dealSig is not the acceptor's valid signature")
        state = self.state_of(rec)
        if a.id not in self.store["seen"]:
            self._seen(a.id, "in", "ravenport.accept", "deal" if state in ("valid", "deal") else "declined")
        if state == "valid":
            self.store.log("accept.received", a.id, f"valid accept of my offer {o.id}")
            self._conclude(rec, obj)
            return None
        if state == "deal":
            self.store.log("accept.same-deal", a.id, f"my offer {o.id} already made this deal: no decline")
            return None
        return self.new_decline(a.id, o, f"offer {o.id} is {state}").wire()

    def _on_decline(self, d: Decline, obj: dict, context: str) -> dict | None:
        rec = self.offer_rec(d.reply_to)
        if rec is not None and rec["sentByMe"]:
            target = "offer"
        else:
            rec = next((r for r in self.store["offers"].values()
                        if r.get("myAccept") and r["myAccept"]["msg"]["id"] == d.reply_to), None)
            target = "accept"
        if rec is None:
            return self._not_received(d.id, "ravenport.decline", f"replyTo {d.reply_to} is nothing I sent")
        o = self.offer_of(rec)
        if (why := self._from_error(d, o)) is not None:
            return self._not_received(d.id, "ravenport.decline", why)
        reply_type = eip712.DECLINES_OFFER if target == "offer" else eip712.DECLINES_ACCEPT
        if not self.valid_sig(o.terms, OTHER[self.side], eip712.decline_digest(d.reply_to, reply_type), d.sig):
            return self._not_received(d.id, "ravenport.decline", "sig is not the counterparty's valid signature "
                                                                 f"of a decline of my {target}")
        self._seen(d.id, "in", "ravenport.decline", "received")
        if target == "offer":
            if self.state_of(rec) == "valid":
                rec["state"] = "declined"
                self.store.log("offer.declined", o.id, f"declined by {d.id}: {d.reason}")
            else:
                self.store.log("decline.ignored", d.id, f"offer {o.id} is already {self.state_of(rec)}")
            return None
        rec["myAccept"]["outcome"] = "declined"
        if rec["state"] == "deal":
            rec["state"] = "valid"
            self.store["deals"].pop(o.id, None)
        self.store.log("accept.declined", d.id, f"my accept of {o.id} was declined: {d.reason}")
        return None

    def _on_registered(self, r: Registered, obj: dict, context: str) -> dict | None:
        return self._not_received(r.id, "ravenport.registered", "this party never receives registered")

    def answer_offer(self, o: Offer) -> dict | None:
        """Policy for a valid received offer arriving in a request; subclasses decide."""
        return None

    # ---------- control operations shared by both parties ----------
    def received_offer(self, oid) -> tuple[dict, Offer]:
        rec = self.offer_rec(str(oid))
        if rec is None or rec["sentByMe"]:
            raise OpError(f"no received offer {oid}")
        return rec, self.offer_of(rec)

    def op_accept(self, body: dict) -> dict:
        rec, o = self.received_offer(body["offerId"])
        if not body.get("force"):
            if self.state_of(rec) != "valid":
                raise OpError(f"offer {o.id} is {self.state_of(rec)}; force to send the accept anyway")
        endpoint = self.peer_endpoint(o)
        if endpoint is None:
            raise OpError("the offerer has no endpoint: an accept can reach it only in a response")
        a = self.new_accept(o, "sent")
        delivered, reply = self.exchange(endpoint, a.wire(), rec["contextId"], retry=True)
        with self.store.lock:
            mine = rec["myAccept"]
            if mine["outcome"] == "declined":
                deal = False
            elif not delivered:
                mine["outcome"], deal = "unanswered", False
                self.store.log("accept.unanswered", a.id, "no response; the deal is unknown")
            else:
                mine["outcome"], deal = "deal", True
                self._conclude(rec, a.wire())
            self.store.save()
        return {"accept": a.wire(), "reply": reply, "deal": deal}

    def op_decline(self, body: dict) -> dict:
        rec, o = self.received_offer(body["offerId"])
        d = self.new_decline(o.id, o, body.get("reason"))
        with self.store.lock:
            rec["state"] = "declined"
            self.store.save()
        endpoint = self.peer_endpoint(o)
        if endpoint is None:
            self.store.log("decline.undelivered", d.id, "the offerer has no endpoint")
            return {"decline": d.wire(), "reply": None}
        _, reply = self.exchange(endpoint, d.wire(), rec["contextId"])
        return {"decline": d.wire(), "reply": reply}

    def op_digest(self, body: dict) -> dict:
        try:
            if "offer" in body:
                m = parse_message(body["offer"], rules=False)
                return {"digest": "0x" + eip712.deal_digest(m).hex()}
            d = parse_message(body["decline"], rules=False)
            reply_type = body.get("replyType")
            if isinstance(reply_type, bool) or reply_type not in (eip712.DECLINES_OFFER, eip712.DECLINES_ACCEPT):
                raise OpError("replyType must be 0 (a decline of an offer) or 1 (of an accept)")
            return {"digest": "0x" + eip712.decline_digest(d.reply_to, reply_type).hex()}
        except FormatError as e:
            raise OpError(f"format: {e}") from None

    def offers_view(self) -> list[dict]:
        out = []
        for oid, rec in self.store["offers"].items():
            m = rec["msg"]
            out.append({"id": oid, "sentByMe": rec["sentByMe"], "state": self.state_of(rec),
                        "listingUri": m["listing"]["uri"], "price": m["terms"]["price"],
                        "replyTo": (m.get("replyTo") or None) and m["replyTo"].lower(),
                        "expiresAt": m["expiresAt"],
                        "myAccept": (rec.get("myAccept") or {}).get("outcome")})
        return out

    # ---------- HTTP ----------
    def handle(self, method: str, path: str, body: bytes) -> tuple[int, str, bytes]:
        path = path.split("?")[0]
        if method == "GET" and self.published and path in self.published.files:
            return 200, "application/json", self.published.files[path]
        if method == "POST" and path == "/a2a" and self.agent is not None:
            return 200, "application/json", self.handle_a2a(body)
        if path.startswith("/control/"):
            op = path[len("/control/"):]
            fn = getattr(self, "op_" + op, None)
            if fn is None:
                return 404, "application/json", json.dumps({"ok": False, "error": f"no op {op}"}).encode()
            try:
                args = json.loads(body) if body else {}
                result = fn(args)
                return 200, "application/json", json.dumps({"ok": True, **result}).encode()
            except OpError as e:
                self.store.log("op.refused", None, f"{op}: {e}")
                return 200, "application/json", json.dumps({"ok": False, "error": str(e)}).encode()
            except (KeyError, ValueError, TypeError, ListingError, RpcError) as e:
                self.store.log("op.failed", None, f"{op}: {type(e).__name__}: {e}")
                return 200, "application/json", json.dumps({"ok": False, "error": f"{type(e).__name__}: {e}"}).encode()
        return 404, "text/plain", b"not found"

    def handle_a2a(self, body: bytes) -> bytes:
        try:
            rpc_id, message = a2a.parse_request(body)
        except ValueError as e:
            return a2a.error(None, -32600, str(e))
        context = message.get("contextId") if isinstance(message.get("contextId"), str) else str(uuid.uuid4())
        if len(a2a.ravenport_parts(message)) > 1:
            self.one_message(message)
            return a2a.response(rpc_id, context, None, "more than one Ravenport message in this A2A Message: "
                                                       "none is received (negotiation §6)")
        obj = self.one_message(message)
        if obj is None:
            return a2a.response(rpc_id, context, None, "no Ravenport message in this request")
        reply = self.receive(obj, context)
        if reply is not None:
            self.went_out(reply)
        return a2a.response(rpc_id, context, reply)

    def op_state(self, body: dict) -> dict:
        with self.store.lock:
            return {"role": self.role, "offers": self.offers_view(), "orders": self.orders_view(),
                    "log": list(self.store["log"])}

    def orders_view(self) -> list[dict]:
        return []
