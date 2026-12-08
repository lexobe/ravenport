"""What the chain says about one order, and what each party may still do with it.

`read_facts` is the only function here that talks to the chain. The verdicts and the status table are pure
functions of the facts, so a retry decides from the chain as it is, never from what an earlier run meant to do.
"""

from dataclasses import dataclass

from .chain import ZERO_ADDR, Rpc, word
from .contracts import (ACCEPTED, AGENT_BOUND, GET_ORDER, INITIALIZED, KINDS, ORDER_REGISTERED,
                        REGISTRATION, ROLE_CLIENT, ROLE_CONTRACTOR, STATES, Agent, Listing, Order, OrderKey,
                        Registration)


@dataclass(frozen=True)
class Bound:
    agent: Agent
    agent_owner: str
    wallet: str
    tx: str
    block: int


@dataclass(frozen=True)
class Facts:
    key: OrderKey
    order: Order
    registration: Registration
    listing: Listing | None
    registered_tx: str | None
    client_bound: Bound | None
    contractor_bound: Bound | None
    accepted_block: int | None
    now: int


def read_facts(rpc: Rpc, ravenport: str, key: OrderKey, from_block: int) -> Facts:
    order = Order.decode(rpc.call(key.nesp, GET_ORDER, key.order_id))
    registration = Registration.decode(rpc.call(ravenport, REGISTRATION, key.nesp, key.order_id))
    oid = word(key.order_id)
    registered = [ORDER_REGISTERED.decode(log)
                  for log in rpc.logs(ravenport, [ORDER_REGISTERED.topic, oid, word(key.nesp)], from_block)]
    bound = {}
    for log in rpc.logs(ravenport, [AGENT_BOUND.topic, oid], from_block):
        b = AGENT_BOUND.decode(log)
        if b["nesp"] == key.nesp:
            bound.setdefault(b["role"], Bound(Agent(b["identityRegistry"], b["agentId"]), b["agentOwner"],
                                              b["wallet"], b["tx"], b["block"]))
    accepted = rpc.logs(key.nesp, [ACCEPTED.topic, oid], from_block)
    first = registered[0] if registered else None
    return Facts(
        key=key, order=order, registration=registration,
        listing=Listing(first["listingKind"], first["listingUri"], first["listingHash"]) if first else None,
        registered_tx=first["tx"] if first else None,
        client_bound=bound.get(ROLE_CLIENT), contractor_bound=bound.get(ROLE_CONTRACTOR),
        accepted_block=int(accepted[0]["blockNumber"], 16) if accepted else None,
        now=rpc.timestamp())


@dataclass(frozen=True)
class Verdict:
    kind: str  # done | go | waiting | refused | closed
    message: str = ""


GO = Verdict("go")


def _party(f: Facts, me: str, role: str) -> Verdict | None:
    o = f.order
    if not o.exists:
        return Verdict("refused", f"NESP {f.key.nesp} has no order {f.key.order_id}")
    who = o.client if role == "client" else o.contractor
    if who != me:
        return Verdict("refused", f"order {f.key.order_id}'s {role} is {who}, not this wallet {me}")
    return None


def _why_closed(f: Facts) -> str:
    state = STATES[f.order.state]
    if f.accepted_block is not None:
        return f"order {f.key.order_id} is {state}: it was accepted on NESP in block {f.accepted_block}"
    return f"order {f.key.order_id} is {state} on NESP"


def register_verdict(f: Facts, me: str, listing: Listing, agent: Agent | None) -> Verdict:
    if (v := _party(f, me, "client")) is not None:
        return v
    reg = f.registration
    if reg.registered:
        if reg.listing_digest == listing.digest() and reg.client_agent == agent:
            return Verdict("done", f"already registered with this listing and agent (tx {f.registered_tx})")
        return Verdict("refused", f"conflict: order {f.key.order_id} is already registered with listing "
                                  f"{f.listing} and client agent {reg.client_agent or 'none'}; "
                                  "a registration never changes, so this one is refused")
    if f.order.state != INITIALIZED:
        return Verdict("closed", f"{_why_closed(f)}. It was never registered, and it can never be registered "
                                 "or bound now: the order stays outside the market graph. " + compensation(f))
    if f.order.fee_recipient != ZERO_ADDR or f.order.fee_bps:
        return Verdict("closed", f"order {f.key.order_id} carries a fee ({f.order.fee_bps} bps to "
                                 f"{f.order.fee_recipient}); Ravenport registers only zero-fee orders and NESP "
                                 "fees never change. " + compensation(f))
    if listing.kind == KINDS.index("demand") and agent is None:
        return Verdict("refused", "a demand listing needs the client's agent (--agent REGISTRY:ID)")
    return GO


