"""The contractor's order checks (SPEC §6.3, negotiation §5) and the chain steps after them (SPEC §6.2 steps 7-9).

`facts` is the only reader of the chain; `CHECKS` is the whole decision as a table of pure predicates over
(facts, deal); `Orders.advance` runs the table, claims the deal, and drives bind and accept through the CLI.
Order records move new -> waiting | refused | claimed -> bound -> accepted, and every step re-reads the chain,
so advancing again after a crash converges.
"""

import json
import os
import threading
from dataclasses import dataclass

import transport

from .chain import STATES, Bound, NespOrder, Registration
from .codec import UINT48_MAX, ZERO32, ZERO_ADDR, Offer
from .negotiation import Negotiation
from .store import order_key

WAIT, FINAL = "wait", "final"
ROLE_CONTRACTOR = 1


@dataclass(frozen=True)
class Facts:
    key: str
    chain_id: int
    nesp: str
    order_id: int
    order: NespOrder
    reg: Registration
    contractor_bounds: tuple[Bound, ...]
    accepted: bool
    now: int
    supported_nesp: str
    me: str


@dataclass(frozen=True)
class Deal:
    offer_id: str
    offer: Offer
    claimed_by: str | None


def _windows(f: Facts) -> tuple[int, int, int]:
    """The windows getOrder records. Deal windows are > 0 (negotiation §3.2), so they compare as plain values."""
    return f.order.due, f.order.rev, f.order.dis


def _deal_windows(d: Deal) -> tuple[int, int, int]:
    return d.offer.terms.due, d.offer.terms.rev, d.offer.terms.dis


def _client_agent(f: Facts, d: Deal) -> str | None:
    want = d.offer.terms.client_agent
    have = None if f.reg.client_registry == ZERO_ADDR else (f.reg.client_registry, f.reg.client_agent_id)
    if want is not None and want.chain_id != f.chain_id:
        return f"terms.clientAgent is on chain {want.chain_id}"
    if have == (None if want is None else (want.registry, want.agent_id)):
        return None
    return f"registered client agent {have or 'none'}, deal says {want.registry_str + '/' + str(want.agent_id) if want else 'none'}"


def _contractor_binding(f: Facts, d: Deal) -> str | None:
    want = d.offer.terms.contractor_agent
    bound = [(b.registry, b.agent_id) for b in f.contractor_bounds]
    if want is None:
        return None if not f.reg.contractor_bound and not bound else f"a contractor agent is bound ({bound}) but the deal has none"
    other = [b for b in bound if b != (want.registry, want.agent_id)]
    return f"another contractor agent is bound: {other}" if other else None


# (code, kind, needs a registration, predicate -> failure detail or None)
CHECKS = [
    ("order", FINAL, False, lambda f, d: None if f.order.exists else f"NESP has no order {f.order_id}"),
    ("nesp", FINAL, False, lambda f, d: None if (d.offer.terms.nesp.chain_id, d.offer.terms.nesp.address) == (f.chain_id, f.nesp)
     and f.nesp == f.supported_nesp else f"order key nesp {f.nesp}, deal {d.offer.terms.nesp}, Ravenport supports {f.supported_nesp}"),
    ("registered", WAIT, False, lambda f, d: None if f.reg.registered else "not registered on the official Ravenport proxy"),
    ("listing", FINAL, True, lambda f, d: None if f.reg.listing_digest == d.offer.listing.digest() else
     f"registered listingDigest {f.reg.listing_digest}, the deal's listing has {d.offer.listing.digest()}"),
    ("client", FINAL, False, lambda f, d: None if f.order.client == d.offer.terms.client else
     f"order client {f.order.client}, deal {d.offer.terms.client}"),
    ("contractor", FINAL, False, lambda f, d: None if f.order.contractor == d.offer.terms.contractor == f.me else
     f"order contractor {f.order.contractor}, deal {d.offer.terms.contractor}, me {f.me}"),
    ("token", FINAL, False, lambda f, d: None if f.order.token == d.offer.terms.token else
     f"order token {f.order.token}, deal {d.offer.terms.token}"),
    ("state", FINAL, False, lambda f, d: None if f.order.state == 0 else f"order is {STATES[f.order.state]}, not Initialized"),
    ("fee", FINAL, False, lambda f, d: None if f.order.fee_recipient == ZERO_ADDR and f.order.fee_bps == 0 else
     f"feeRecipient {f.order.fee_recipient}, feeBps {f.order.fee_bps}"),
    ("windows", FINAL, False, lambda f, d: None if _windows(f) == _deal_windows(d) else
     f"order windows {_windows(f)}, deal {_deal_windows(d)}"),
    ("overflow", FINAL, False, lambda f, d: None if f.now + sum(_windows(f)) <= UINT48_MAX else
     f"latest block time {f.now} + dueSec + revSec + disSec {sum(_windows(f))} exceeds 2^48-1 (SPEC §6.3)"),
    ("client-agent", FINAL, True, _client_agent),
    ("contractor-binding", FINAL, False, _contractor_binding),
    ("escrow", WAIT, False, lambda f, d: None if f.order.escrow >= d.offer.terms.price else
     f"escrow {f.order.escrow} < price {d.offer.terms.price}"),
    ("one-order", FINAL, False, lambda f, d: None if d.claimed_by in (None, f.key) else
     f"the deal already has order {d.claimed_by}"),
]


