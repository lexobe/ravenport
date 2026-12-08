"""The buyer (role `buyer`): client side of every deal, owner of the `demand-eth` listing.

Negotiation comes from `Party`; this file adds the buyer's policy on bids, the offer / place / notify / cancel /
resume control operations, and the placement record that carries an order from deal to notification across
crashes. Every chain write of the two-step flow is a Ravenport CLI run through `transport.cli`.
"""

import json
import os
import threading
import uuid
from dataclasses import replace

import transport

from . import a2a
from .chain import NESP_STATES, RpcError, abi_calldata, abi_read
from .listings import ListingError, ListingSpec, Published, check_document, verify_listing
from .model import (DEMAND, SERVICE, ZERO_ADDR, Agent, FormatError, ListingRef, Offer, Registered, Terms,
                    owner_role, uint256)
from .negotiation import OpError, Party, now, rand32

DEMAND_ETH = "demand-eth"
COUNTER_TTL = 600
MAX_U48 = 2**48 - 1
EXIT = {0: "done", 1: "usage or RPC error", 2: "refused", 3: "closed", 4: "pending", 5: "waiting"}


def demand_spec(env: dict) -> ListingSpec:
    return ListingSpec(DEMAND_ETH, DEMAND, 3 * 10**15, ZERO_ADDR, 3600, 3600, 600, env["startTime"] + 86400)


