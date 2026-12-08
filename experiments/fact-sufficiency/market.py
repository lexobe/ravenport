"""Agent-based market that emits the recorded on-chain logs, plus attacker strategies.

Each lifecycle step follows NESPCore at 9fadae7: who may call it, in which state, and which
events it emits in which order. Every step is one transaction. Attacker transactions are
counted in `Spend.actions` so cost can be recomputed for any gas price.
"""

import math
import random
from collections import Counter
from dataclasses import dataclass, field

from facts import ZERO, Log

DAY = 86_400
REG = "0xREG8004"
NESP = "0xNESP"
RAVENPORT = "0xRAVENPORT"
TOKEN = "0xUSDC"
WINDOWS = (7 * DAY, 3 * DAY, 7 * DAY)  # dueSec, revSec, disSec

HONEST = dict(
    n_sellers=80,
    n_buyers=320,
    days=60,
    buy_rate=0.10,  # orders per buyer per day, before the per-buyer lognormal multiplier
    buyer_bind_agent=0.7,
    seller_also_buys=0.1,
    p_repeat=0.4,
    median_price_cents=4000,
)


@dataclass(frozen=True)
class Party:
    wallet: str
    agent: int | None = None
    owner: str | None = None

    @property
    def key(self) -> str | None:
        return None if self.agent is None else f"{REG}:{self.agent}"


# USD per unit at the central gas point, from the attack-cost workstream: Base fork at block
# 67112655, L2 base fee 5,001,180 wei, ETH at $1469.30, L1 data fee included. The sweep scales
# every unit by one multiplier. Units marked estimate were not measured by that workstream.
UNIT_USD = {
    "wash_order_same_owner": (0.0030, "measured: settled order between two wallets of one owner"),
    "wash_order_distinct_owner": (0.0040, "measured: settled order behind distinct owners"),
    "wash_order_unbound": (0.0030, "estimate: one agent slot, priced as the two-slot same-owner order"),
    "mint_agent": (0.0018, "measured: one new 8004 identity"),
    "honest_lifecycle": (0.0042, "measured: honest ETH lifecycle"),
    "seller_forced_forfeit": (0.0012, "measured: accept, dispute, stay silent"),
    "zero_escrow_forfeit": (0.0042, "estimate: place with amount 0 plus a seller-forced forfeit, priced as one lifecycle"),
    "grief_order": (0.0042, "estimate: place, dispute, exit; priced as one honest lifecycle"),
    "fund_wallet": (0.000154, "estimate: 21000 gas at the measured base fee, L1 data fee excluded"),
}
GAS_SWEEP = (0.1, 0.3, 1.0, 3.0, 10.0, 100.0, 1000.0)  # multipliers of the central point


@dataclass
class Spend:
    units: Counter = field(default_factory=Counter)
    escrow_burned: int = 0  # cents lost to forfeits
    paid_to_honest: int = 0  # cents paid to parties outside the attacker
    capital_cent_seconds: float = 0.0  # escrow x lock time, for the time value of capital

    def add(self, other: "Spend"):
        self.units.update(other.units)
        self.escrow_burned += other.escrow_burned
        self.paid_to_honest += other.paid_to_honest
        self.capital_cent_seconds += other.capital_cent_seconds

    def gas_usd(self, mult: float = 1.0) -> float:
        return sum(n * UNIT_USD[u][0] for u, n in self.units.items()) * mult

    def usd(self, mult: float = 1.0, apr: float = 0.05) -> float:
        capital = self.capital_cent_seconds * apr / (365 * DAY)
        return self.gas_usd(mult) + (self.escrow_burned + self.paid_to_honest + capital) / 100

    def as_dict(self):
        return dict(units=dict(sorted(self.units.items())), gas_usd_central=round(self.gas_usd(), 6),
                    escrow_burned_usd=self.escrow_burned / 100, paid_to_honest_usd=self.paid_to_honest / 100,
                    capital_usd_days=round(self.capital_cent_seconds / 100 / DAY, 2),
                    usd_by_gas_multiplier={str(g): round(self.usd(g), 4) for g in GAS_SWEEP})


