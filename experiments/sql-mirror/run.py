"""Builds the fact graph twice from out/logs.json (DuckDB SQL and reference.py), compares them row by
row, checks both against what market.py meant to produce, and writes results.json.

Run market.py first. NESP's ABI is read from .nesp/NESPCore.json; the NESP decoding SQL generated from
it goes to out/nesp_events.sql, which git ignores.
"""

import json
from collections import Counter
from pathlib import Path

import duckdb
from eth_utils import keccak

import reference

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
OUT = HERE / "out"

COLUMNS = {
    "out_order_placed": ["proxy", "tx_hash", "log_index", "implementation", "nesp", "order_id", "is_edge"],
    "out_edges": ["chain_id", "nesp", "order_id", "proxy", "implementation", "tx_hash", "block_number", "log_index",
                  "block_time", "client", "contractor", "listing_kind", "listing_uri_hex", "listing_uri", "listing_hash"],
    "out_bindings": ["chain_id", "nesp", "order_id", "block_number", "log_index", "role", "agent_registry", "agent_id",
                     "wallet", "owner"],
    "out_agent_nodes": ["agent_registry", "agent_id"],
    "out_wallet_nodes": ["address"],
    "out_listing_nodes": ["agent_registry", "agent_id", "listing_uri_hex", "listing_uri", "listing_hash"],
    "out_owner_changes": ["agent_registry", "agent_id", "prev_nesp", "prev_order_id", "prev_owner", "nesp", "order_id",
                          "owner"],
    "out_lifecycle": ["chain_id", "nesp", "order_id", "block_number", "log_index", "tx_hash", "block_time", "event",
                      "arg", "value"],
    "out_auth_revocations": ["proxy", "tx_hash", "block_number", "log_index", "agent_registry", "agent_id", "nonce"],
}

# SPEC §7.2's table of lifecycle facts, by NESP event name.
SPEC_LIFECYCLE_EVENTS = {"OrderCreated", "OrderCreatedFor", "EscrowDeposited", "Accepted", "ReadyMarked", "DueExtended",
                         "ReviewExtended", "DisputeRaised", "Settled", "AmountSettled", "Forfeited", "Cancelled",
                         "BalanceCredited"}


def nesp_events_sql(abi):
    """One SELECT per decoded argument of every NESP event that carries an orderId."""
    parts = []
    for ev in abi:
        if ev["type"] != "event" or not any(i["name"] == "orderId" for i in ev["inputs"]):
            continue
        topic = "0x" + keccak(text=reference.signature(ev)).hex()
        exprs, checks, t, d = {}, [], 0, 0
        for i in ev["inputs"]:
            if i["indexed"]:
                t += 1
                w = f"tword(topic{t})"
            else:
                w = f"word(data, {d})"
                d += 1
            typ = i["type"]
            if typ == "address":
                exprs[i["name"]] = f"addr({w})"
                checks.append(f"fits({w}, 160)")
            elif typ.startswith("uint"):
                exprs[i["name"]] = f"u256({w})"
                bits = int(typ[4:] or 256)
                if bits < 256:
                    checks.append(f"fits({w}, {bits})")
            elif typ == "bytes32":
                exprs[i["name"]] = f"'0x' || {w}"
            else:
                raise ValueError(f"{ev['name']}.{i['name']}: {typ}")
        where = " AND ".join([f"topic0 = '{topic}'", f"length(data) >= {2 + 64 * d}"]
                             + ([f"topic{t} IS NOT NULL"] if t else []) + checks)
        for arg, expr in exprs.items():
            if arg != "orderId":
                parts.append(
                    f"SELECT contract_address, tx_hash, block_number, \"index\" AS log_index, block_time, "
                    f"'{ev['name']}' AS event, {exprs['orderId']} AS order_id, '{arg}' AS arg, {expr} AS value "
                    f"FROM logs WHERE {where}"
                )
    return "CREATE OR REPLACE VIEW nesp_args AS\n" + "\nUNION ALL\n".join(parts) + ";\n"