def bind_verdict(f: Facts, me: str, agent: Agent, listing: Listing | None) -> Verdict:
    if (v := _party(f, me, "contractor")) is not None:
        return v
    b = f.contractor_bound
    if b is not None:
        if b.agent == agent:
            return Verdict("done", f"contractor agent {agent} already bound (tx {b.tx})")
        return Verdict("refused", f"conflict: order {f.key.order_id} already has contractor agent {b.agent} "
                                  f"bound (tx {b.tx}); a binding never changes, so this one is refused")
    if f.order.state != INITIALIZED:
        return Verdict("closed", f"{_why_closed(f)}. A contractor binding is possible only before acceptance "
                                 "and can never be added now. " + compensation(f))
    if not f.registration.registered:
        return Verdict("waiting", f"order {f.key.order_id} is not registered on Ravenport yet; binding needs the "
                                  "client's registration (client register). Run this again after it")
    if listing is not None and listing.digest() != f.registration.listing_digest:
        return Verdict("refused", f"the listing you gave ({listing}) is not the registered one ({f.listing})")
    if f.registration.client_agent == agent:
        return Verdict("refused", f"agent {agent} is already the client's agent on this order; "
                                  "one agent cannot act for both sides")
    return GO


def accept_verdict(f: Facts, me: str, no_agent: bool, agent: Agent | None = None) -> Verdict:
    if (v := _party(f, me, "contractor")) is not None:
        return v
    if f.accepted_block is not None:
        return Verdict("done", f"order {f.key.order_id} was accepted on NESP in block {f.accepted_block}")
    if f.order.state != INITIALIZED:
        return Verdict("closed", f"order {f.key.order_id} is {STATES[f.order.state]} on NESP without an "
                                 "acceptance; it can never be accepted. Its registration and any binding stay "
                                 "on record as history, with no acceptance or performance")
    if not f.registration.registered:
        return Verdict("waiting", f"order {f.key.order_id} is not registered on Ravenport; a market contractor "
                                  "does not accept before the client registers it (client register)")
    b = f.contractor_bound
    if b is None and not no_agent:
        return Verdict("refused", "bind your agent first (contractor bind): a binding is possible only before "
                                  "acceptance. To accept without an agent, pass --no-agent")
    if b is not None and not f.registration.contractor_bound:
        return Verdict("waiting", f"an AgentBound log for order {f.key.order_id} was found, but the proxy's "
                                  "registration does not show a contractor binding; SPEC §6.3 requires both "
                                  "before acceptance. Run this again once the chain shows both")
    if b is not None and agent is not None and (b.agent != agent or b.wallet != me):
        return Verdict("refused", f"the contractor binding on order {f.key.order_id} is agent {b.agent} from "
                                  f"wallet {b.wallet}, not agent {agent} from this wallet; SPEC §6.3 requires "
                                  "this side's own binding before acceptance")
    return GO


def compensation(f: Facts) -> str:
    """States only what SPEC §7.4 already publishes about NESP cancels; everything else defers to NESP's rules."""
    if f.order.state == INITIALIZED:
        return (f"Compensation, not rollback: an order NESP has not accepted can only be cancelled, and the escrow "
                f"goes back to the client in full (SPEC §7.4); cancel order {f.key.order_id} on NESP under its rules. "
                "The order stays on record as it happened.")
    return (f"Compensation, not rollback: in state {STATES[f.order.state]} any cancel, refund or settlement follows "
            "NESP's own rules; nothing here undoes what is on record.")