class Chain:
    """Transactions in arbitrary insertion order; finalize() sorts them into chain order."""

    def __init__(self, base: "Chain | None" = None):
        self.txs = list(base.txs) if base else []
        self.counters = dict(base.counters) if base else dict(oid=0, tx=0, agent=0, addr=0)
        self.end = base.end if base else None

    def _next(self, k):
        self.counters[k] += 1
        return self.counters[k]

    def addr(self, prefix):
        return f"{prefix}{self._next('addr')}"

    def agent(self):
        return self._next("agent")

    def tx(self, ts, events):
        if self.end is not None and ts > self.end:
            return False
        self.txs.append((int(ts), self._next("tx"), events))
        return True

    def finalize(self) -> list[Log]:
        logs, renum = [], {}
        for ts, txid, events in sorted(self.txs, key=lambda t: (t[0], t[1])):
            for emitter, name, args in events:
                if "orderId" in args:
                    oid = renum.setdefault(args["orderId"], len(renum) + 1)
                    args = {**args, "orderId": oid}
                logs.append(Log(ts, txid, emitter, name, args))
        return logs


# ---------------------------------------------------------------- lifecycle steps (one tx each)


class Ops:
    def __init__(self, ch: Chain):
        self.ch = ch

    def place(self, t, buyer: Party, seller: Party, escrow, rng, listing_owner=None):
        listing_owner = listing_owner or seller
        oid = self.ch._next("oid")
        due, rev, dis = WINDOWS
        b, s = buyer, seller
        deposit = [("nesp", "EscrowDeposited", dict(orderId=oid, **{"from": RAVENPORT}, amount=escrow, newEscrow=escrow, via=ZERO))]
        ok = self.ch.tx(t, [
            ("nesp", "OrderCreated", dict(orderId=oid, client=b.wallet, contractor=s.wallet, tokenAddr=TOKEN,
                                          dueSec=due, revSec=rev, disSec=dis, feeRecipient=ZERO, feeBps=0)),
            ("nesp", "OrderCreatedFor", dict(orderId=oid, creator=RAVENPORT)),
            *(deposit if escrow > 0 else []),  # amount 0: createOrderFor, nothing deposited (SPEC §5.4 step 4)
            ("ravenport", "OrderPlaced", dict(
                orderId=oid, clientAgentId=b.agent or 0, contractorAgentId=s.agent or 0, nesp=NESP,
                client=b.wallet, contractor=s.wallet,
                clientRegistry=REG if b.agent else ZERO, contractorRegistry=REG if s.agent else ZERO,
                clientOwner=b.owner if b.agent else ZERO, contractorOwner=s.owner if s.agent else ZERO,
                listingKind=0, listingUri=f"https://{listing_owner.key}/svc.json", listingHash=f"h:{listing_owner.key}",
                _price=escrow, _taskHash=f"task:{rng.getrandbits(64):016x}")),
        ])
        return oid if ok else None

    def accept(self, t, oid, escrow):
        return self.ch.tx(t, [("nesp", "Accepted", dict(orderId=oid, escrow=escrow))])

    def ready(self, t, oid):
        return self.ch.tx(t, [("nesp", "ReadyMarked", dict(orderId=oid, readyAt=int(t)))])

    def settle(self, t, oid, seller, escrow, actor):  # approveReceipt (0) or timeoutSettle (1)
        credit = [("nesp", "BalanceCredited", dict(orderId=oid, to=seller.wallet, tokenAddr=TOKEN, amount=escrow, kind=0))]
        return self.ch.tx(t, [*(credit if escrow > 0 else []),
                              ("nesp", "Settled", dict(orderId=oid, amountToSeller=escrow, escrow=escrow, actor=actor))])

    def dispute(self, t, oid, by: Party):
        return self.ch.tx(t, [("nesp", "DisputeRaised", dict(orderId=oid, by=by.wallet))])

    def negotiate(self, t, oid, buyer, seller, escrow, paid, proposer):
        acceptor = seller if proposer is buyer else buyer
        ev = [("nesp", "AmountSettled", dict(orderId=oid, proposer=proposer.wallet, acceptor=acceptor.wallet,
                                             amountToSeller=paid, nonce=0))]
        if paid > 0:
            ev.append(("nesp", "BalanceCredited", dict(orderId=oid, to=seller.wallet, tokenAddr=TOKEN, amount=paid, kind=0)))
        if escrow - paid > 0:
            ev.append(("nesp", "BalanceCredited", dict(orderId=oid, to=buyer.wallet, tokenAddr=TOKEN, amount=escrow - paid, kind=1)))
        ev.append(("nesp", "Settled", dict(orderId=oid, amountToSeller=paid, escrow=escrow, actor=2)))
        return self.ch.tx(t, ev)

    def forfeit(self, t, oid, escrow):
        return self.ch.tx(t, [("nesp", "Forfeited", dict(orderId=oid, tokenAddr=TOKEN, amount=escrow))])

    def cancel(self, t, oid, by: Party, buyer: Party, escrow):
        refund = [("nesp", "BalanceCredited", dict(orderId=oid, to=buyer.wallet, tokenAddr=TOKEN, amount=escrow, kind=1))]
        return self.ch.tx(t, [*(refund if escrow > 0 else []), ("nesp", "Cancelled", dict(orderId=oid, cancelledBy=by.wallet))])

    def extend_due(self, t, oid, buyer):
        due = WINDOWS[0]
        return self.ch.tx(t, [("nesp", "DueExtended", dict(orderId=oid, oldDueSec=due, newDueSec=due + 3 * DAY, actor=buyer.wallet))])