# Each mutation breaks one rule in the SQL. The comparison must catch every one, or agreement means little.
MUTATIONS = {
    "lenient_abi_decoding": [
        ("decode.sql", "AS substr(w, 1, (256 - bits) // 4) = repeat('0', (256 - bits) // 4);", "AS true;"),
        ("decode.sql", "WHERE off >= 32 * head_words AND", "WHERE"),
        ("decode.sql", "off + 32 + len + pad <= size", "off + 32 + len <= size"),
        ("decode.sql", "AND substr(data, 3 + 2 * (off + 32 + len), 2 * pad) = repeat('0', 2 * pad)", ""),
    ],
    "edge_rule_without_creator_check": [("mirror.sql", "AND c.value = o.proxy", "")],
    "edge_rule_without_same_tx": [("mirror.sql", "AND c.tx_hash = o.tx_hash", "")],
    "edge_rule_without_emitter_check": [("mirror.sql", "AND c.contract_address = o.nesp", "")],
    "lifecycle_join_by_orderId_only": [("mirror.sql", "e.nesp = a.contract_address AND e.order_id", "e.order_id")],
    "implementation_tag_from_first_upgrade": [
        ("mirror.sql", "last_value(implementation IGNORE NULLS)", "first_value(implementation IGNORE NULLS)")],
    "empty_slot_by_agentId": [
        ("mirror.sql", "WHERE o.client_registry <> '0x0000000000000000000000000000000000000000'", "WHERE o.client_agent_id <> '0'"),
        ("mirror.sql", "WHERE o.contractor_registry <> '0x0000000000000000000000000000000000000000'",
         "WHERE o.contractor_agent_id <> '0'"),
    ],
    "uint256_high_bits_dropped": [("decode.sql", "WHEN substr(w, 1, 32) = repeat('0', 32) THEN", "WHEN true THEN")],
    "string_offset_assumed_canonical": [("decode.sql", "u32(word(data, i)) AS off", "32 * head_words AS off")],
}


def run_sql(chain_id, proxies, nesp_abi, mutation=()):
    src = {f: (HERE / f).read_text() for f in ("load.sql", "decode.sql", "mirror.sql")}
    for f, old, new in mutation:
        assert old in src[f], (f, old)
        src[f] = src[f].replace(old, new)
    db = duckdb.connect()
    db.execute(src["load.sql"].replace("$LOGS_JSON", str(OUT / "logs.json")))
    db.execute("CREATE TABLE params AS SELECT ?::BIGINT AS chain_id", [chain_id])
    db.execute("CREATE TABLE cfg_proxies (proxy VARCHAR)")
    db.executemany("INSERT INTO cfg_proxies VALUES (?)", [[p.lower()] for p in proxies])
    db.execute(src["decode.sql"])
    generated = nesp_events_sql(nesp_abi)
    (OUT / "nesp_events.sql").write_text(generated)
    db.execute(generated)
    db.execute(src["mirror.sql"])
    tables = {}
    for table, cols in COLUMNS.items():
        rows = db.execute(f"SELECT {', '.join(cols)} FROM {table}").fetchall()
        tables[table] = [dict(zip(cols, (None if v is None else str(v).lower() if isinstance(v, bool) else str(v) for v in r)))
                         for r in rows]
    return tables


def rows(table, data):
    return Counter(tuple(r.get(c) for c in COLUMNS[table]) for r in data[table])


def compare(sql, ref):
    out = {}
    for table in COLUMNS:
        a, b = rows(table, sql), rows(table, ref)
        out[table] = {"sql_rows": sum(a.values()), "reference_rows": sum(b.values()),
                      "only_sql": [list(k) for k in (a - b)], "only_reference": [list(k) for k in (b - a)]}
    return out


