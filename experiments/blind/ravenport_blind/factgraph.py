"""Fact-graph fold over raw logs (SPEC §7): OrderPlaced edges, NESP lifecycle facts, implementation tags from Upgraded."""

import json

from . import abi
from .abi import keccak256
from .negotiation import DECIMAL
from .ravenport import EVENTS, ORDER_PLACED_DATA, ZERO_ADDRESS, topic

# §7.2: NESP event name -> (fact, actor fields). Accepted/ReadyMarked name no field: only the contractor can call them.
FACTS = {
    "OrderCreated": ("created", ("client",)),
    "OrderCreatedFor": ("created", ("creator",)),
    "EscrowDeposited": ("deposited", ("from", "via")),
    "Accepted": ("accepted", ()),
    "ReadyMarked": ("readyMarked", ()),
    "DueExtended": ("extended", ("actor",)),
    "ReviewExtended": ("extended", ("actor",)),
    "DisputeRaised": ("disputeRaised", ("by",)),
    "Settled": ("settled", ("actor",)),
    "AmountSettled": ("amountSettled", ("proposer", "acceptor")),
    "Forfeited": ("forfeited", ()),
    "Cancelled": ("cancelled", ("cancelledBy",)),
    "BalanceCredited": ("credited", ("to",)),
}
CONTRACTOR_ONLY = {"Accepted", "ReadyMarked"}


def event_signature(ev: dict) -> str:
    return f"{ev['name']}(" + ",".join(i["type"] for i in ev["inputs"]) + ")"


def decode_event(ev: dict, log: dict) -> dict:
    indexed = [i for i in ev["inputs"] if i["indexed"]]
    plain = [i for i in ev["inputs"] if not i["indexed"]]
    out = dict(zip((i["name"] for i in plain), abi.decode([i["type"] for i in plain], bytes.fromhex(log["data"][2:]))))
    for i, t in zip(indexed, log["topics"][1:]):
        out[i["name"]] = abi.decode([i["type"]], bytes.fromhex(t[2:]))[0]
    return {i["name"]: out[i["name"]] for i in ev["inputs"]}


def _json(v):
    return str(v) if isinstance(v, int) and not isinstance(v, bool) else v


def agent_registry(chain_id: int, registry: str) -> str:
    return f"eip155:{chain_id}:{registry.lower()}"


