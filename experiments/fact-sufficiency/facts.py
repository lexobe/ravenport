"""Recorded fact schema, ablations, and the reference indexer.

Ravenport events: SPEC.md §5.7 and src/Ravenport.sol.
NESP events: CONTRACTS/interfaces/INESPEvents.sol at NESP commit 9fadae7 (read only, not vendored).
test_facts.py checks these signatures against all three sources.
"""

import re
from dataclasses import dataclass, field

RAVENPORT_EVENTS = {
    "OrderPlaced": "OrderPlaced(uint256 indexed orderId,uint256 indexed clientAgentId,uint256 indexed contractorAgentId,"
    "address nesp,address client,address contractor,address clientRegistry,address contractorRegistry,"
    "address clientOwner,address contractorOwner,uint8 listingKind,string listingUri,bytes32 listingHash)",
    "AuthRevoked": "AuthRevoked(address indexed identityRegistry,uint256 indexed agentId,bytes32 nonce)",
}

NESP_EVENTS = {
    "OrderCreated": "OrderCreated(uint256 indexed orderId,address indexed client,address indexed contractor,"
    "address tokenAddr,uint48 dueSec,uint48 revSec,uint48 disSec,address feeRecipient,uint16 feeBps)",
    "OrderCreatedFor": "OrderCreatedFor(uint256 indexed orderId,address indexed creator)",
    "EscrowDeposited": "EscrowDeposited(uint256 indexed orderId,address indexed from,uint256 amount,uint256 newEscrow,address via)",
    "Accepted": "Accepted(uint256 indexed orderId,uint256 escrow)",
    "ReadyMarked": "ReadyMarked(uint256 indexed orderId,uint48 readyAt)",
    "DisputeRaised": "DisputeRaised(uint256 indexed orderId,address indexed by)",
    "DueExtended": "DueExtended(uint256 indexed orderId,uint48 oldDueSec,uint48 newDueSec,address actor)",
    "ReviewExtended": "ReviewExtended(uint256 indexed orderId,uint48 oldRevSec,uint48 newRevSec,address actor)",
    "Settled": "Settled(uint256 indexed orderId,uint256 amountToSeller,uint256 escrow,SettleActor actor)",
    "AmountSettled": "AmountSettled(uint256 indexed orderId,address proposer,address acceptor,uint256 amountToSeller,uint256 nonce)",
    "Forfeited": "Forfeited(uint256 indexed orderId,address tokenAddr,uint256 amount)",
    "Cancelled": "Cancelled(uint256 indexed orderId,address cancelledBy)",
    "BalanceCredited": "BalanceCredited(uint256 indexed orderId,address indexed to,address tokenAddr,uint256 amount,BalanceKind kind)",
    "BalanceWithdrawn": "BalanceWithdrawn(address indexed to,address tokenAddr,uint256 amount)",
}

# NESP enums (CONTRACTS/core/Types.sol at 9fadae7).
SETTLE_ACTOR = ("Client", "Timeout", "Negotiated")
BALANCE_KIND = ("Payout", "Refund", "Fee")

# Fields that are not recorded today. The generator emits them with a leading underscore and
# `strip_candidates` removes them unless a candidate experiment keeps them.
CANDIDATE_FIELDS = {"OrderPlaced": ("_price", "_taskHash")}

ZERO = "0x0"


def fields(signature: str) -> tuple[str, ...]:
    inner = signature[signature.index("(") + 1 : -1]
    return tuple(p.split()[-1] for p in inner.split(","))


SCHEMA = {name: fields(sig) for name, sig in {**RAVENPORT_EVENTS, **NESP_EVENTS}.items()}


def normalize_signature(decl: str) -> str:
    """`event X(\n  type indexed name, // c\n ...)` -> `X(type indexed name,...)`."""
    decl = re.sub(r"//[^\n]*", "", decl)
    decl = re.sub(r"\s+", " ", decl).strip()
    decl = decl.removeprefix("event ").rstrip(";").strip()
    name, rest = decl.split("(", 1)
    params = [" ".join(p.split()) for p in rest.rsplit(")", 1)[0].split(",") if p.strip()]
    return f"{name.strip()}({','.join(params)})"


@dataclass(frozen=True, slots=True)
class Log:
    ts: int | None
    tx: int
    emitter: str
    event: str
    args: dict


# ---------------------------------------------------------------- ablations


@dataclass(frozen=True)
class Ablation:
    name: str
    drop_events: frozenset = frozenset()
    null_fields: tuple = ()  # ((event, field), ...)
    drop_time: bool = False
    keep_candidates: frozenset = frozenset()


def _nulls(*pairs):
    return tuple(pairs)


FULL = Ablation("full")

