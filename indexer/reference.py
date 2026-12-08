"""The reference indexer for the SPEC §7 fact graph of two-step Ravenport.

    python indexer/reference.py <dataset-dir> <reject_all|keep_first> <outdir>

Reads <dataset-dir>/logs.json (raw eth_getLogs) and <dataset-dir>/config.json (chain id and the official
proxies) and writes the tables of schema.py. It decodes with eth_abi and shares no logic with the SQL mirror.

Layouts written here are public: Ravenport's events (contract spec §9), ERC-1967 Upgraded, and NESP's
OrderCreated and Accepted (SPEC §9). The other SPEC §7.2 lifecycle events are decoded from the NESP ABI
artifact (.nesp/NESPCore.json), read at run time.
"""

import json
import sys
from collections import defaultdict
from pathlib import Path

from eth_abi import decode
from eth_utils import keccak

import schema

ROOT = Path(__file__).resolve().parent.parent

RAVENPORT_EVENTS = {
    "OrderRegistered": [("orderId", "uint256", True), ("nesp", "address", True), ("client", "address", True),
                        ("listingKind", "uint8", False), ("listingUri", "string", False),
                        ("listingHash", "bytes32", False)],
    "AgentBound": [("orderId", "uint256", True), ("identityRegistry", "address", True), ("agentId", "uint256", True),
                   ("nesp", "address", False), ("role", "uint8", False), ("agentOwner", "address", False),
                   ("wallet", "address", False)],
    "Upgraded": [("implementation", "address", True)],
}
NESP_PUBLIC_EVENTS = {
    "OrderCreated": [("orderId", "uint256", True), ("client", "address", True), ("contractor", "address", True),
                     ("tokenAddr", "address", False), ("dueSec", "uint48", False), ("revSec", "uint48", False),
                     ("disSec", "uint48", False), ("feeRecipient", "address", False), ("feeBps", "uint16", False)],
    "EscrowDeposited": [("orderId", "uint256", True), ("from", "address", True), ("amount", "uint256", False),
                        ("newEscrow", "uint256", False), ("via", "address", False)],
    "Accepted": [("orderId", "uint256", True), ("escrow", "uint256", False)],
}


def canon(typ, value):
    if typ == "address":
        return value.lower()
    if typ.startswith("uint"):
        return str(value)
    if typ in ("bytes32", "string"):
        return "0x" + value.hex()
    raise ValueError(typ)


class Event:
    def __init__(self, name, inputs):
        self.name = name
        self.topic0 = "0x" + keccak(text=f"{name}({','.join(t for _, t, _ in inputs)})").hex()
        self.indexed = [(n, t) for n, t, ix in inputs if ix]
        self.plain = [(n, t) for n, t, ix in inputs if not ix]

    def decode(self, topics, data):
        """{arg: canonical value}, or None when the log is not a strict ABI encoding of this event (SPEC §7.4).

        `string` is read as raw bytes, so a listingUri that is not UTF-8 still decodes (SPEC §7.1)."""
        if len(topics) != 1 + len(self.indexed):
            return None
        try:
            out = {n: canon(t, decode([t], topic)[0]) for (n, t), topic in zip(self.indexed, topics[1:])}
            values = decode(["bytes" if t == "string" else t for _, t in self.plain], data)
        except Exception:
            return None
        out.update((n, canon(t, v)) for (n, t), v in zip(self.plain, values))
        return out


def nesp_events(nesp_abi):
    """SPEC §7.2's lifecycle events. Public layouts come from this file, the rest from the artifact."""
    abi = {e["name"]: e for e in nesp_abi if e["type"] == "event"}
    events = []
    for name in schema.LIFECYCLE_EVENTS:
        from_abi = [(i["name"], i["type"], i["indexed"]) for i in abi[name]["inputs"]]
        if name in NESP_PUBLIC_EVENTS:
            assert from_abi == NESP_PUBLIC_EVENTS[name], f"NESP's {name} differs from SPEC §9"
        assert ("orderId", "uint256", True) in from_abi, name
        events.append(Event(name, NESP_PUBLIC_EVENTS.get(name, from_abi)))
    return events


