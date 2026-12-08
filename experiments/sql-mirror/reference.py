"""An independent fact-graph indexer for SPEC §7.1–§7.3, written from the SPEC with eth_abi.

It reads the raw eth_getLogs output, not the SQL `logs` table, and shares no code with the SQL mirror.
Event layouts come from the ABIs: Ravenport's from out/ (forge build), NESP's from .nesp/NESPCore.json.
"""

from collections import defaultdict

from eth_abi import decode
from eth_utils import keccak

ZERO = "0x" + "00" * 20


def signature(ev):
    return f"{ev['name']}({','.join(i['type'] for i in ev['inputs'])})"


def canon(typ, v):
    if typ == "address":
        return v.lower()
    if typ.startswith("uint") or typ.startswith("int") or typ == "bool":
        return str(int(v))
    if typ.startswith("bytes"):
        return "0x" + v.hex()
    raise ValueError(typ)


class Decoder:
    """topic0 -> event; decodes a log into {arg: value} or None when the log does not fit the ABI."""

    def __init__(self, *abis):
        self.events = {}
        for abi in abis:
            for ev in abi:
                if ev["type"] == "event" and not ev.get("anonymous"):
                    self.events["0x" + keccak(text=signature(ev)).hex()] = ev

    def __call__(self, log):
        ev = self.events.get(log["topics"][0]) if log["topics"] else None
        if ev is None:
            return None, None
        indexed = [i for i in ev["inputs"] if i["indexed"]]
        plain = [i for i in ev["inputs"] if not i["indexed"]]
        if len(log["topics"]) - 1 < len(indexed):
            return ev["name"], None
        try:
            # `string` decodes as raw bytes so that invalid UTF-8 survives; text is derived later.
            vals = decode(["bytes" if i["type"] == "string" else i["type"] for i in plain], bytes.fromhex(log["data"][2:]))
            out = {i["name"]: canon(i["type"], decode([i["type"]], bytes.fromhex(t[2:]))[0])
                   for i, t in zip(indexed, log["topics"][1:])}
        except Exception:
            return ev["name"], None
        for i, v in zip(plain, vals):
            out[i["name"]] = v if i["type"] == "string" else canon(i["type"], v)
        return ev["name"], out


def utf8(b):
    try:
        return b.decode("utf-8")
    except UnicodeDecodeError:
        return None