# Each ablation removes every copy of one piece of information, so a redundant copy elsewhere
# cannot mask the drop. Single-copy drops are listed separately to expose redundancy.
ABLATIONS = [
    FULL,
    Ablation("owner_fields", null_fields=_nulls(("OrderPlaced", "clientOwner"), ("OrderPlaced", "contractorOwner"))),
    Ablation(
        "agent_ids",
        null_fields=_nulls(
            ("OrderPlaced", "clientAgentId"), ("OrderPlaced", "contractorAgentId"),
            ("OrderPlaced", "clientRegistry"), ("OrderPlaced", "contractorRegistry"),
            ("OrderPlaced", "clientOwner"), ("OrderPlaced", "contractorOwner"),
        ),
    ),
    Ablation(
        "client_agent_slot",
        null_fields=_nulls(("OrderPlaced", "clientAgentId"), ("OrderPlaced", "clientRegistry"), ("OrderPlaced", "clientOwner")),
    ),
    Ablation(
        "escrow_amounts",
        null_fields=_nulls(
            ("EscrowDeposited", "amount"), ("EscrowDeposited", "newEscrow"), ("Accepted", "escrow"),
            ("Settled", "amountToSeller"), ("Settled", "escrow"), ("AmountSettled", "amountToSeller"),
            ("Forfeited", "amount"), ("BalanceCredited", "amount"),
        ),
    ),
    Ablation(
        "settlement_amounts",
        null_fields=_nulls(("Settled", "amountToSeller"), ("AmountSettled", "amountToSeller"), ("BalanceCredited", "amount")),
    ),
    Ablation("settled_amountToSeller_only", null_fields=_nulls(("Settled", "amountToSeller"))),
    Ablation("timestamps", drop_time=True, null_fields=_nulls(("ReadyMarked", "readyAt"))),
    Ablation("accepted_event", drop_events=frozenset({"Accepted"})),
    Ablation("ready_event", drop_events=frozenset({"ReadyMarked"})),
    Ablation("dispute_raiser", null_fields=_nulls(("DisputeRaised", "by"))),
    Ablation("dispute_event", drop_events=frozenset({"DisputeRaised"})),
    Ablation("settle_actor", null_fields=_nulls(("Settled", "actor")), drop_events=frozenset({"AmountSettled"})),
    Ablation("forfeited_event", drop_events=frozenset({"Forfeited"})),
    Ablation("cancel_actor", null_fields=_nulls(("Cancelled", "cancelledBy"))),
    Ablation(
        "listing_ref",
        null_fields=_nulls(("OrderPlaced", "listingKind"), ("OrderPlaced", "listingUri"), ("OrderPlaced", "listingHash")),
    ),
    Ablation("creator_and_via", null_fields=_nulls(("OrderCreatedFor", "creator"), ("EscrowDeposited", "via"), ("EscrowDeposited", "from"))),
    Ablation(
        "time_windows",
        null_fields=_nulls(("OrderCreated", "dueSec"), ("OrderCreated", "revSec"), ("OrderCreated", "disSec")),
    ),
]

CANDIDATES = [
    Ablation("plus_price_commitment", keep_candidates=frozenset({"_price"})),
    Ablation("plus_taskHash", keep_candidates=frozenset({"_taskHash"})),
]


def apply(logs: list[Log], ab: Ablation) -> list[Log]:
    nulls: dict[str, set] = {}
    for ev, f in ab.null_fields:
        nulls.setdefault(ev, set()).add(f)
    out = []
    for lg in logs:
        if lg.event in ab.drop_events:
            continue
        args = lg.args
        strip = [k for k in args if k.startswith("_") and k not in ab.keep_candidates]
        if strip or lg.event in nulls:
            args = {k: (None if k in nulls.get(lg.event, ()) else v) for k, v in args.items() if k not in strip}
        out.append(Log(None if ab.drop_time else lg.ts, lg.tx, lg.emitter, lg.event, args))
    return out


# ---------------------------------------------------------------- indexer (SPEC §7)


@dataclass(slots=True)
class Order:
    oid: int
    client: str | None = None
    contractor: str | None = None
    client_agent: str | None = None
    contractor_agent: str | None = None
    client_owner: str | None = None
    contractor_owner: str | None = None
    listing: str | None = None
    dis_sec: int | None = None
    escrow: int | None = None
    t_created: int | None = None
    t_accepted: int | None = None
    t_disputed: int | None = None
    t_closed: int | None = None
    accepted: bool = False
    disputed: bool = False
    dispute_by: str | None = None  # "client" | "contractor" | None (unknown)
    outcome: str = "open"  # open | settled | forfeited | cancelled
    settle_actor: str | None = None
    paid: int | None = None
    cancelled_by: str | None = None
    extra: dict = field(default_factory=dict)