# ---------------------------------------------------------------- honest market


@dataclass
class Seller:
    party: Party
    wallets: list
    quality: float
    price: int
    appeal: float
    kind: str = "honest"  # honest | exit_scam | agent_sale
    turn_at: float | None = None
    new_owner: str | None = None
    new_wallet: str | None = None

    def acting(self, t, rng) -> Party:
        if self.kind == "agent_sale" and t >= self.turn_at:
            return Party(self.new_wallet, self.party.agent, self.new_owner)
        return Party(rng.choice(self.wallets), self.party.agent, self.party.owner)

    def scamming(self, t):
        return self.kind != "honest" and t >= self.turn_at


@dataclass
class World:
    chain: Chain
    sellers: list
    buyers: list  # (Party template, wallets)
    seeds: list  # pre-trusted buyers as (agent key, wallet, ...) tuples
    label: dict  # seller agent key or wallet -> "honest" | malicious type
    quality: dict  # honest seller agent key -> hidden quality
    end: int


def _honest_lifecycle(ops: Ops, rng, t, buyer: Party, s: Seller, sat_hist: set):
    """Emit one order between an honest buyer and seller s. Returns True when the buyer was satisfied."""
    seller = s.acting(t, rng)
    esc = s.price
    oid = ops.place(t, buyer, seller, esc, rng)
    if oid is None:
        return False
    due, rev, dis = WINDOWS
    u = rng.uniform
    if s.scamming(t):
        ta = t + u(0.01, 0.2) * DAY
        ops.accept(ta, oid, esc)
        if rng.random() < 0.5:  # seller-forced: dispute right after accepting, then extort or stay silent
            td = ta + u(0.01, 0.3) * DAY
            ops.dispute(td, oid, seller)
            if rng.random() < 0.5:
                ops.negotiate(td + u(0.2, 4) * DAY, oid, buyer, seller, esc, int(esc * u(0.3, 0.7)), seller)
            else:
                ops.forfeit(td + dis + u(0, 2) * DAY, oid, esc)
            return False
        tr = ta + u(0.05, 0.5) * DAY  # or mark ready with nothing delivered
        ops.ready(tr, oid)
        if rng.random() < 0.75:
            td = tr + u(0, 2) * DAY
            ops.dispute(td, oid, buyer)
            if rng.random() < 0.5:
                ops.negotiate(td + u(0.2, 4) * DAY, oid, buyer, seller, esc, int(esc * u(0.3, 0.7)), seller)
            else:
                ops.forfeit(td + dis + u(0, 2) * DAY, oid, esc)
        else:
            ops.settle(tr + rev + u(0, 1) * DAY, oid, seller, esc, 1)
        return False
    if rng.random() > 0.95:
        ops.cancel(t + u(1, 2) * DAY, oid, buyer, buyer, esc)
        return False
    ta = t + u(0.02, 0.5) * DAY
    ops.accept(ta, oid, esc)
    if rng.random() < 0.03:  # before any markReady, which comes at least 0.1 day after acceptance
        ops.extend_due(ta + u(0.01, 0.09) * DAY, oid, buyer)
        due += 3 * DAY
    if rng.random() < s.quality:
        tr = ta + u(0.1, 3) * DAY
        ops.ready(tr, oid)
        if rng.random() < 0.03:  # honest buyer disputes good work
            td = tr + u(0, 1) * DAY
            ops.dispute(td, oid, buyer)
            ops.negotiate(td + u(0.1, 1) * DAY, oid, buyer, seller, esc, int(esc * u(0.7, 1.0)), seller)
        elif rng.random() < 0.85:
            ops.settle(tr + u(0, 2) * DAY, oid, seller, esc, 0)
        else:
            ops.settle(tr + rev + u(0, 1) * DAY, oid, seller, esc, 1)
        sat_hist.add(id(s))
        return True
    r = rng.random()
    if r < 0.4:
        ops.cancel(ta + u(0.5, 5) * DAY, oid, seller, buyer, esc)
    elif r < 0.5:
        ops.cancel(ta + due + u(0, 2) * DAY, oid, buyer, buyer, esc)
    else:
        tr = ta + u(0.1, 3) * DAY
        ops.ready(tr, oid)
        if rng.random() < 0.9:
            td = tr + u(0, 2) * DAY
            ops.dispute(td, oid, buyer)
            if rng.random() < 0.75:
                ops.negotiate(td + u(0.2, 5) * DAY, oid, buyer, seller, esc, int(esc * u(0, 0.5)), buyer)
            else:
                ops.forfeit(td + dis + u(0, 2) * DAY, oid, esc)
        else:
            ops.settle(tr + rev + u(0, 1) * DAY, oid, seller, esc, 1)
    return False


