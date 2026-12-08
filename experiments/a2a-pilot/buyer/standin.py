"""Test stand-in for the seller and the bidder, written from the spec for the buyer's self-test only.

PY -m buyer.standin --env ENV --role seller|bidder. It serves the subset of control-api.md the self-test uses:
policy, bid, accept, decline, check, scan, resume, state, digest. The seller checks an order as negotiation §5 and
SPEC §6.3 require, then binds (owner key signs the AgentBinding through the CLI) and accepts through the CLI.
"""

import argparse
import json
import os
import sys
import threading
import time
import uuid

import transport

from .chain import RpcError, word
from .listings import ListingError, ListingSpec, Published, a2a_endpoint, verify_listing
from .model import DEMAND, SERVICE, ZERO32, ZERO_ADDR, Agent, FormatError, ListingRef, Offer, Registered, Terms, uint256
from .negotiation import OpError, Party, now

ORDER_REGISTERED_TOPIC = "0x3ac1df4dd8ff70ba13def2e7cc17b770ce99fa0152f46df3d53550969aa63d55"
MAX_U48 = 2**48 - 1


def seller_specs(env: dict) -> list[ListingSpec]:
    big = 140737488355328
    return [ListingSpec("svc-eth", SERVICE, 10**15, ZERO_ADDR, 3600, 3600, 600),
            ListingSpec("svc-erc20", SERVICE, 5 * 10**18, env["contracts"]["token"], 0, 0, 0),
            ListingSpec("svc-erc20-timed", SERVICE, 5 * 10**18, env["contracts"]["token"], 7200, 7200, 1200),
            ListingSpec("svc-long", SERVICE, 10**15, ZERO_ADDR, big, big, big)]