def _agent(registry, agent_id):
    if registry is None or agent_id is None or registry == ZERO:
        return None
    return f"{registry}:{agent_id}"


def _owner(owner, agent):
    return None if agent is None or owner in (None, ZERO) else owner


def _side(addr, o: Order):
    if addr is None:
        return None
    if addr == o.client:
        return "client"
    if addr == o.contractor:
        return "contractor"
    return None


def index(logs: list[Log]) -> dict[int, Order]:
    """Join OrderPlaced with NESP lifecycle events by orderId (single NESP deployment).

    Every inference a careful reader could make from the remaining facts is made, so an
    ablation measures lost information rather than a lazy indexer.
    """
    orders: dict[int, Order] = {}
    nesp: dict[int, dict] = {}
    credits: dict[int, dict] = {}
    now = None
    for lg in logs:
        if lg.ts is not None:
            now = lg.ts
        a = lg.args
        oid = a.get("orderId")
        if oid is None:
            continue
        if lg.event == "OrderPlaced":
            ca = _agent(a["clientRegistry"], a["clientAgentId"])
            sa = _agent(a["contractorRegistry"], a["contractorAgentId"])
            o = Order(oid, client=a["client"], contractor=a["contractor"], client_agent=ca, contractor_agent=sa,
                      client_owner=_owner(a["clientOwner"], ca), contractor_owner=_owner(a["contractorOwner"], sa))
            if a["listingUri"] is not None:
                o.listing = f"{a['listingKind']}|{a['listingUri']}|{a['listingHash']}"
            o.extra = {k: v for k, v in a.items() if k.startswith("_")}
            o.t_created = lg.ts
            n = nesp.pop(oid, {})
            o.client = o.client or n.get("client")
            o.contractor = o.contractor or n.get("contractor")
            o.dis_sec = n.get("disSec")
            o.escrow = n.get("escrow")
            orders[oid] = o
            continue
        if lg.event in ("OrderCreated", "EscrowDeposited") and oid not in orders:
            n = nesp.setdefault(oid, {})
            if lg.event == "OrderCreated":
                n.update(client=a["client"], contractor=a["contractor"], disSec=a["disSec"])
            elif a["newEscrow"] is not None:
                n["escrow"] = a["newEscrow"]
            continue
        o = orders.get(oid)
        if o is None:
            continue  # not a Ravenport order: outside the fact graph (SPEC §7.1)
        ev = lg.event
        if ev == "EscrowDeposited":
            if a["newEscrow"] is not None:
                o.escrow = a["newEscrow"]
        elif ev == "Accepted":
            o.accepted, o.t_accepted = True, lg.ts
            if a["escrow"] is not None:
                o.escrow = a["escrow"]
        elif ev == "ReadyMarked":
            o.accepted = True
        elif ev == "DisputeRaised":
            o.accepted, o.disputed, o.t_disputed = True, True, lg.ts
            o.dispute_by = _side(a["by"], o)
        elif ev == "AmountSettled":
            o.accepted, o.settle_actor = True, "Negotiated"
            if a["amountToSeller"] is not None:
                o.paid = a["amountToSeller"]
        elif ev == "Settled":
            o.accepted, o.outcome, o.t_closed = True, "settled", lg.ts
            if a["actor"] is not None:
                o.settle_actor = SETTLE_ACTOR[a["actor"]]
            if a["escrow"] is not None:
                o.escrow = a["escrow"]
            if a["amountToSeller"] is not None:
                o.paid = a["amountToSeller"]
            elif o.paid is None and o.settle_actor in ("Client", "Timeout") and o.escrow is not None:
                o.paid = o.escrow  # approveReceipt and timeoutSettle pay the whole escrow
        elif ev == "BalanceCredited":
            if a["amount"] is not None:  # emitted before Settled / Cancelled in the same tx
                credits.setdefault(oid, {})[BALANCE_KIND[a["kind"]]] = a["amount"]
        elif ev == "Forfeited":
            o.accepted, o.outcome, o.t_closed = True, "forfeited", lg.ts
            if a["amount"] is not None:
                o.escrow = a["amount"]
        elif ev == "Cancelled":
            o.outcome, o.t_closed = "cancelled", lg.ts
            o.cancelled_by = _side(a["cancelledBy"], o)
    for oid, o in orders.items():
        if o.outcome == "settled" and o.paid is None and oid in credits:
            o.paid = credits[oid].get("Payout", 0)  # fee is fixed at 0 (SPEC §5.3), no Payout credit means 0
        # Disputing past disSec has only one exit, timeoutForfeit (NESPCore settleWithSigs reverts after disSec).
        if (o.outcome == "open" and o.disputed and now is not None and o.t_disputed is not None
                and o.dis_sec is not None and now >= o.t_disputed + o.dis_sec):
            o.outcome = "forfeited"
    return orders