def check_expected(g, exp, labels):
    """Facts the market meant to create, checked against one implementation's output."""
    problems = []
    edges = Counter((e["nesp"], e["order_id"]) for e in g["out_edges"])
    by_key = {(e["nesp"], e["order_id"]): e for e in g["out_edges"]}
    binds = {}
    for b in g["out_bindings"]:
        binds.setdefault((b["nesp"], b["order_id"]), []).append(b)
    chain = g["out_edges"][0]["chain_id"]
    for x in exp["edges"]:
        key = (x["nesp"], x["orderId"])
        e = by_key.get(key)
        if edges[key] != 1 or e is None:
            problems.append(f"{x['tag']}: expected one edge, got {edges[key]}")
            continue
        for f, col in (("implementation", "implementation"), ("client", "client"), ("contractor", "contractor"),
                       ("listingUri", "listing_uri")):
            if e[col] != x[f]:
                problems.append(f"{x['tag']}: {col} {e[col]} != {x[f]}")
        if e["listing_kind"] != str(x["listingKind"]):
            problems.append(f"{x['tag']}: listing_kind")
        want = sorted((b["role"], f"eip155:{chain}:{b['registry']}", b["agentId"], b["wallet"], b["owner"]) for b in x["bindings"])
        got = sorted((b["role"], b["agent_registry"], b["agent_id"], b["wallet"], b["owner"]) for b in binds.get(key, []))
        if want != got:
            problems.append(f"{x['tag']}: bindings {got} != {want}")
    for x in exp["non_edges"]:
        if edges[(x["nesp"], x["orderId"])]:
            problems.append(f"{x['tag']}: must not be an edge")
        if any((r["nesp"], r["order_id"]) == (x["nesp"], x["orderId"]) for r in g["out_lifecycle"]):
            problems.append(f"{x['tag']}: has lifecycle rows")
    for x in exp["malformed"]:
        if edges[(x["nesp"], x["orderId"])]:
            problems.append(f"{x['tag']}: a non-canonical encoding formed an edge")
    dup = exp["duplicate_key"]
    dup_count = edges[(dup["nesp"], dup["orderId"])]
    expected_keys = {(x["nesp"], x["orderId"]) for x in exp["edges"]} | {(dup["nesp"], dup["orderId"])}
    if set(edges) != expected_keys:
        problems.append(f"unexpected edge keys {set(edges) ^ expected_keys}")
    got_changes = {(c["prev_owner"], c["owner"]) for c in g["out_owner_changes"]}
    for x in exp["owner_changes"]:
        if (x["from"], x["to"]) not in got_changes:
            problems.append(f"owner change {labels.get(x['from'])} -> {labels.get(x['to'])} missing")
    if len(g["out_owner_changes"]) != len(exp["owner_changes"]):
        problems.append(f"{len(g['out_owner_changes'])} owner changes, expected {len(exp['owner_changes'])}")
    return problems, dup_count


def summarize(diff):
    return {t: {"sql_rows": d["sql_rows"], "reference_rows": d["reference_rows"],
                "divergent_rows": len(d["only_sql"]) + len(d["only_reference"])} for t, d in diff.items()}


def verdict(ok, evidence):
    return {"verdict": "VERIFIED" if ok else "NOT VERIFIED", "evidence": evidence}