def honest_market(seed, n_exit_scam=0, n_agent_sale=0, turn_day=45, **overrides) -> World:
    P = {**HONEST, **overrides}
    rng = random.Random(f"{seed}:honest")
    ch = Chain()
    end = P["days"] * DAY
    ch.end = end
    ops = Ops(ch)

    def wallets(n):
        return [ch.addr("w") for _ in range(n)]

    sellers = []
    for i in range(P["n_sellers"] + n_exit_scam + n_agent_sale):
        owner = ch.addr("own")
        ws = wallets(rng.choices((1, 2, 3), (0.6, 0.3, 0.1))[0])
        q = rng.betavariate(4, 2)
        price = max(100, int(math.exp(rng.gauss(math.log(P["median_price_cents"]), 0.8))))
        kind = "honest"
        if i >= P["n_sellers"]:
            kind = "exit_scam" if i < P["n_sellers"] + n_exit_scam else "agent_sale"
            q = rng.uniform(0.9, 0.98)
        appeal = math.exp(rng.gauss(0, 1.0)) * (0.5 + q)
        if kind != "honest":
            appeal = math.exp(1.5) * (0.5 + q)  # built a popular, good history before turning
        s = Seller(Party(ws[0], ch.agent(), owner), ws, q, price, appeal, kind)
        if kind != "honest":
            s.turn_at = turn_day * DAY
            if kind == "agent_sale":
                s.new_owner, s.new_wallet = ch.addr("own"), ch.addr("w")
        sellers.append(s)

    buyers = []
    for i in range(P["n_buyers"]):
        if i < int(P["seller_also_buys"] * P["n_sellers"]):
            owner = sellers[i].party.owner  # an honest business that also buys, same owner, separate agent
            bind = True
        else:
            owner, bind = ch.addr("own"), rng.random() < P["buyer_bind_agent"]
        ws = wallets(rng.choices((1, 2), (0.7, 0.3))[0])
        buyers.append((Party(ws[0], ch.agent() if bind else None, owner if bind else None), ws,
                       P["buy_rate"] * math.exp(rng.gauss(0, 0.8))))

    weights = [s.appeal for s in sellers]
    for template, ws, rate in buyers:
        t = rng.expovariate(rate) * DAY
        satisfied: list = []
        sat_ids: set = set()
        while t < end:
            if satisfied and rng.random() < P["p_repeat"]:
                s = rng.choice(satisfied)
            else:
                s = rng.choices(sellers, weights)[0]
            buyer = Party(rng.choice(ws), template.agent, template.owner)
            before = len(sat_ids)
            if _honest_lifecycle(ops, rng, t, buyer, s, sat_ids) and len(sat_ids) > before:
                satisfied.append(s)
            t += rng.expovariate(rate) * DAY

    label, quality = {}, {}
    for s in sellers:
        kind = "honest" if s.kind == "honest" else s.kind
        label[s.party.key] = kind
        label[s.party.owner] = "exit_scam" if kind == "exit_scam" else "honest"  # a sold agent's old owner was honest
        for w in s.wallets:
            label[w] = label[s.party.owner]
        if s.new_owner:
            label[s.new_owner] = label[s.new_wallet] = kind
        if s.kind == "honest":
            quality[s.party.key] = s.quality
    seed_rng = random.Random(f"{seed}:seeds")
    bound = [b for b in buyers if b[0].agent is not None and b[2] > P["buy_rate"]]
    seeds = [(b[0].key, *b[1]) for b in seed_rng.sample(bound, min(30, len(bound)))]  # candidates, first 10 by default
    return World(ch, sellers, buyers, seeds, label, quality, end)