class Standin(Party):
    side = "contractor"

    def __init__(self, env: dict, role: str):
        me = env["parties"][role]
        published = None
        if me["agentId"] is not None:
            agent = Agent(env["chainId"], env["contracts"]["identityRegistry"].lower(), int(me["agentId"]))
            published = Published(agent, me["ownerKey"], me["baseUrl"], env["contracts"]["nesp"], role,
                                  seller_specs(env))
        super().__init__(env, role, published)
        self.specs = {s.name: s for s in seller_specs(env)}
        self.policy = {}
        self.lock = threading.Lock()
        self.tls = threading.local()
        self.store.data.setdefault("orders", {})

    # ---------- offers on my service listings ----------
    def op_policy(self, body: dict) -> dict:
        self.policy = dict(body)
        return {"policy": self.policy}

    def my_listing(self, ref: ListingRef) -> ListingSpec | None:
        if self.published is None:
            return None
        return next((self.specs[n] for n, r in self.published.refs.items() if r == ref), None)

    def answer_offer(self, o: Offer) -> dict | None:
        spec = self.my_listing(o.listing)
        if spec is None:
            return None
        t = o.terms
        if (t.token, t.due, t.rev, t.dis, t.contractor_agent) != (spec.token.lower(), spec.due, spec.rev, spec.dis,
                                                                   self.agent):
            self.offer_rec(o.id)["state"] = "declined"
            return self.new_decline(o.id, o, "terms do not match my listing").wire()
        if t.price >= int(self.policy.get("minPrice") or spec.price):
            return self.new_accept(o, "deal").wire()
        if self.policy.get("onLow", "counter") == "counter":
            rec = self.offer_rec(o.id)
            counter = self.new_offer(o.listing, Terms(**{**t.__dict__, "price": spec.price}),
                                     now() + int(self.policy.get("counterExpiresIn") or 60), rec["contextId"],
                                     reply_to=o.id, task_hash=o.task_hash)
            return counter.wire()
        self.offer_rec(o.id)["state"] = "declined"
        return self.new_decline(o.id, o, "price below my minimum").wire()

    # ---------- bidding on a demand ----------
    def op_bid(self, body: dict) -> dict:
        try:
            agent = Agent.parse(body["agent"], "agent")
        except FormatError as e:
            raise OpError(str(e)) from None
        reg = self.rpc.token_uri(agent.registry, agent.agent_id)
        demands = json.loads(self.fetch(reg)).get("demands") or []
        if not demands:
            raise OpError("the agent publishes no demand")
        try:
            listing = verify_listing(self.rpc, self.official_nesp(), agent, demands[0]["endpoint"], DEMAND, self.fetch)
        except ListingError as e:
            raise OpError(f"demand not verified: {e}") from None
        mine = self.agent if body.get("withAgent", True) and self.agent is not None else None
        terms = Terms(listing.chain_id, listing.nesp, listing.token, uint256(str(body["price"]), "price"), listing.due,
                      listing.rev, listing.dis, self.rpc.agent_wallet(agent.registry, agent.agent_id), self.wallet,
                      agent, mine)
        context = str(uuid.uuid4())
        o = self.new_offer(listing.ref, terms, now() + int(body["expiresIn"]), context)
        _, reply = self.exchange(a2a_endpoint(self.rpc, agent, self.fetch), o.wire(), context)
        return {"offer": o.wire(), "reply": reply, "deal": self.offer_rec(o.id)["state"] == "deal"}

    # ---------- orders ----------
    def _on_registered(self, r: Registered, obj: dict, context: str) -> dict | None:
        deal = self.store["deals"].get(r.reply_to)
        if deal is None:
            return self._not_received(r.id, "ravenport.registered", f"replyTo {r.reply_to} is no deal of mine")
        if (why := self._from_error(r, self.offer_of({"msg": deal["offer"]}))) is not None:
            return self._not_received(r.id, "ravenport.registered", why)
        self._seen(r.id, "in", "ravenport.registered", "received")
        self.store.log("registered", r.id, f"order {r.order_id} for deal {r.reply_to}")
        self.tls.pending.append((r.order_id, r.reply_to))
        return None

    def handle_a2a(self, body: bytes) -> bytes:
        """Answer, then run the order checks a registered message asked for before the response leaves."""
        self.tls.pending = []
        out = super().handle_a2a(body)
        for order_id, offer_id in self.tls.pending:
            self._check_quietly(order_id, offer_id)
        return out

    def _check_quietly(self, order_id: int, offer_id: str) -> None:
        try:
            self.check(order_id, offer_id)
        except Exception as e:  # noqa: BLE001 - logged for the test to read
            self.store.log("check.error", None, f"order {order_id}: {e}")

    def deal_reasons(self, order_id: int, deal: dict) -> list[str]:
        o = self.offer_of({"msg": deal["offer"]})
        t, why = o.terms, []
        reg = self.rpc.registration(self.ravenport, self.nesp, order_id)
        digest = self.rpc.call(self.ravenport, "listingDigest((uint8,string,bytes32))", ["(uint8,string,bytes32)"],
                               [(o.listing.kind, o.listing.uri, bytes.fromhex(o.listing.content_hash[2:]))],
                               ["bytes32"])[0]
        if int(reg["listingDigest"], 16) == 0 or reg["listingDigest"] != "0x" + digest.hex():
            why.append("not registered with the deal's listing")
        g = self.rpc.get_order(self.nesp, order_id)
        if (g.client, g.contractor, g.tokenAddr) != (t.client, t.contractor, t.token):
            why.append("parties or token differ")
        if g.state != 0:
            why.append(f"order is {g.state_name}")
        if int(g.feeRecipient, 16) or g.feeBps:
            why.append("fee is not zero")
        want = (t.due, t.rev, t.dis)
        if (g.dueSec, g.revSec, g.disSec) != want:
            why.append(f"windows {(g.dueSec, g.revSec, g.disSec)} differ from the deal's {want}")
        if self.rpc.timestamp() + g.dueSec + g.revSec + g.disSec > MAX_U48:
            why.append("windows overflow uint48 (SPEC §6.3)")
        registered = Agent(t.chain_id, reg["clientRegistry"], reg["clientAgentId"]) if int(reg["clientRegistry"], 16) else None
        if registered != t.client_agent:
            why.append("registered client agent differs from terms.clientAgent")
        if g.escrow < t.price:
            why.append(f"escrow {g.escrow} below price {t.price}")
        for oid, rec in self.store["orders"].items():
            if rec["offerId"] == o.id and int(oid) != order_id and rec.get("accepted"):
                why.append(f"deal already served by order {oid}")
        return why

    def served(self, offer_id: str) -> bool:
        return any(rec["offerId"] == offer_id and rec["accepted"] for rec in self.store["orders"].values())

    def check(self, order_id: int, offer_id: str | None = None) -> dict:
        """Judge an order against the deal its registered message named. Without one, negotiation §3.5: the
        earliest (by my deal time) of the deals that have no order yet and match the order, unless their
        taskHash values differ; then wait for the registered notice."""
        crash = self.policy.pop("crash", None)
        with self.lock:
            judged = []
            deals = sorted(self.store["deals"].items(), key=lambda kv: kv[1]["t"])
            for oid, deal in deals:
                if deal["offer"]["terms"]["contractor"].lower() != self.wallet or offer_id not in (None, oid):
                    continue
                if offer_id is None and self.served(oid):
                    continue
                judged.append((oid, self.deal_reasons(order_id, deal)))
            matching = [oid for oid, why in judged if not why]
            tasks = {self.store["deals"][oid]["offer"].get("taskHash") or ZERO32 for oid in matching}
            if offer_id is None and len(tasks) > 1:
                result = {"accepted": False, "offerId": None,
                          "reasons": [f"deals {matching} match the order but their taskHash differ: waiting for "
                                      "the registered notice (negotiation §3.5)"]}
            elif matching:
                result = self.bind_and_accept(order_id, matching[0], crash)
            elif judged:
                oid, why = min(judged, key=lambda j: len(j[1]))
                result = {"accepted": False, "reasons": why, "offerId": oid}
            else:
                result = {"accepted": False, "reasons": ["no deal of mine"], "offerId": None}
            with self.store.lock:
                self.store["orders"][str(order_id)] = {"offerId": result["offerId"], "accepted": result["accepted"],
                                                       "reasons": result["reasons"], "t": time.time()}
                self.store.log("check", None, f"order {order_id}: {json.dumps(result)}")
            return result

    def cli(self, args: list[str], crash: str | None) -> tuple[int, str]:
        argv = list(self.env["cli"]["argv"]) + args + ["--rpc", self.env["rpcUrl"], "--ravenport", self.ravenport,
                                                       "--state-dir", str(self.state_dir / "cli")]
        env = {"RAVENPORT_KEY": self.wallet_key}
        if self.owner_key:
            env["RAVENPORT_OWNER_KEY"] = self.owner_key
        if crash:
            env["RAVENPORT_FAULT"] = crash
        code, out, err = transport.cli(argv, sender=self.role, cwd=self.env["cli"]["cwd"], env=env)
        if crash and code == 86:
            os._exit(86)
        return code, (out + err).strip()

    def bind_and_accept(self, order_id: int, offer_id: str, crash: str | None) -> dict:
        o = self.offer_of({"msg": self.store["deals"][offer_id]["offer"]})
        agent = o.terms.contractor_agent
        if agent is not None:
            code, out = self.cli(["contractor", "bind", "--order-id", str(order_id), "--agent", agent.cli(),
                                  "--listing-kind", "service" if o.listing.kind == SERVICE else "demand",
                                  "--listing-uri", o.listing.uri, "--listing-hash", o.listing.content_hash,
                                  "--owner-key-env", "RAVENPORT_OWNER_KEY"], crash)
            if code != 0:
                return {"accepted": False, "reasons": [f"bind exit {code}: {out.splitlines()[-1:]}"], "offerId": offer_id}
        code, out = self.cli(["contractor", "accept", "--order-id", str(order_id)]
                             + ([] if agent else ["--no-agent"]), crash)
        if code != 0:
            return {"accepted": False, "reasons": [f"accept exit {code}: {out.splitlines()[-1:]}"], "offerId": offer_id}
        return {"accepted": True, "reasons": [], "offerId": offer_id}

    def op_check(self, body: dict) -> dict:
        return self.check(int(body["orderId"]))

    def op_scan(self, body: dict) -> dict:
        out = []
        for log in self.rpc.logs(self.ravenport, [ORDER_REGISTERED_TOPIC, None, word(self.nesp)]):
            order_id = int(log["topics"][1], 16)
            if str(order_id) in self.store["orders"]:
                continue
            if self.rpc.get_order(self.nesp, order_id).contractor != self.wallet:
                continue
            r = self.check(order_id)
            out.append({"orderId": str(order_id), "accepted": r["accepted"], "reasons": r["reasons"]})
        return {"orders": out}

    def op_resume(self, body: dict) -> dict:
        code, out = self.cli(["resume"], None)
        return {"done": [{"what": "cli resume", "exit": code}]}

    def orders_view(self) -> list[dict]:
        return [{"orderId": k, "offerId": v["offerId"], "status": "accepted" if v["accepted"] else "refused",
                 "reasons": v["reasons"]} for k, v in self.store["orders"].items()]


def main() -> int:
    p = argparse.ArgumentParser(prog="standin")
    p.add_argument("--env", required=True)
    p.add_argument("--role", required=True, choices=["seller", "bidder"])
    a = p.parse_args()
    with open(a.env) as f:
        env = json.load(f)
    party = Standin(env, a.role)
    transport.serve(env["parties"][a.role]["port"], party.handle)
    print(f"stand-in {a.role} serving", flush=True)
    threading.Event().wait()
    return 0


if __name__ == "__main__":
    sys.exit(main())


__all__ = ["Standin", "RpcError"]