def survivors(candidates, rule):
    """SPEC §10 item 15, open: which of several qualifying events for one key count."""
    if rule == "keep_first":
        return candidates[:1]
    return candidates if len(candidates) == 1 else []


def index(logs, chain_id, proxies, nesp_abi, rule):
    assert rule in schema.DUPLICATE_RULES
    chain = str(chain_id)
    proxies = {p.lower() for p in proxies}
    by_topic = {e.topic0: e for e in [Event(n, i) for n, i in RAVENPORT_EVENTS.items()] + nesp_events(nesp_abi)}

    impl = {}
    registered, bound, malformed = [], [], []
    created = defaultdict(list)          # (emitter, orderId) -> OrderCreated in log order
    first_accepted = {}                  # (emitter, orderId) -> position of the first Accepted
    lifecycle = defaultdict(list)        # (emitter, orderId) -> lifecycle rows

    for lg in sorted(logs, key=lambda x: (int(x["blockNumber"], 16), int(x["logIndex"], 16))):
        if not lg["topics"]:
            continue
        ev = by_topic.get(lg["topics"][0].lower())
        if ev is None:
            continue
        emitter = lg["address"].lower()
        at = {"tx_hash": lg["transactionHash"].lower(), "block_number": str(int(lg["blockNumber"], 16)),
              "log_index": str(int(lg["logIndex"], 16)), "pos": (int(lg["blockNumber"], 16), int(lg["logIndex"], 16))}
        args = ev.decode([bytes.fromhex(t[2:]) for t in lg["topics"]], bytes.fromhex(lg["data"][2:]))

        if ev.name in RAVENPORT_EVENTS:
            if emitter not in proxies:
                continue
            if args is None:
                malformed.append({"emitter": emitter, "event": ev.name, **at})
            elif ev.name == "Upgraded":
                impl[emitter] = args["implementation"]
            else:
                (registered if ev.name == "OrderRegistered" else bound).append(
                    {"proxy": emitter, "event": ev.name, "implementation": impl.get(emitter), **at, **args})
            continue

        if args is None:
            continue
        key = (emitter, args["orderId"])
        if ev.name == "OrderCreated":
            created[key].append(args)
        if ev.name == "Accepted":
            first_accepted.setdefault(key, at["pos"])
        rest = {k: v for k, v in args.items() if k != "orderId"}
        lifecycle[key].append({"chain_id": chain, "nesp": emitter, "order_id": args["orderId"],
                               "block_number": at["block_number"], "log_index": at["log_index"],
                               "tx_hash": at["tx_hash"], "block_time": str(int(lg["blockTimestamp"], 16)),
                               "event": ev.name, "args": json.dumps(rest, sort_keys=True, separators=(",", ":"))})

    # §7.3 edge rule: the OrderRegistered, plus an OrderCreated from the contract its `nesp` names, with the
    # same orderId and client.
    for r in registered:
        orders = created.get((r["nesp"], r["orderId"]), [])
        r["created"] = next((c for c in orders if c["client"] == r["client"]), None)
        r["reasons"] = [] if r["created"] else ["client_mismatch"] if orders else ["no_order_created"]
    edges = {}
    for key, rs in group(registered, lambda r: (r["nesp"], r["orderId"])).items():
        kept = survivors(rs, rule)
        for r in rs:
            if r not in kept:
                r["reasons"] = ["duplicate"]
        if kept:
            edges[key] = kept[0]

    # §7.3 binding rule, each check against the edge's OrderRegistered and NESP's events for the order.
    def binding_reasons(b):
        e = edges.get((b["nesp"], b["orderId"]))
        if e is None:
            return ["no_edge"]
        party = {"0": e["created"]["client"], "1": e["created"]["contractor"]}.get(b["role"])
        accepted = first_accepted.get((b["nesp"], b["orderId"]))
        checks = {
            "other_proxy": b["proxy"] != e["proxy"],
            "bad_role": party is None,
            "before_registration": b["pos"] < e["pos"],
            "not_in_registration_tx": b["role"] == "0" and b["tx_hash"] != e["tx_hash"],
            "wallet_mismatch": party is not None and b["wallet"] != party,
            "after_accepted": accepted is not None and accepted < b["pos"],
        }
        return sorted(reason for reason, failed in checks.items() if failed)

    for b in bound:
        b["reasons"] = binding_reasons(b)
    bindings = {}
    for key, bs in group(bound, lambda b: (b["nesp"], b["orderId"], b["role"])).items():
        kept = survivors(bs, rule)
        for b in bs:
            if b not in kept:
                b["reasons"] = ["duplicate"]
        if kept:
            bindings[key] = kept[0]

    out_edges = [{"chain_id": chain, "nesp": r["nesp"], "order_id": r["orderId"], "proxy": r["proxy"],
                  "client": r["client"], "contractor": r["created"]["contractor"], "listing_kind": r["listingKind"],
                  "listing_uri_hex": r["listingUri"], "listing_hash": r["listingHash"], "tx_hash": r["tx_hash"],
                  "block_number": r["block_number"], "log_index": r["log_index"],
                  "implementation": r["implementation"]} for r in edges.values()]
    out_bindings = [{"chain_id": chain, "nesp": b["nesp"], "order_id": b["orderId"], "role": b["role"],
                     "agent_registry": f"eip155:{chain}:{b['identityRegistry']}", "agent_id": b["agentId"],
                     "agent_owner": b["agentOwner"], "wallet": b["wallet"], "proxy": b["proxy"],
                     "tx_hash": b["tx_hash"], "block_number": b["block_number"], "log_index": b["log_index"],
                     "implementation": b["implementation"]} for b in bindings.values()]

    # §7.3: a listing belongs to the contractor's agent for a service, the client's for a demand.
    listings = set()
    for (nesp, order_id), r in edges.items():
        owner_role = {"0": "1", "1": "0"}.get(r["listingKind"])
        b = bindings.get((nesp, order_id, owner_role))
        if b:
            listings.add((f"eip155:{chain}:{b['identityRegistry']}", b["agentId"], r["listingUri"], r["listingHash"]))
    listing_cols = ("agent_registry", "agent_id", "listing_uri_hex", "listing_hash")

    tags = [{"proxy": x["proxy"], "tx_hash": x["tx_hash"], "block_number": x["block_number"],
             "log_index": x["log_index"], "event": x["event"], "implementation": x["implementation"],
             "nesp": x["nesp"], "order_id": x["orderId"], "role": x.get("role"),
             "status": "rejected" if x["reasons"] else "accepted", "reasons": ",".join(x["reasons"])}
            for x in registered + bound]

    return {
        "agents": [{"agent_registry": r, "agent_id": i} for r, i in
                   {(b["agent_registry"], b["agent_id"]) for b in out_bindings}],
        "wallets": [{"address": w} for w in {e[k] for e in out_edges for k in ("client", "contractor")}],
        "listings": [dict(zip(listing_cols, x)) for x in listings],
        "edges": out_edges,
        "bindings": out_bindings,
        "lifecycle": [row for key in edges for row in lifecycle[key]],
        "tags": tags,
        "malformed": [{k: m[k] for k in schema.TABLES["malformed"]} for m in malformed],
        "listing_checks": listing_checks([dict(zip(listing_cols, x)) for x in listings]),
    }


def listing_checks(listings):
    """SPEC §7.3's listing check needs the archived document bytes; out of scope, so every node is unchecked."""
    return [{**x, "result": "unchecked"} for x in listings]


def group(items, key):
    out = defaultdict(list)
    for x in items:
        if not x["reasons"]:
            out[key(x)].append(x)
    return out


def main():
    dataset, rule, outdir = Path(sys.argv[1]), sys.argv[2], sys.argv[3]
    cfg = json.loads((dataset / "config.json").read_text())
    logs = json.loads((dataset / "logs.json").read_text())
    nesp_abi = json.loads((ROOT / ".nesp" / "NESPCore.json").read_text())["abi"]
    tables = index(logs, cfg["chainId"], cfg["proxies"], nesp_abi, rule)
    for table, digest in schema.write_canonical(tables, outdir).items():
        print(f"{table:15} {len(tables[table]):5} {digest[:16]}")


if __name__ == "__main__":
    main()