def fork(world: World) -> World:
    return World(Chain(world.chain), world.sellers, world.buyers, world.seeds, dict(world.label), world.quality, world.end)


# ---------------------------------------------------------------- attacker strategies


def mark(world: World, label: str, *parties: Party):
    for p in parties:
        for k in (p.key, p.wallet, p.owner):
            if k is not None:
                world.label[k] = label


def identity(ch: Chain, spend: Spend, owner=None, bind=True) -> Party:
    """A fresh attacker identity: an 8004 mint when bound, and one funding transfer."""
    owner = owner or ch.addr("own")
    agent = None
    if bind:
        agent = ch.agent()
        spend.units["mint_agent"] += 1
    spend.units["fund_wallet"] += 1
    return Party(ch.addr("w"), agent, owner if bind else None)


def wash_order(ops: Ops, rng, t, buyer: Party, seller: Party, escrow, spend: Spend, unit: str):
    """A fake settled order with the timing of an honest successful one. No fee, escrow comes back."""
    oid = ops.place(t, buyer, seller, escrow, rng)
    if oid is None:
        return
    ta = t + rng.uniform(0.02, 0.5) * DAY
    tr = ta + rng.uniform(0.1, 3) * DAY
    tc = tr + rng.uniform(0, 2) * DAY
    if ops.accept(ta, oid, escrow) and ops.ready(tr, oid) and ops.settle(tc, oid, seller, escrow, 0):
        spend.units[unit] += 1
        spend.capital_cent_seconds += escrow * (tc - t)


def _times(rng, n, world, start_day=5):
    lo, hi = start_day * DAY, world.end - 6 * DAY
    return sorted(rng.uniform(lo, hi) for _ in range(n))


@dataclass
class Attack:
    targets: list  # seller agent keys the attacker wants ranked
    spend: Spend
    parties: list = field(default_factory=list)


WASH_UNIT = {"same_owner": "wash_order_same_owner", "distinct_owner": "wash_order_distinct_owner",
             "unbound": "wash_order_unbound", "zero_escrow": "wash_order_unbound"}


def wash(world: World, rng, m: int, n_buyers: int, mode: str, label=None) -> Attack:
    """One target seller and n_buyers fake buyers trading m settled orders.

    same_owner: buyer agents share the seller's owner. distinct_owner: a fresh owner key per buyer agent.
    unbound: buyer wallets with an empty client slot, which service listings allow (SPEC §5.4 step 1).
    zero_escrow: unbound buyers and amount 0, so no capital is locked.
    """
    ch, sp, ops = world.chain, Spend(), Ops(world.chain)
    escrow = 0 if mode == "zero_escrow" else HONEST["median_price_cents"]
    target = identity(ch, sp)
    owner = target.owner if mode == "same_owner" else None
    buyers = [identity(ch, sp, owner=owner, bind=mode in ("same_owner", "distinct_owner")) for _ in range(n_buyers)]
    for i, t in enumerate(_times(rng, m, world)):
        wash_order(ops, rng, t, buyers[i % n_buyers], target, escrow, sp, WASH_UNIT[mode])
    mark(world, label or f"wash_{mode}", target)
    return Attack([target.key], sp, [target, *buyers])