def index(logs, chain_id, proxies, ravenport_abi, nesp_abi):
    rp = Decoder(ravenport_abi)
    nesp = Decoder(nesp_abi)
    nesp_order_events = {e["name"] for e in nesp_abi if e["type"] == "event" and any(i["name"] == "orderId" for i in e["inputs"])}
    proxies = {p.lower() for p in proxies}
    logs = sorted(logs, key=lambda lg: (int(lg["blockNumber"], 16), int(lg["logIndex"], 16)))

    impl = {}
    placed = []
    revocations = []
    created_for = defaultdict(set)  # tx -> {(emitter, orderId, creator)}
    nesp_rows = []
    for lg in logs:
        emitter = lg["address"].lower()
        pos = dict(tx_hash=lg["transactionHash"].lower(), block_number=str(int(lg["blockNumber"], 16)),
                   log_index=str(int(lg["logIndex"], 16)), block_time=str(int(lg["blockTimestamp"], 16)))
        if emitter in proxies:
            name, a = rp(lg)
            if name == "Upgraded" and a:
                impl[emitter] = a["implementation"]
            elif name == "OrderPlaced" and a:
                placed.append({**pos, "proxy": emitter, "implementation": impl.get(emitter), **a})
            elif name == "AuthRevoked" and a:
                revocations.append({"proxy": emitter, **{k: pos[k] for k in ("tx_hash", "block_number", "log_index")},
                                    "agent_registry": f"eip155:{chain_id}:{a['identityRegistry']}",
                                    "agent_id": a["agentId"], "nonce": a["nonce"]})
            continue
        name, a = nesp(lg)
        if a is None or name not in nesp_order_events:
            continue
        if name == "OrderCreatedFor":
            created_for[pos["tx_hash"]].add((emitter, a["orderId"], a["creator"]))
        nesp_rows.append((emitter, pos, name, a))

    # §7.3: an edge needs OrderPlaced from the proxy and, in the same transaction, OrderCreatedFor
    # from the contract its `nesp` names, with the same orderId and the proxy as creator.
    order_placed, edges = [], []
    for p in placed:
        is_edge = (p["nesp"], p["orderId"], p["proxy"]) in created_for[p["tx_hash"]]
        order_placed.append({"proxy": p["proxy"], "tx_hash": p["tx_hash"], "log_index": p["log_index"],
                             "implementation": p["implementation"], "nesp": p["nesp"], "order_id": p["orderId"],
                             "is_edge": str(is_edge).lower()})
        if is_edge:
            edges.append(p)

    out_edges, bindings, listings, changes = [], [], set(), []
    last_owner = {}
    for p in edges:
        key = dict(chain_id=str(chain_id), nesp=p["nesp"], order_id=p["orderId"])
        out_edges.append({**key, "proxy": p["proxy"], "implementation": p["implementation"], "tx_hash": p["tx_hash"],
                          "block_number": p["block_number"], "log_index": p["log_index"], "block_time": p["block_time"],
                          "client": p["client"], "contractor": p["contractor"], "listing_kind": p["listingKind"],
                          "listing_uri_hex": p["listingUri"].hex(), "listing_uri": utf8(p["listingUri"]),
                          "listing_hash": p["listingHash"]})
        for role in ("client", "contractor"):
            reg = p[f"{role}Registry"]
            if reg == ZERO:
                continue  # empty slot, whatever agentId and owner the event carries
            agent = (f"eip155:{chain_id}:{reg}", p[f"{role}AgentId"])
            owner = p[f"{role}Owner"]
            bindings.append({**key, "block_number": p["block_number"], "log_index": p["log_index"], "role": role,
                             "agent_registry": agent[0], "agent_id": agent[1], "wallet": p[role], "owner": owner})
            if (p["listingKind"], role) in (("0", "contractor"), ("1", "client")):
                listings.add((*agent, p["listingUri"].hex(), utf8(p["listingUri"]), p["listingHash"]))
            prev = last_owner.get(agent)
            if prev and prev[2] != owner:
                changes.append({"agent_registry": agent[0], "agent_id": agent[1], "prev_nesp": prev[0],
                                "prev_order_id": prev[1], "prev_owner": prev[2], "nesp": p["nesp"],
                                "order_id": p["orderId"], "owner": owner})
            last_owner[agent] = (p["nesp"], p["orderId"], owner)

    edge_keys = {(e["nesp"], e["order_id"]) for e in out_edges}
    lifecycle = []
    for emitter, pos, name, a in nesp_rows:
        if (emitter, a["orderId"]) not in edge_keys:
            continue  # not placed through Ravenport: outside the graph (SPEC §7.1)
        for arg, value in a.items():
            if arg != "orderId":
                lifecycle.append({"chain_id": str(chain_id), "nesp": emitter, "order_id": a["orderId"], **pos,
                                  "event": name, "arg": arg, "value": value})

    return {
        "out_order_placed": order_placed,
        "out_edges": out_edges,
        "out_bindings": bindings,
        "out_agent_nodes": [dict(agent_registry=r, agent_id=i) for r, i in {(b["agent_registry"], b["agent_id"]) for b in bindings}],
        "out_wallet_nodes": [dict(address=w) for w in {e[k] for e in out_edges for k in ("client", "contractor")}],
        "out_listing_nodes": [dict(zip(("agent_registry", "agent_id", "listing_uri_hex", "listing_uri", "listing_hash"), x))
                              for x in listings],
        "out_owner_changes": changes,
        "out_lifecycle": lifecycle,
        "out_auth_revocations": revocations,
    }