def evaluate(f: Facts, d: Deal) -> tuple[str, list[str]]:
    """go | waiting | refused, with one reason per failing check."""
    failed = [(code, kind, why) for code, kind, needs_reg, test in CHECKS
              if not (needs_reg and not f.reg.registered) and (why := test(f, d)) is not None]
    reasons = [f"{code}: {why}" for code, _, why in failed]
    if not failed:
        return "go", []
    return ("refused" if any(kind == FINAL for _, kind, _ in failed) else "waiting"), reasons


class Stop(Exception):
    """A chain step did not reach its goal; the message says why."""


class Orders:
    def __init__(self, neg: Negotiation, env: dict, state_dir: str):
        self.neg, self.store, self.chain, self.me = neg, neg.store, neg.chain, neg.me
        self.env, self.ravenport = env, env["contracts"]["ravenport"].lower()
        self.cli_dir = os.path.join(state_dir, "cli")
        self.lock = threading.Lock()

    # ---------- facts ----------

    def facts(self, key: str) -> Facts:
        chain_id, nesp, oid = key.split(":")
        oid = int(oid)
        bounds = tuple(b for b in self.chain.agent_bounds(self.ravenport, nesp, oid) if b.role == ROLE_CONTRACTOR)
        return Facts(key, int(chain_id), nesp, oid, self.chain.order(nesp, oid),
                     self.chain.registration(self.ravenport, nesp, oid), bounds, self.chain.accepted(nesp, oid),
                     self.chain.timestamp(), self.chain.supported_nesp(self.ravenport),
                     self.me.wallet)

    def deals(self) -> list[Deal]:
        out = []
        for rid, rec in self.store.msgs.items():
            if rec["type"] == "ravenport.offer" and rec["status"] == "deal":
                o = self.neg.offer(rec)
                if o.terms.contractor == self.me.wallet:
                    out.append(Deal(rid, o, rec.get("orderKey")))
        return sorted(out, key=lambda d: self.store.msgs[d.offer_id].get("dealAt") or self.store.msgs[d.offer_id]["t"])

    def resolve(self, rec: dict, f: Facts) -> tuple[Deal | None, str | None]:
        """(the deal an order answers, None), or (None, why to wait for the registered notice).

        The deal its registered notice named; else the deal this order already claimed; else (negotiation §3.5)
        among this client's deals on the registered listing that have no order yet and match the order (no final
        check fails), the earliest concluded whose checks all pass. If those deals differ in taskHash the seller
        must not choose. With no match, the first candidate is returned, to report why it fails."""
        deals = self.deals()
        named = [d for d in deals if d.offer_id == rec.get("noticeOfferId")]
        if named:
            return named[0], None
        cands = [d for d in deals if d.offer.terms.client == f.order.client
                 and (not f.reg.registered or d.offer.listing.digest() == f.reg.listing_digest)]
        if mine := [d for d in cands if d.claimed_by == f.key]:
            return mine[0], None
        free = [d for d in cands if d.claimed_by is None]
        matching = [d for d in free if evaluate(f, d)[0] != "refused"]
        if len({d.offer.task_hash or ZERO32 for d in matching}) > 1:
            return None, (f"task: {len(matching)} deals of mine match order {f.order_id} but their taskHash differ; "
                          "waiting for the registered notice (negotiation §3.5)")
        for d in matching:
            if evaluate(f, d)[0] == "go":
                return d, None
        return next(iter(matching + free + cands), None), None

    # ---------- the CLI ----------

    def cli(self, args: list[str], key_env: dict, crash: str | None) -> tuple[int, str]:
        common = ["--rpc", self.env["rpcUrl"], "--ravenport", self.env["contracts"]["ravenport"],
                  "--state-dir", self.cli_dir, "--from-block", "0", "--wait", "60"]
        env = dict(key_env)
        if crash:
            env["RAVENPORT_FAULT"] = crash
        code, out, err = transport.cli(self.env["cli"]["argv"] + args + common, sender=self.me.role,
                                       cwd=self.env["cli"]["cwd"], env=env)
        if crash and code == 86:
            os._exit(86)
        return code, (out + err).strip()

    def _wallet_env(self) -> dict:
        return {"RAVENPORT_KEY": self.me.wallet_key}

    # ---------- the flow ----------

    def _set(self, key: str, **fields) -> dict:
        with self.store.lock:
            rec = self.store.orders[key]
            rec.update(fields)
            self.store.save()
            return rec

    def advance(self, key: str, take_crash=lambda: None) -> dict:
        """Check one order and, if it passes, bind and accept it. Safe to call again at any point."""
        with self.lock:
            with self.store.lock:
                chain_id, nesp, oid = key.split(":")
                rec = self.store.orders.setdefault(key, {"chainId": int(chain_id), "nesp": nesp, "orderId": oid,
                                                         "offerId": None, "status": "new", "reasons": [],
                                                         "binding": None})
                self.store.save()
            try:
                return self._advance(key, rec, take_crash)
            except Exception as e:  # a chain read failed; keep the order open
                self.store.log("order-error", None, f"{key}: {e!r}")
                return {"accepted": False, "reasons": [f"error: {e!r}"], "offerId": rec.get("offerId")}

    def _result(self, rec: dict) -> dict:
        return {"accepted": rec["status"] == "accepted", "reasons": rec["reasons"], "offerId": rec.get("offerId")}

    def _advance(self, key: str, rec: dict, take_crash) -> dict:
        f = self.facts(key)
        if f.accepted and f.order.exists and f.order.contractor == self.me.wallet:
            if rec["status"] != "accepted":
                self._set(key, status="accepted", reasons=[])
                self.store.log("order-accepted", None, f"{key}: found accepted on NESP")
            return self._result(rec)
        deal, wait = self.resolve(rec, f)
        if wait is not None:
            verdict, reasons = "waiting", [wait]
        elif deal is None:
            reasons = [f"deal: no deal of mine matches order {f.order_id} (client {f.order.client}, "
                       f"registered listingDigest {f.reg.listing_digest})"]
            verdict = "refused"
        else:
            verdict, reasons = evaluate(f, deal)
        if verdict != "go":
            self._set(key, status=verdict, reasons=reasons, offerId=deal.offer_id if deal else rec.get("offerId"))
            self.store.log(f"order-{verdict}", deal.offer_id if deal else None, f"{key}: " + "; ".join(reasons))
            return self._result(rec)
        with self.store.lock:
            self.store.msgs[deal.offer_id]["orderKey"] = key
            self._set(key, status="claimed", reasons=[], offerId=deal.offer_id)
        self.store.log("order-claimed", deal.offer_id, f"{key}: checks passed")
        crash = take_crash()
        try:
            self._chain_steps(key, rec, deal, f, crash)
        except Stop as stop:
            self._release_if_untouched(key, deal)
            self._set(key, reasons=[str(stop)])
            self.store.log("order-stopped", deal.offer_id, f"{key}: {stop}")
        return self._result(rec)

    def _chain_steps(self, key: str, rec: dict, deal: Deal, f: Facts, crash: str | None) -> None:
        agent, listing = deal.offer.terms.contractor_agent, deal.offer.listing
        order_args = ["--order-id", str(f.order_id), "--nesp", f.nesp]
        if agent is not None and not self._bound_by_me(f, agent):
            if rec.get("binding") is None:
                code, out = self.cli(["owner", "sign-binding", "--role", "contractor", "--agent", agent.cli(),
                                      "--wallet", self.me.wallet, "--listing-kind", ("service", "demand")[listing.kind],
                                      "--listing-uri", listing.uri, "--listing-hash", listing.content_hash,
                                      "--key-env", "RAVENPORT_OWNER_KEY", *order_args],
                                     {"RAVENPORT_OWNER_KEY": self.me.owner_key}, crash)
                line = next((x for x in out.splitlines() if x.startswith("{")), None)
                if code != 0 or line is None:
                    raise Stop(f"sign-binding: exit {code}: {out[-400:]}")
                b = json.loads(line)
                self._set(key, binding={"nonce": b["nonce"], "signature": b["signature"]})
            bind = ["contractor", "bind", "--agent", agent.cli(), "--listing-kind", ("service", "demand")[listing.kind],
                    "--listing-uri", listing.uri, "--listing-hash", listing.content_hash, *order_args]
            if rec.get("binding"):
                bind += ["--signature", rec["binding"]["signature"], "--binding-nonce", rec["binding"]["nonce"]]
            code, out = self.cli(bind, self._wallet_env(), crash)
            after = self.facts(key)
            if not self._bound_by_me(after, agent):
                self._set(key, status="refused" if code in (2, 3) else "claimed")
                raise Stop(f"bind: exit {code}: {out[-400:]}")
            self.store.log("order-bound", deal.offer_id, f"{key}: AgentBound role 1 for {agent.cli()}")
        if agent is not None:
            self._set(key, status="bound")
        code, out = self.cli(["contractor", "accept", *order_args] + (["--agent", agent.cli()] if agent else ["--no-agent"]),
                             self._wallet_env(), crash)
        after = self.facts(key)
        if after.accepted and after.order.state != 0:
            self._set(key, status="accepted", reasons=[])
            self.store.log("order-accepted", deal.offer_id, f"{key}: accepted on NESP")
            return
        if code in (2, 3):
            self._set(key, status="refused")
        raise Stop(f"accept: exit {code}: {out[-400:]}")

    def _bound_by_me(self, f: Facts, agent) -> bool:
        """SPEC §6.3: contractorBound is true and the official proxy emitted role-1 AgentBound for our agent."""
        return f.reg.contractor_bound and any((b.registry, b.agent_id, b.wallet) == (agent.registry, agent.agent_id, self.me.wallet)
                                              for b in f.contractor_bounds)

    def _release_if_untouched(self, key: str, deal: Deal) -> None:
        """negotiation §5 forbids a second order only after this one was bound or accepted."""
        f = self.facts(key)
        agent = deal.offer.terms.contractor_agent
        if not f.accepted and not (agent and self._bound_by_me(f, agent)):
            with self.store.lock:
                if self.store.msgs[deal.offer_id].get("orderKey") == key:
                    self.store.msgs[deal.offer_id]["orderKey"] = None
                    self.store.save()

    # ---------- control ops ----------

    def check(self, order_id: int, take_crash) -> dict:
        key = self._key_for(order_id)
        return self.advance(key, take_crash)

    def _key_for(self, order_id: int) -> str:
        for key, rec in self.store.orders.items():
            if rec["orderId"] == str(order_id):
                return key
        return order_key(self.chain.chain_id, self.neg.supported_nesp, order_id)

    def scan(self, take_crash) -> list[dict]:
        out = []
        for oid in self.chain.orders_for_contractor(self.neg.supported_nesp, self.me.wallet):
            key = order_key(self.chain.chain_id, self.neg.supported_nesp, oid)
            rec = self.store.orders.get(key)
            if rec and rec["status"] in ("accepted", "refused"):
                continue
            r = self.advance(key, take_crash)
            out.append({"orderId": str(oid), **r})
        return out

    def resume(self) -> list[dict]:
        done = []
        code, out = self.cli(["resume"], self._wallet_env(), None)
        done.append({"cli": "resume", "exit": code, "output": out[-600:]})
        for key, rec in list(self.store.orders.items()):
            if rec["status"] in ("accepted", "refused"):
                continue
            r = self.advance(key)
            done.append({"orderId": rec["orderId"], "status": self.store.orders[key]["status"], **r})
        return done
