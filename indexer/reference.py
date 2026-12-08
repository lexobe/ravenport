"""The reference indexer for the SPEC §7 fact graph of two-step Ravenport.

    python indexer/reference.py <dataset-dir> <reject_all|keep_first> <outdir>

Reads <dataset-dir>/logs.json (raw eth_getLogs) and <dataset-dir>/config.json, the reader's SPEC §8 list:
the chain id, and each official proxy with its deployment transaction, the NESP deployments and the official
timelocks listed for it. It writes the tables of schema.py, decoding with eth_abi, and shares no logic
with the SQL mirror.

Layouts written here are public: Ravenport's events (contract spec §9), ERC-1967 Upgraded, OpenZeppelin
TimelockController's CallExecuted, and NESP's four public events (SPEC §9). The other SPEC §7.2 lifecycle
events are decoded from the NESP ABI artifact (.nesp/NESPCore.json), read at run time.
"""

import bisect
import json
import sys
from collections import defaultdict
from pathlib import Path

from eth_abi import decode
from eth_utils import keccak

import schema

ROOT = Path(__file__).resolve().parent.parent
ZERO = "0x" + "00" * 20
UPGRADE_TO_AND_CALL = "0x4f1ef286"

RAVENPORT_EVENTS = {
    "OrderRegistered": [("orderId", "uint256", True), ("nesp", "address", True), ("client", "address", True),
                        ("listingKind", "uint8", False), ("listingUri", "string", False),
                        ("listingHash", "bytes32", False)],
    "AgentBound": [("orderId", "uint256", True), ("identityRegistry", "address", True), ("agentId", "uint256", True),
                   ("nesp", "address", False), ("role", "uint8", False), ("agentOwner", "address", False),
                   ("wallet", "address", False)],
    "Upgraded": [("implementation", "address", True)],
}
CALL_EXECUTED = [("id", "bytes32", True), ("index", "uint256", True), ("target", "address", False),
                 ("value", "uint256", False), ("data", "bytes", False)]
NESP_PUBLIC_EVENTS = {
    "OrderCreated": [("orderId", "uint256", True), ("client", "address", True), ("contractor", "address", True),
                     ("tokenAddr", "address", False), ("dueSec", "uint48", False), ("revSec", "uint48", False),
                     ("disSec", "uint48", False), ("feeRecipient", "address", False), ("feeBps", "uint16", False)],
    "EscrowDeposited": [("orderId", "uint256", True), ("from", "address", True), ("amount", "uint256", False),
                        ("newEscrow", "uint256", False), ("via", "address", False)],
    "ForfeitPolicySet": [("orderId", "uint256", True), ("policy", "uint8", False)],
    "Accepted": [("orderId", "uint256", True), ("escrow", "uint256", False)],
}

# SPEC §7.4: values that make an otherwise well-encoded Ravenport log absent.
VALID = {
    "OrderRegistered": lambda a: a["listingKind"] in ("0", "1"),
    "AgentBound": lambda a: a["role"] in ("0", "1") and a["identityRegistry"] != ZERO,
}


def canon(typ, value):
    if typ == "address":
        return value.lower()
    if typ.startswith("uint"):
        return str(value)
    if typ in ("bytes32", "bytes", "string"):
        return "0x" + value.hex()
    raise ValueError(typ)


class Event:
    def __init__(self, name, inputs):
        self.name = name
        self.topic0 = "0x" + keccak(text=f"{name}({','.join(t for _, t, _ in inputs)})").hex()
        self.indexed = [(n, t) for n, t, ix in inputs if ix]
        self.plain = [(n, t) for n, t, ix in inputs if not ix]

    def decode(self, topics, data):
        """{arg: canonical value}, or None when the log is absent under SPEC §7.4.

        `string` is read as raw bytes, so a listingUri that is not UTF-8 still decodes (SPEC §7.1)."""
        if len(topics) != 1 + len(self.indexed):
            return None
        try:
            out = {n: canon(t, decode([t], topic)[0]) for (n, t), topic in zip(self.indexed, topics[1:])}
            values = decode(["bytes" if t == "string" else t for _, t in self.plain], data)
        except Exception:
            return None
        out.update((n, canon(t, v)) for (n, t), v in zip(self.plain, values))
        return out if VALID.get(self.name, lambda a: True)(out) else None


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