def situation(f: Facts) -> str:
    o, reg, bound = f.order, f.registration.registered, f.contractor_bound is not None
    if not o.exists:
        return "NESP has no order with this id."
    if f.accepted_block is None and o.state == INITIALIZED:
        if not reg:
            return ("Created on NESP but not registered on Ravenport. Funds and order state stay with NESP; "
                    "nothing is rolled back. The client can still register.")
        if not bound:
            return "Registered on Ravenport. The contractor has neither bound an agent nor accepted."
        return "Contractor agent bound, order not accepted. Binding is not acceptance; the contractor can accept."
    if f.accepted_block is None:
        history = " after registration" + (" and contractor binding" if bound else "") if reg else ""
        return (f"{STATES[o.state]} on NESP before acceptance{history}. This is real history: no acceptance or "
                "performance happened.")
    if not reg:
        return ("Accepted on NESP without a Ravenport registration: outside the market graph for good; no "
                "registration or binding can be added.")
    seller = ""
    if not bound and f.listing is not None and f.listing.kind == KINDS.index("service"):
        seller = " No contractor agent was bound, so nothing is attributed to a seller agent."
    return f"Accepted after registration: a market order. Its lifecycle continues on NESP ({STATES[o.state]}).{seller}"


def status_rows(f: Facts, pending: dict[str, str]) -> list[tuple[str, str, str, str]]:
    """(step, by, state, detail) for each step of the two-step flow. `pending` maps a step to a journaled
    transaction hash that is not mined yet. States: done, pending, open, waiting, closed."""
    o, reg = f.order, f.registration
    initialized = o.state == INITIALIZED and f.accepted_block is None
    rows = []

    if o.exists:
        token = "ETH" if o.token == ZERO_ADDR else o.token
        rows.append(("NESP create", "client", "done", f"client {o.client}, contractor {o.contractor}, token {token}"))
    else:
        rows.append(("NESP create", "client", "pending" if "create" in pending else "none",
                     f"tx {pending['create']} not mined" if "create" in pending else "no such order"))
        return rows

    if reg.registered:
        agent = f"client agent {reg.client_agent}" if reg.client_agent else "no client agent"
        rows.append(("Ravenport register", "client", "done", f"{f.listing}; {agent}; tx {f.registered_tx}"))
    elif "register" in pending:
        rows.append(("Ravenport register", "client", "pending", f"tx {pending['register']} not mined"))
    elif not initialized:
        rows.append(("Ravenport register", "client", "closed", "order left Initialized unregistered"))
    elif o.fee_recipient != ZERO_ADDR or o.fee_bps:
        rows.append(("Ravenport register", "client", "closed", "order carries a fee"))
    else:
        rows.append(("Ravenport register", "client", "open", "client register"))

    b = f.contractor_bound
    if b is not None:
        rows.append(("Ravenport bind", "contractor", "done",
                     f"agent {b.agent}, owner {b.agent_owner} at binding, wallet {b.wallet}; tx {b.tx}"))
    elif "bind" in pending:
        rows.append(("Ravenport bind", "contractor", "pending", f"tx {pending['bind']} not mined"))
    elif not initialized:
        rows.append(("Ravenport bind", "contractor", "closed", "no binding after acceptance or cancel"))
    elif not reg.registered:
        rows.append(("Ravenport bind", "contractor", "waiting", "needs the registration"))
    else:
        rows.append(("Ravenport bind", "contractor", "open", "contractor bind"))

    if f.accepted_block is not None:
        rows.append(("NESP accept", "contractor", "done", f"block {f.accepted_block}"))
    elif "accept" in pending:
        rows.append(("NESP accept", "contractor", "pending", f"tx {pending['accept']} not mined"))
    elif not initialized:
        rows.append(("NESP accept", "contractor", "closed", f"order is {STATES[o.state]}"))
    elif not reg.registered or b is None:
        rows.append(("NESP accept", "contractor", "waiting",
                     "after registration and the contractor binding (or --no-agent)"))
    else:
        rows.append(("NESP accept", "contractor", "open", "contractor accept"))

    rows.append(("NESP state", "-", STATES[o.state], f"escrow {o.escrow}, forfeit policy {o.forfeit_policy}"))
    return rows


def format_table(rows: list[tuple[str, ...]]) -> str:
    head = ("step", "by", "state", "detail")
    widths = [max(len(r[i]) for r in [head, *rows]) for i in range(3)]
    return "\n".join("  ".join(c.ljust(w) for c, w in zip(r[:3], widths)) + "  " + r[3] for r in [head, *rows])