def fold(logs: list[dict], *, chain_id: int, official_proxies: list[str], nesp_abi: list[dict], finalized_block: int) -> dict:
    """Deterministic: the output depends only on the logs at or below `finalized_block` and the parameters."""
    proxies = {p.lower() for p in official_proxies}
    nesp_events = {topic(event_signature(e)): e for e in nesp_abi if e.get("type", "event") == "event" and e["name"] in FACTS}
    placed_t0, upgraded_t0 = topic(EVENTS["OrderPlaced"]), topic(EVENTS["Upgraded"])
    logs = sorted((l for l in logs if l["blockNumber"] <= finalized_block), key=lambda l: (l["blockNumber"], l["logIndex"]))

    impl: dict[str, str] = {}
    edges: dict[tuple, dict] = {}
    duplicates = []
    for log in logs:
        addr = log["address"].lower()
        if addr not in proxies or not log["topics"]:
            continue
        t0 = log["topics"][0]
        if t0 == upgraded_t0:
            impl[addr] = abi.decode(["address"], bytes.fromhex(log["topics"][1][2:]))[0]
        elif t0 == placed_t0:
            edge = _edge(log, chain_id, impl.get(addr))
            key = (chain_id, edge["nesp"], int(edge["orderId"]))
            if key in edges:
                duplicates.append(edge["placed"])
            else:
                edges[key] = edge

    nesps = {k[1] for k in edges}
    for log in logs:
        ev = nesp_events.get(log["topics"][0]) if log["topics"] and log["address"].lower() in nesps else None
        if ev is None:
            continue
        args = decode_event(ev, log)
        edge = edges.get((chain_id, log["address"].lower(), args["orderId"]))
        if edge is None:
            continue
        fact, actor_fields = FACTS[ev["name"]]
        actors = {"contractor": edge["contractor"]} if ev["name"] in CONTRACTOR_ONLY else {f: args[f] for f in actor_fields}
        edge["facts"].append({
            "fact": fact, "event": ev["name"], **_position(log), "actors": actors,
            "args": {k: _json(v) for k, v in args.items()},
        })

    ordered = sorted(edges.values(), key=lambda e: (e["placed"]["blockNumber"], e["placed"]["logIndex"]))
    agents = sorted({(a["agentRegistry"], a["agentId"]) for e in ordered for a in (e["clientAgent"], e["contractorAgent"]) if a},
                    key=lambda a: (a[0], int(a[1])))
    listings = {}
    for e in ordered:
        owner = e["contractorAgent"] if e["listing"]["kind"] == 0 else e["clientAgent"]
        node = {"agent": {"agentRegistry": owner["agentRegistry"], "agentId": owner["agentId"]},
                "listingUri": e["listing"]["uri"], "listingHash": e["listing"]["contentHash"]}
        listings[(node["agent"]["agentRegistry"], int(node["agent"]["agentId"]), node["listingUri"], node["listingHash"])] = node
    return {
        "finality": {"finalizedBlock": finalized_block},
        "nodes": {
            "agents": [{"agentRegistry": r, "agentId": i} for r, i in agents],
            "wallets": sorted({w for e in ordered for w in (e["client"], e["contractor"])}),
            "listings": [listings[k] for k in sorted(listings)],
        },
        "edges": ordered,
        "duplicateOrderPlaced": duplicates,
    }


def _position(log: dict) -> dict:
    return {k: log[k] for k in ("blockNumber", "blockTimestamp", "logIndex", "transactionHash")}


def _edge(log: dict, chain_id: int, implementation: str | None) -> dict:
    nesp, client, contractor, c_reg, k_reg, c_owner, k_owner, kind, uri, lhash = abi.decode(
        ORDER_PLACED_DATA, bytes.fromhex(log["data"][2:]))
    order_id, c_id, k_id = (int(t, 16) for t in log["topics"][1:4])

    def agent(reg, aid, owner):
        return None if reg == ZERO_ADDRESS else {"agentRegistry": agent_registry(chain_id, reg), "agentId": str(aid), "owner": owner}

    return {
        "chainId": chain_id, "nesp": nesp, "orderId": str(order_id),
        "ravenport": log["address"].lower(), "implementation": implementation, "placed": _position(log),
        "client": client, "contractor": contractor,
        "clientAgent": agent(c_reg, c_id, c_owner), "contractorAgent": agent(k_reg, k_id, k_owner),
        "listing": {"kind": kind, "uri": uri, "contentHash": lhash},
        "facts": [],
    }


def _registration_key(r) -> tuple | None:
    if not isinstance(r, dict) or not isinstance(r.get("agentRegistry"), str):
        return None
    aid = r.get("agentId")
    if type(aid) is int or (isinstance(aid, str) and DECIMAL.fullmatch(aid)):
        return (r["agentRegistry"].lower(), int(aid))
    return None


def verify_listing(document: bytes | None, listing_hash: str, owner: dict) -> str:
    """§7.3 listing check, reported apart from the graph: "match", "mismatch" or "unverified"."""
    if document is None or "0x" + keccak256(document).hex() != listing_hash.lower():
        return "unverified"
    try:
        regs = json.loads(document).get("registrations")
    except (ValueError, AttributeError):
        return "mismatch"
    keys = {_registration_key(r) for r in regs} if isinstance(regs, list) else set()
    return "match" if (owner["agentRegistry"].lower(), int(owner["agentId"])) in keys else "mismatch"