class Buyer(Party):
    side = "client"

    def __init__(self, env: dict, role: str):
        me = env["parties"][role]
        agent = Agent(env["chainId"], env["contracts"]["identityRegistry"].lower(), int(me["agentId"]))
        self.demand = demand_spec(env)
        super().__init__(env, role, Published(agent, me["ownerKey"], me["baseUrl"], env["contracts"]["nesp"], "buyer",
                                              [self.demand]))
        self.policy = {"maxPrice": self.demand.price, "counterPrice": None}
        self.chain_lock = threading.Lock()

    # ---------- policy on bids for my demand (answered in the response) ----------
    def op_policy(self, body: dict) -> dict:
        self.policy = {"maxPrice": int(body.get("maxPrice") or self.demand.price),
                       "counterPrice": None if body.get("counterPrice") is None else int(body["counterPrice"])}
        return {"policy": {k: None if v is None else str(v) for k, v in self.policy.items()}}

    def bid_mismatch(self, o: Offer) -> str | None:
        d, t = self.demand, o.terms
        checks = [
            (o.listing == self.published.refs[DEMAND_ETH], "not my current demand-eth listing"),
            (now() <= d.expires_at, "demand-eth has expired"),
            (t.token == d.token, f"token {t.token} is not the demand's {d.token}"),
            ((t.due, t.rev, t.dis) == (d.due, d.rev, d.dis), "time windows differ from the demand's settlement"),
            (t.client_agent == self.agent, "terms.clientAgent is not my agent"),
        ]
        return next((why for ok, why in checks if not ok), None)

    def answer_offer(self, o: Offer) -> dict | None:
        if o.listing.kind != DEMAND:
            return None
        why = self.bid_mismatch(o)
        if why is None and o.terms.price <= self.policy["maxPrice"]:
            return self.new_accept(o, "deal").wire()
        if why is None and self.policy["counterPrice"] is not None:
            rec = self.offer_rec(o.id)
            counter = self.new_offer(o.listing, replace(o.terms, price=self.policy["counterPrice"]),
                                     now() + COUNTER_TTL, rec["contextId"], reply_to=o.id, task_hash=o.task_hash)
            return counter.wire()
        rec = self.offer_rec(o.id)
        rec["state"] = "declined"
        return self.new_decline(o.id, o, why or f"price {o.terms.price} is above my maximum {self.policy['maxPrice']}").wire()

    # ---------- offer on a service listing ----------
    def op_offer(self, body: dict) -> dict:
        try:
            agent = Agent.parse(body["agent"], "agent")
            price = uint256(str(body["price"]), "price")
        except FormatError as e:
            raise OpError(str(e)) from None
        try:
            listing = verify_listing(self.rpc, self.official_nesp(), agent, body["listingUri"], SERVICE, self.fetch)
        except ListingError as e:
            raise OpError(f"listing not verified: {e}") from None
        contractor = self.rpc.agent_wallet(agent.registry, agent.agent_id)
        if contractor == ZERO_ADDR:
            raise OpError("the seller agent has no agentWallet; its wallet has to be asked for in natural language")
        mine = self.agent if body.get("withAgent", True) else None
        terms = Terms(listing.chain_id, listing.nesp, listing.token, price, listing.due, listing.rev, listing.dis,
                      self.wallet, contractor, mine, agent)
        if mine == agent:
            raise OpError("my agent cannot be the seller's agent too")
        context = str(uuid.uuid4())
        o = self.new_offer(listing.ref, terms, now() + int(body["expiresIn"]), context)
        endpoint = self.peer_endpoint(o)
        if not body.get("send", True):
            return {"offer": o.wire(), "envelope": json.loads(a2a.request(o.wire(), context)), "endpoint": endpoint}
        if endpoint is None:
            raise OpError("the seller agent has no A2A endpoint")
        _, reply = self.exchange(endpoint, o.wire(), context)
        return {"offer": o.wire(), "reply": reply, "deal": self.offer_rec(o.id)["state"] == "deal"}

    # ---------- placing an order for a deal ----------
    def placements_for(self, offer_id: str) -> list[dict]:
        return [p for p in self.store["placements"].values() if p["offerId"] == offer_id]

    def window(self, value: int, name: str) -> int:
        """A window as NESP records it: 0 means the deployment's default (read by name from the ABI)."""
        if value:
            return value
        return abi_read(self.rpc, self.env["nespArtifact"], self.nesp, f"DEFAULT_{name}_SEC", [])[0]

    def refusals(self, o: Offer, plan: dict) -> list[str]:
        """Why a careful buyer would not create this order. `force` places anyway."""
        out = []
        if o.id not in self.store["deals"]:
            out.append(f"offer {o.id} made no deal")
        live = [p for p in self.placements_for(o.id) if p["phase"] != "failed"]
        if live:
            out.append(f"this deal already has order(s) {[p['order'] and p['order']['orderId'] for p in live]}: "
                       "one deal, one order")
        owner = o.terms.agent_of(owner_role(o.listing))
        try:
            check_document(self.fetch(o.listing.uri), o.listing, owner)
        except ListingError as e:
            out.append(f"SPEC §6.3 listing check failed: {e}")
        total = sum(self.window(plan[k], n) for k, n in (("due", "DUE"), ("rev", "REV"), ("dis", "DIS")))
        if self.rpc.timestamp() + total > MAX_U48:
            out.append(f"windows sum to {total}: latest block time plus that exceeds 2^48-1, so the seller MUST "
                       "refuse the order (SPEC §6.3) and a dispute would lock the escrow (SPEC §9)")
        return out

    def op_place(self, body: dict) -> dict:
        oid = str(body["offerId"]).lower()
        force = bool(body.get("force"))
        with self.chain_lock:
            rec = self.offer_rec(oid)
            if rec is None:
                raise OpError(f"no offer {oid}")
            o = self.offer_of(rec)
            try:
                listing = ListingRef.parse(body["listing"]) if body.get("listing") else o.listing
            except FormatError as e:
                raise OpError(f"listing: {e}") from None
            agent = o.terms.client_agent
            plan = {"token": o.terms.token, "contractor": o.terms.contractor,
                    "amount": int(body["amount"]) if body.get("amount") is not None else o.terms.price,
                    "due": int(body.get("dueSec", o.terms.due)), "rev": int(body.get("revSec", o.terms.rev)),
                    "dis": int(body.get("disSec", o.terms.dis)), "forfeitPolicy": 0, "listing": listing.wire(),
                    "agent": agent.cli() if agent else None}
            why = self.refusals(o, plan)
            if why and not force:
                self.store.log("place.refused", oid, "; ".join(why))
                raise OpError("; ".join(why))
            intent = f"o{oid[2:14]}-{len(self.placements_for(oid)) + 1}"
            p = {"intent": intent, "offerId": oid, "plan": plan, "notify": body.get("notify", True) is not False,
                 "phase": "planned", "order": None, "registerTx": None, "notified": False, "reply": None,
                 "reasons": [f"forced past: {w}" for w in why]}
            with self.store.lock:
                self.store["placements"][intent] = p
                self.store.log("place.planned", oid, f"intent {intent}: {json.dumps(plan)}")
            return self.drive(p, body.get("crash"))

    def drive(self, p: dict, crash: str | None) -> dict:
        """Carry one placement forward from whatever phase it reached: create, register, notify."""
        if p["phase"] == "planned":
            self.create(p, crash)
        if p["phase"] == "created":
            self.register(p, crash)
        if p["phase"] == "registered" and p["notify"] and not p["notified"]:
            self.notify(p)
        return {"orderId": str(p["order"]["orderId"]), "notified": p["notified"], "reply": p["reply"]}

    def cli(self, args: list[str], crash: str | None = None) -> tuple[int, str]:
        argv = list(self.env["cli"]["argv"]) + args + [
            "--rpc", self.env["rpcUrl"], "--ravenport", self.ravenport, "--nesp", self.nesp,
            "--state-dir", str(self.state_dir / "cli")]
        env = {"RAVENPORT_KEY": self.wallet_key}
        if self.owner_key and self.owner_key != self.wallet_key:
            env["RAVENPORT_OWNER_KEY"] = self.owner_key
        if crash:
            env["RAVENPORT_FAULT"] = crash
        code, out, err = transport.cli(argv, sender=self.role, cwd=self.env["cli"]["cwd"], env=env)
        if crash and code == 86:
            os._exit(86)
        return code, (out + err).strip()

    def _save(self, p: dict, event: str, detail: str) -> None:
        with self.store.lock:
            self.store.log(event, p["offerId"], f"intent {p['intent']}: {detail}")

    def _cli_failed(self, p: dict, step: str, code: int, out: str, final_phase: str | None) -> OpError:
        tail = " | ".join(out.splitlines()[-3:])
        p["reasons"].append(f"CLI {step} exit {code} ({EXIT.get(code, '?')}): {tail}")
        if final_phase and code in (2, 3):
            p["phase"] = final_phase
        self._save(p, f"{step}.failed", p["reasons"][-1])
        return OpError(p["reasons"][-1] + ("" if code in (2, 3) else "; run resume later"))

    def intent_order(self, intent: str, crash: str | None) -> int | None:
        code, out = self.cli(["status", "--intent", intent, "--json"], crash)
        if code != 0:
            return None
        st = json.loads(out)
        return (st.get("order") or {}).get("orderId", st.get("orderId"))

    def create(self, p: dict, crash: str | None) -> None:
        plan = p["plan"]
        code, out = self.cli(["client", "create", "--intent", p["intent"], "--contractor", plan["contractor"],
                              "--token", "eth" if plan["token"] == ZERO_ADDR else plan["token"],
                              "--amount", str(plan["amount"]), "--due", str(plan["due"]), "--rev", str(plan["rev"]),
                              "--dis", str(plan["dis"]), "--forfeit-policy", str(plan["forfeitPolicy"])], crash)
        order_id = self.intent_order(p["intent"], crash)
        if order_id is None:
            raise self._cli_failed(p, "create", code, out, "failed")
        p["order"] = {"chainId": self.chain_id, "nesp": self.nesp, "orderId": int(order_id)}
        p["phase"] = "created"
        self._save(p, "order.created", f"order {order_id}")

    def register(self, p: dict, crash: str | None) -> None:
        plan, order_id = p["plan"], p["order"]["orderId"]
        listing = ListingRef.parse(plan["listing"])
        args = ["client", "register", "--intent", p["intent"], "--listing-kind", "service" if listing.kind == SERVICE
                else "demand", "--listing-uri", listing.uri, "--listing-hash", listing.content_hash]
        if plan["agent"]:
            args += ["--agent", plan["agent"]]
            if self.owner_key != self.wallet_key:
                args += ["--owner-key-env", "RAVENPORT_OWNER_KEY"]
        code, out = self.cli(args, crash)
        if code != 0:
            raise self._cli_failed(p, "register", code, out, "unregistered")
        p["registerTx"] = self.rpc.registered_tx(self.ravenport, self.nesp, order_id)
        p["phase"] = "registered"
        self._save(p, "order.registered", f"order {order_id} in tx {p['registerTx']}")

    def notify(self, p: dict) -> None:
        o = self.offer_of(self.offer_rec(p["offerId"]))
        endpoint = self.peer_endpoint(o)
        if endpoint is None:
            p["notify"] = False
            self._save(p, "notify.skipped", "the seller has no endpoint; it finds the order from OrderRegistered")
            return
        r = Registered(rand32(), o.terms.client_agent, o.id, p["order"]["orderId"], p["registerTx"])
        with self.store.lock:
            self._seen(r.id, "out", "ravenport.registered", "sent")
        delivered, reply = self.exchange(endpoint, r.wire(), self.offer_rec(o.id)["contextId"], timeout=180)
        p["notified"], p["reply"] = delivered, reply
        self._save(p, "notified" if delivered else "notify.unanswered", f"registered {r.id} for order "
                                                                         f"{p['order']['orderId']}")

    def find_placement(self, order_id: int) -> dict:
        for p in self.store["placements"].values():
            if p["order"] and p["order"]["orderId"] == order_id:
                return p
        raise OpError(f"order {order_id} was not placed by me")

    def op_notify(self, body: dict) -> dict:
        with self.chain_lock:
            p = self.find_placement(int(body["orderId"]))
            if p["phase"] != "registered":
                raise OpError(f"order {body['orderId']} is not registered ({p['phase']})")
            p["notify"], p["notified"] = True, False
            self.notify(p)
            return {"notified": p["notified"], "reply": p["reply"]}

    # ---------- cancel (compensation, SPEC §6.4) ----------
    def op_cancel(self, body: dict) -> dict:
        order_id = int(body["orderId"])
        key = f"{self.chain_id}:{self.nesp}:{order_id}"
        with self.chain_lock:
            c = self.store["cancels"].get(key)
            if c is None or (self.rpc.tx_receipt(c["hash"]) or {}).get("status") == "0x0":
                data = abi_calldata(self.env["nespArtifact"], "cancelOrder", [order_id])
                try:
                    raw, tx_hash, _ = self.rpc.sign_call(self.wallet_key, self.nesp, data)
                except RpcError as e:
                    raise OpError(f"cancel of order {order_id} would revert: {e} {e.data or ''}") from None
                c = {"raw": raw, "hash": tx_hash}
                with self.store.lock:
                    self.store["cancels"][key] = c
                    self.store.save()
            receipt = self.rpc.broadcast_and_wait(c["raw"], c["hash"])
            if receipt is None:
                raise OpError(f"cancel tx {c['hash']} not mined yet; run resume")
            if receipt["status"] != "0x1":
                raise OpError(f"cancel tx {c['hash']} reverted")
            state = self.rpc.get_order(self.nesp, order_id).state_name
            self.store.log("order.cancelled", None, f"order {order_id} in tx {c['hash']}: {state}")
            return {"txHash": c["hash"], "state": state}

    # ---------- resume after a restart ----------
    def op_resume(self, body: dict) -> dict:
        done = []
        with self.chain_lock:
            code, out = self.cli(["resume"])
            done.append({"what": "cli resume", "exit": code, "detail": " | ".join(out.splitlines()[-4:])})
            for p in list(self.store["placements"].values()):
                unfinished = p["phase"] in ("planned", "created") or (
                    p["phase"] == "registered" and p["notify"] and not p["notified"])
                if not unfinished:
                    continue
                entry = {"what": "place", "offerId": p["offerId"], "intent": p["intent"]}
                try:
                    entry.update(self.drive(p, None))
                except OpError as e:
                    entry["error"] = str(e)
                entry["phase"] = p["phase"]
                done.append(entry)
            for key, c in self.store["cancels"].items():
                if self.rpc.tx_receipt(c["hash"]) is None:
                    receipt = self.rpc.broadcast_and_wait(c["raw"], c["hash"])
                    done.append({"what": "cancel", "order": key, "txHash": c["hash"],
                                 "mined": receipt is not None})
        self.store.log("resume", None, json.dumps(done))
        return {"done": done}

    # ---------- the state record ----------
    def chain_status(self, order_id: int) -> str:
        try:
            o = self.rpc.get_order(self.nesp, order_id)
            if not o.exists:
                return "unknown"
            if o.state != 0:
                return o.state_name.lower()
            reg = self.rpc.registration(self.ravenport, self.nesp, order_id)
            if int(reg["listingDigest"], 16) == 0:
                return "created"
            return "bound" if reg["contractorBound"] else "registered"
        except RpcError as e:
            return f"unreadable: {e}"

    def orders_view(self) -> list[dict]:
        out = []
        for p in self.store["placements"].values():
            if not p["order"]:
                continue
            k = p["order"]
            out.append({"orderId": str(k["orderId"]), "offerId": p["offerId"], "status": self.chain_status(k["orderId"]),
                        "reasons": p["reasons"], "chainId": k["chainId"], "nesp": k["nesp"], "intent": p["intent"],
                        "phase": p["phase"], "notified": p["notified"], "registerTx": p["registerTx"]})
        return out


__all__ = ["Buyer", "NESP_STATES"]