def upgrade_target(call):
    """The implementation a timelock call names, or None unless its data is upgradeToAndCall with at least one
    clean address word (SPEC §7.3, §7.4)."""
    data = call["data"]
    if not data.startswith(UPGRADE_TO_AND_CALL) or len(data) < 2 + 8 + 64:
        return None
    first = data[10:74]
    return "0x" + first[24:] if first[:24] == "0" * 24 else None


def index(logs, config, nesp_abi, rule):
    assert rule in schema.DUPLICATE_RULES
    chain = str(config["chainId"])
    proxies = {p.lower(): {"deployment_tx": v["deployment_tx"].lower(), "nesps": {n.lower() for n in v["nesps"]},
                           "timelocks": {t.lower() for t in v["timelocks"]}}
               for p, v in config["proxies"].items()}
    timelocks = set().union(*(p["timelocks"] for p in proxies.values()))
    ravenport = {e.topic0: e for e in (Event(n, i) for n, i in RAVENPORT_EVENTS.items())}
    call_executed = Event("CallExecuted", CALL_EXECUTED)
    nesp = {e.topic0: e for e in nesp_events(nesp_abi)}

    changes = defaultdict(list)          # proxy -> [(position, implementation)]: SPEC §7.3 implementation changes
    upgraded = defaultdict(list)         # (tx, proxy) -> [(position, implementation)] of decoded Upgraded logs
    last_call = {}                       # (tx, timelock) -> position of its latest decoded CallExecuted
    registered, bound, malformed = [], [], []
    created = defaultdict(list)          # (emitter, orderId) -> OrderCreated in log order
    first_accepted = {}                  # (emitter, orderId) -> position of the first Accepted
    lifecycle = defaultdict(list)        # (emitter, orderId) -> lifecycle rows

    for lg in sorted(logs, key=lambda x: (int(x["blockNumber"], 16), int(x["logIndex"], 16))):
        if not lg["topics"]:
            continue
        t0, emitter = lg["topics"][0].lower(), lg["address"].lower()
        at = {"tx_hash": lg["transactionHash"].lower(), "block_number": str(int(lg["blockNumber"], 16)),
              "log_index": str(int(lg["logIndex"], 16)), "pos": (int(lg["blockNumber"], 16), int(lg["logIndex"], 16))}
        topics, data = [bytes.fromhex(t[2:]) for t in lg["topics"]], bytes.fromhex(lg["data"][2:])

        if t0 in ravenport and emitter in proxies:
            ev = ravenport[t0]
            args = ev.decode(topics, data)
            if args is None:
                malformed.append({"emitter": emitter, "event": ev.name, **at})
            elif ev.name == "Upgraded":
                upgraded[(at["tx_hash"], emitter)].append((at["pos"], args["implementation"]))
                # §7.3: the proxy's Upgraded in its deployment transaction gives the first implementation.
                if at["tx_hash"] == proxies[emitter]["deployment_tx"]:
                    changes[emitter].append((at["pos"], args["implementation"]))
            else:
                (registered if ev.name == "OrderRegistered" else bound).append(
                    {"proxy": emitter, "event": ev.name, **at, **args})
            continue

        if t0 == call_executed.topic0 and emitter in timelocks:
            call = call_executed.decode(topics, data)
            if call is None:
                malformed.append({"emitter": emitter, "event": "CallExecuted", **at})
                continue
            target, new = call["target"], upgrade_target(call)
            previous = last_call.get((at["tx_hash"], emitter))
            last_call[(at["tx_hash"], emitter)] = at["pos"]
            # §7.3: an upgradeToAndCall from a timelock listed for the target proxy takes effect at the first
            # Upgraded naming the same implementation that the proxy emitted among the call's own logs: in the same
            # transaction, after the same timelock's previous CallExecuted and before this one.
            if new and target in proxies and emitter in proxies[target]["timelocks"]:
                own = [p for p, i in upgraded[(at["tx_hash"], target)]
                       if i == new and p < at["pos"] and (previous is None or p > previous)]
                if own:
                    changes[target].append((min(own), new))
            continue

        ev = nesp.get(t0)
        args = ev and ev.decode(topics, data)
        if not args:
            continue
        key = (emitter, args["orderId"])
        if ev.name == "OrderCreated":
            created[key].append({**args, "pos": at["pos"]})
        if ev.name == "Accepted":
            first_accepted.setdefault(key, at["pos"])
        rest = {k: v for k, v in args.items() if k != "orderId"}
        lifecycle[key].append({"chain_id": chain, "nesp": emitter, "order_id": args["orderId"],
                               "block_number": at["block_number"], "log_index": at["log_index"],
                               "tx_hash": at["tx_hash"], "block_time": str(int(lg["blockTimestamp"], 16)),
                               "event": ev.name, "args": json.dumps(rest, sort_keys=True, separators=(",", ":"))})

    # §7.3: each OrderRegistered and AgentBound carries the latest change for its proxy before it.
    for proxy in changes:
        changes[proxy].sort()
    for x in registered + bound:
        before = changes[x["proxy"]][:bisect.bisect_left(changes[x["proxy"]], (x["pos"],))]
        x["implementation"] = before[-1][1] if before else None

    # §7.3 edge rule, each check against NESP's events for (nesp, orderId).
    def registration_reasons(r):
        orders = created.get((r["nesp"], r["orderId"]), [])
        same_client = [c for c in orders if c["client"] == r["client"]]
        r["created"] = next((c for c in same_client if c["pos"] < r["pos"]), None)
        accepted = first_accepted.get((r["nesp"], r["orderId"]))
        checks = {
            "unlisted_nesp": r["nesp"] not in proxies[r["proxy"]]["nesps"],
            "no_order_created": not orders,
            "client_mismatch": bool(orders) and not same_client,
            "before_order_created": bool(same_client) and r["created"] is None,
            "after_accepted": accepted is not None and accepted < r["pos"],
        }
        return sorted(reason for reason, failed in checks.items() if failed)

    for r in registered:
        r["reasons"] = registration_reasons(r)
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
        party = {"0": e["created"]["client"], "1": e["created"]["contractor"]}[b["role"]]
        accepted = first_accepted.get((b["nesp"], b["orderId"]))
        checks = {
            "other_proxy": b["proxy"] != e["proxy"],
            "before_registration": b["pos"] < e["pos"],
            "not_in_registration_tx": b["role"] == "0" and b["tx_hash"] != e["tx_hash"],
            "wallet_mismatch": b["wallet"] != party,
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
    for (nesp_addr, order_id), r in edges.items():
        b = bindings.get((nesp_addr, order_id, {"0": "1", "1": "0"}[r["listingKind"]]))
        if b:
            listings.add((f"eip155:{chain}:{b['identityRegistry']}", b["agentId"], r["listingUri"], r["listingHash"]))
    listing_rows = [dict(zip(("agent_registry", "agent_id", "listing_uri_hex", "listing_hash"), x)) for x in listings]

    tags = [{"proxy": x["proxy"], "tx_hash": x["tx_hash"], "block_number": x["block_number"],
             "log_index": x["log_index"], "event": x["event"], "implementation": x["implementation"],
             "nesp": x["nesp"], "order_id": x["orderId"], "role": x.get("role"),
             "status": "rejected" if x["reasons"] else "accepted", "reasons": ",".join(x["reasons"])}
            for x in registered + bound]

    return {
        "agents": [{"agent_registry": r, "agent_id": i} for r, i in
                   {(b["agent_registry"], b["agent_id"]) for b in out_bindings}],
        "wallets": [{"address": w} for w in {e[k] for e in out_edges for k in ("client", "contractor")}],
        "listings": listing_rows,
        "edges": out_edges,
        "bindings": out_bindings,
        "lifecycle": [row for key in edges for row in lifecycle[key]],
        "tags": tags,
        "malformed": [{k: m[k] for k in schema.TABLES["malformed"]} for m in malformed],
        "listing_checks": listing_checks(listing_rows),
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
    config = json.loads((dataset / "config.json").read_text())
    logs = json.loads((dataset / "logs.json").read_text())
    nesp_abi = json.loads((ROOT / ".nesp" / "NESPCore.json").read_text())["abi"]
    tables = index(logs, config, nesp_abi, rule)
    for table, digest in schema.write_canonical(tables, outdir).items():
        print(f"{table:15} {len(tables[table]):5} {digest[:16]}")


if __name__ == "__main__":
    main()