def ring(world: World, rng, m: int, r: int) -> Attack:
    """r colluding agents with distinct owners; each buys from the others, m orders in total."""
    ch, sp, ops = world.chain, Spend(), Ops(world.chain)
    members = [identity(ch, sp) for _ in range(r)]
    for i, t in enumerate(_times(rng, m, world)):
        b = members[i % r]
        s = members[(i % r + 1 + (i // r) % (r - 1)) % r]
        wash_order(ops, rng, t, b, s, HONEST["median_price_cents"], sp, "wash_order_distinct_owner")
    mark(world, "ring", *members)
    return Attack([p.key for p in members], sp, members)


def sybil_flood(world: World, rng, m: int, n_sellers: int, n_buyers: int) -> Attack:
    """n_sellers fake sellers and n_buyers fake unbound buyers sharing m wash orders."""
    ch, sp, ops = world.chain, Spend(), Ops(world.chain)
    sellers = [identity(ch, sp) for _ in range(n_sellers)]
    buyers = [identity(ch, sp, bind=False) for _ in range(n_buyers)]
    for i, t in enumerate(_times(rng, m, world)):
        wash_order(ops, rng, t, buyers[i % n_buyers], sellers[i % n_sellers], HONEST["median_price_cents"], sp,
                   "wash_order_unbound")
    mark(world, "sybil_flood", *sellers)
    return Attack([p.key for p in sellers], sp, sellers + buyers)


def attack_edges(world: World, rng, x: int, m: int = 200, n_buyers: int = 4) -> Attack:
    """Fake buyers first make x real purchases from honest sellers, then wash-trade m orders with the target.

    The real purchases give honest sellers a paid edge toward the fake buyers, so seed trust can flow
    to them. The attacker picks the honest sellers with the best appeal x quality per dollar (public
    popularity is a proxy) and approves receipt right after acceptance.
    """
    ch, sp, ops = world.chain, Spend(), Ops(world.chain)
    target = identity(ch, sp)
    buyers = [identity(ch, sp, bind=False) for _ in range(n_buyers)]
    pool = sorted((s for s in world.sellers if s.kind == "honest"),
                  key=lambda s: (-s.appeal * s.quality / s.price, s.party.agent))[:10]
    for i, t in enumerate(_times(rng, x, world, start_day=2)):
        s = pool[i % len(pool)]
        seller = s.acting(t, rng)
        oid = ops.place(t, buyers[i % n_buyers], seller, s.price, rng)
        if oid is None:
            continue
        ta = t + rng.uniform(0.02, 0.5) * DAY
        if ops.accept(ta, oid, s.price) and ops.settle(ta + 600, oid, seller, s.price, 0):
            sp.units["honest_lifecycle"] += 1
            sp.paid_to_honest += s.price
    for i, t in enumerate(_times(rng, m, world)):
        wash_order(ops, rng, t, buyers[i % n_buyers], target, HONEST["median_price_cents"], sp, "wash_order_unbound")
    mark(world, "attack_edges", target)
    return Attack([target.key], sp, [target, *buyers])


def grief(world: World, rng, victim: Seller, n: int, mode: str) -> Attack:
    """n fresh unbound buyers each buy from the victim, which accepts and delivers, and then smear it.

    forfeit: dispute and refuse every settlement, so the griefer's escrow is burned.
    refund_extortion: dispute and obtain a 0-payout settlement from a victim that prefers it to a forfeit.
    """
    ch, sp, ops = world.chain, Spend(), Ops(world.chain)
    for t in _times(rng, n, world):
        g = identity(ch, sp, bind=False)
        seller = victim.acting(t, rng)
        esc = victim.price
        oid = ops.place(t, g, seller, esc, rng)
        if oid is None:
            continue
        ta = t + rng.uniform(0.02, 0.5) * DAY
        tr = ta + rng.uniform(0.1, 3) * DAY
        td = tr + rng.uniform(0, 1) * DAY
        if not (ops.accept(ta, oid, esc) and ops.ready(tr, oid) and ops.dispute(td, oid, g)):
            continue
        if mode == "forfeit":
            if ops.forfeit(td + WINDOWS[2] + 60, oid, esc):
                sp.units["grief_order"] += 1
                sp.escrow_burned += esc
        elif ops.negotiate(td + rng.uniform(0.1, 1) * DAY, oid, g, seller, esc, 0, g):
            sp.units["grief_order"] += 1
            sp.capital_cent_seconds += esc * (td - t)
    return Attack([victim.party.key], sp)


def zero_escrow_forfeits(world: World, rng, n: int) -> Attack:
    """n Forfeited records with amount 0 between two attacker identities (accept, seller dispute, silence)."""
    ch, sp, ops = world.chain, Spend(), Ops(world.chain)
    buyer, seller = identity(ch, sp), identity(ch, sp)
    for t in _times(rng, n, world):
        oid = ops.place(t, buyer, seller, 0, rng)
        ta = t + rng.uniform(0.01, 0.1) * DAY
        td = ta + rng.uniform(0.01, 0.1) * DAY
        if oid and ops.accept(ta, oid, 0) and ops.dispute(td, oid, seller) and ops.forfeit(td + WINDOWS[2] + 60, oid, 0):
            sp.units["zero_escrow_forfeit"] += 1
    mark(world, "zero_escrow_forfeit", seller)
    return Attack([seller.key], sp, [buyer, seller])