def main():
    cfg = json.loads((OUT / "config.json").read_text())
    exp = json.loads((OUT / "expected.json").read_text())
    logs = json.loads((OUT / "logs.json").read_text())
    nesp_abi = json.loads((ROOT / ".nesp" / "NESPCore.json").read_text())["abi"]
    rp_abi = json.loads((ROOT / "out" / "Ravenport.sol" / "Ravenport.json").read_text())["abi"]

    labels = cfg["labels"]

    sql = run_sql(cfg["chainId"], cfg["proxies"], nesp_abi)
    ref = reference.index(logs, cfg["chainId"], cfg["proxies"], rp_abi, nesp_abi)
    diff = compare(sql, ref)
    for name, data in (("sql", sql), ("reference", ref), ("diff", diff)):
        (OUT / f"{name}.json").write_text(json.dumps(data, indent=1, ensure_ascii=False))

    agree = all(d["sql_rows"] == d["reference_rows"] and not d["only_sql"] and not d["only_reference"]
                for d in diff.values())
    sql_problems, dup_sql = check_expected(sql, exp, labels)
    ref_problems, dup_ref = check_expected(ref, exp, labels)
    base_ok = agree and not sql_problems and not ref_problems

    sensitivity = {}
    for name, mutation in MUTATIONS.items():
        m = run_sql(cfg["chainId"], cfg["proxies"], nesp_abi, mutation)
        divergent = sum(len(d["only_sql"]) + len(d["only_reference"]) for d in compare(m, ref).values())
        problems, _ = check_expected(m, exp, labels)
        sensitivity[name] = {"caught": bool(divergent or problems), "divergent_rows": divergent,
                             "expected_check_failures": len(problems)}

    def caught(*names):
        return all(sensitivity[n]["caught"] for n in names)

    events_seen = {r["event"] for r in sql["out_lifecycle"]}
    missing = sorted(SPEC_LIFECYCLE_EVENTS - events_seen)
    edge_impls = dict(Counter(labels.get(r["implementation"], r["implementation"]) for r in sql["out_edges"]))
    placed_impls = dict(Counter(labels.get(r["implementation"], r["implementation"]) for r in sql["out_order_placed"]))

    def tags(key):
        return sorted(x["tag"] for x in exp[key])

    results = {
        "claim": "SPEC §7.5: a public mirror such as Dune can be built in pure SQL, with no external service.",
        "engine": f"DuckDB {duckdb.__version__}",
        "nesp_commit": (ROOT / ".nesp" / "commit").read_text().strip(),
        "independent_implementation": "reference.py (Python, eth_abi), written from SPEC §7, reading raw eth_getLogs",
        "input": {"logs": len(logs), "official_proxies": len(cfg["proxies"]), "expected_edges": tags("edges"),
                  "expected_non_edges": tags("non_edges"), "malformed_forgeries": tags("malformed"),
                  "duplicate_key_forgery": exp["duplicate_key"]["tag"]},
        "comparison": summarize(diff),
        "sql_equals_reference": agree,
        "expected_check_failures": {"sql": sql_problems, "reference": ref_problems},
        "sensitivity": sensitivity,
        "verdicts": {
            "fact_graph": verdict(
                base_ok and caught("empty_slot_by_agentId", "uint256_high_bits_dropped", "string_offset_assumed_canonical"),
                "Nodes, edges and per-order bindings match the reference row for row and match the market's intent, "
                "incl. agentId 0, agentId 2^255+7, two registries, an ERC-1271 owner, two orders in one transaction, "
                "and orderIds reused across two NESP deployments."),
            "lifecycle_facts": verdict(
                base_ok and not missing and caught("lifecycle_join_by_orderId_only"),
                f"All {len(SPEC_LIFECYCLE_EVENTS)} NESP events of SPEC §7.2 appear, joined on (emitting contract, "
                "orderId); direct NESP orders have no lifecycle rows." + (f" Missing: {missing}" if missing else "")),
            "edge_rule": verdict(
                base_ok and caught("edge_rule_without_creator_check", "edge_rule_without_same_tx",
                                   "edge_rule_without_emitter_check"),
                "Direct orders, a third party's createOrderFor, an unofficial proxy, and forgeries F1/F2/F4/F5 stay "
                "out; dropping any one condition of the rule lets a forgery in."),
            "owner_change_detection": verdict(
                base_ok and len(sql["out_owner_changes"]) == len(exp["owner_changes"]),
                "Both transfers of one agent between orders (EOA to EOA, EOA to an ERC-1271 wallet) are found from "
                "the OrderPlaced owner fields alone."),
            "implementation_tagging": verdict(
                base_ok and caught("implementation_tag_from_first_upgrade"),
                f"OrderPlaced by implementation {placed_impls}, edges {edge_impls}; the order after the downgrade back "
                "to V2 is tagged V2. Needs the proxy's logs from its deployment block on."),
            "strict_abi_decoding": verdict(
                base_ok and caught("lenient_abi_decoding"),
                "SQL can reject non-canonical encodings as eth_abi does. Lenient SQL diverges on "
                f"{sensitivity['lenient_abi_decoding']['divergent_rows']} rows: the four F7 forgeries become edges. "
                "SPEC does not say which is right."),
            "listing_check": {"verdict": "NOT VERIFIED", "evidence":
                "The check needs the document bytes whose keccak256 is listingHash (SPEC §7.3). Logs carry only "
                "listingUri and listingHash, so no query over chain tables can produce it. With archived bytes "
                "uploaded as a table it would be SQL on Dune (keccak, JSON functions); DuckDB has no keccak256 "
                "built in. Not implemented here."},
            "finality": {"verdict": "INCONCLUSIVE", "evidence":
                "A logs table has no notion of finality; a mirror inherits its platform's ingestion. A block cutoff "
                "is expressible as a parameter, but Dune documents no reorg or finality policy for raw tables, and "
                "a local anvil cannot test one."},
        },
        "findings": {
            "duplicate_edge_key": {"sql": dup_sql, "reference": dup_ref, "detail":
                "Forgery F6 emits two OrderPlaced for one new NESP order in one transaction. Both satisfy the §7.3 "
                "rule, so both implementations output two edges with the same (chainId, nesp, orderId), which §7.1 "
                "calls the edge's identity."},
        },
    }
    (HERE / "results.json").write_text(json.dumps(results, indent=1, ensure_ascii=False) + "\n")
    print(json.dumps({k: results[k] for k in ("comparison", "sql_equals_reference", "expected_check_failures",
                                              "sensitivity")}, indent=1))
    print({k: v["verdict"] for k, v in results["verdicts"].items()})


if __name__ == "__main__":
    main()
