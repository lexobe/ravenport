"""Compares the reference indexer and the SQL mirror and checks both against the market's ground truth.

    python indexer/market.py honest
    python indexer/market.py adversarial
    python indexer/run.py

For each dataset and each duplicate rule it writes both implementations' canonical tables to
out/<dataset>/{reference,sql}/<rule>/, compares the files byte for byte, checks them against
out/<dataset>/expected.json, runs mutations of the SQL that each break one rule, and writes results.json.
results.json holds counts and public fields only: no NESP lifecycle arguments.
"""

import json
import subprocess
import sys
from collections import Counter
from pathlib import Path

import duckdb

import mirror
import reference
import schema

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
OUT = HERE / "out"
DATASETS = ("honest", "adversarial")

TIMELOCK_JOIN = "JOIN cfg_proxy_timelocks pt ON pt.proxy = c.target AND pt.timelock = c.timelock"

# Each mutation breaks one rule in the SQL. A mutation the data does not expose would mean the comparison
# proves nothing about that rule.
MUTATIONS = {
    # SPEC §7.4 decoding.
    "lenient_abi_decoding": [
        ("decode.sql", "AS substr(w, 1, (256 - bits) // 4) = repeat('0', (256 - bits) // 4);", "AS true;"),
        ("decode.sql", "WHERE off >= 32 * head_words AND", "WHERE"),
        ("decode.sql", "AND substr(data, 3 + 2 * (off + 32 + len), 2 * pad) = repeat('0', 2 * pad)", ""),
    ],
    "string_offset_assumed_canonical": [("decode.sql", "u32(word(data, i)) AS off", "32 * head_words AS off")],
    "uint256_high_half_dropped": [("decode.sql", "WHEN substr(w, 1, 32) = repeat('0', 32) THEN", "WHEN true THEN")],
    "upgraded_topic_count_unchecked": [("mirror.sql", "topic1 IS NOT NULL AND topic2 IS NULL AND fits", "topic1 IS NOT NULL AND fits")],
    "agentbound_topic_count_unchecked": [("mirror.sql", "AND topic3 IS NOT NULL\n  AND has_words(data, 4)", "AND has_words(data, 4)")],
    "listing_kind_unchecked": [("mirror.sql", "  AND u256(word(data, 0)) IN ('0', '1')\n", "")],
    "role_unchecked": [("mirror.sql", "  AND u256(word(data, 1)) IN ('0', '1')\n", "")],
    "zero_identity_registry_kept": [("mirror.sql", "\n  AND addr(tword(topic2)) <> '0x' || repeat('0', 40);", ";")],
    # SPEC §7.3 edge rule.
    "edge_nesp_list_unchecked": [("mirror.sql", "EXISTS (SELECT 1 FROM cfg_proxy_nesps n WHERE n.proxy = r.proxy AND n.nesp = r.nesp) AS listed",
                                  "TRUE AS listed")],
    "edge_without_client_check": [("mirror.sql", "c.client = r.client AS same_client", "TRUE AS same_client")],
    "edge_without_emitter_check": [("mirror.sql", "JOIN created c ON c.emitter = r.nesp AND c.order_id", "JOIN created c ON c.order_id")],
    "edge_registration_before_order_created_kept": [
        ("mirror.sql", "before(c.block_number, c.log_index, r.block_number, r.log_index) AS earlier", "TRUE AS earlier")],
    "edge_registration_after_accepted_kept": [
        ("mirror.sql", "AND before(a.block_number, a.log_index, r.block_number, r.log_index)) AS accepted_before",
         "AND FALSE) AS accepted_before")],
    "duplicates_all_kept": [("mirror.sql", "qualifies AND survives(rn, n) AS is_edge", "qualifies AS is_edge"),
                            ("mirror.sql", "qualifies AND survives(rn, n) AS is_binding", "qualifies AS is_binding")],
    # SPEC §7.3 binding rule.
    "binding_after_accepted_kept": [("mirror.sql", "b.block_number, b.log_index))\n                THEN 'after_accepted' END",
                                     "b.block_number, b.log_index))\n                THEN NULL END")],
    "binding_before_registration_kept": [("mirror.sql", "THEN 'before_registration' END", "THEN NULL END")],
    "binding_role0_any_transaction": [("mirror.sql", "THEN 'not_in_registration_tx' END", "THEN NULL END")],
    "binding_other_proxy_kept": [("mirror.sql", "THEN 'other_proxy' END", "THEN NULL END")],
    "binding_wallet_unchecked": [("mirror.sql", "THEN 'wallet_mismatch' END", "THEN NULL END")],
    # SPEC §7.3 implementation tag.
    "tag_from_first_upgrade": [("mirror.sql", "last_value(implementation IGNORE NULLS)", "first_value(implementation IGNORE NULLS)")],
    "tag_from_any_upgraded": [("mirror.sql", "JOIN cfg_proxies p ON p.proxy = u.proxy AND p.deployment_tx = u.tx_hash",
                               "JOIN cfg_proxies p ON p.proxy = u.proxy")],
    "tag_without_timelock": [("mirror.sql", "    UNION ALL SELECT proxy, block_number, log_index, implementation, FALSE FROM timelock_upgrades\n", "")],
    "timelock_emitter_unchecked": [("mirror.sql", TIMELOCK_JOIN, "JOIN (SELECT DISTINCT proxy FROM cfg_proxy_timelocks) pt ON pt.proxy = c.target")],
    "timelock_not_scoped_to_proxy": [("mirror.sql", TIMELOCK_JOIN,
                                      "JOIN (SELECT DISTINCT timelock FROM cfg_proxy_timelocks) pt ON pt.timelock = c.timelock")],
    "timelock_selector_unchecked": [("mirror.sql", "WHERE substr(c.calldata, 1, 10) = '0x4f1ef286' AND", "WHERE")],
    "timelock_change_at_callexecuted": [
        ("mirror.sql", "SELECT c.proxy, u.block_number, u.log_index, c.implementation\n    FROM upgrade_calls c\n    JOIN upgrades u ON",
         "SELECT c.proxy, c.block_number, c.log_index, c.implementation\n    FROM upgrade_calls c\n    LEFT JOIN upgrades u ON")],
    "timelock_upgraded_any_implementation": [("mirror.sql", " AND u.implementation = c.implementation", "")],
    "timelock_upgraded_any_transaction": [("mirror.sql", " AND u.tx_hash = c.tx_hash", "")],
    "timelock_upgraded_after_callexecuted": [
        ("mirror.sql", "\n                   AND before(u.block_number, u.log_index, c.block_number, c.log_index)", "")],
    "timelock_upgraded_last_not_first": [("mirror.sql", "ORDER BY u.block_number, u.log_index) = 1",
                                          "ORDER BY u.block_number DESC, u.log_index DESC) = 1")],
    "timelock_window_ignores_previous_call": [
        ("mirror.sql", "\n                   AND (c.previous_log_index IS NULL OR u.log_index > c.previous_log_index)", "")],
    "upgraded_from_other_proxy_matched": [("mirror.sql", "JOIN upgrades u ON u.proxy = c.proxy AND ", "JOIN upgrades u ON ")],
    # SPEC §7.4 decoding of the logs an implementation change rests on.
    "callexecuted_topic_count_unchecked": [("mirror.sql", "topic2 IS NOT NULL AND topic3 IS NULL", "topic2 IS NOT NULL")],
    "callexecuted_target_word_unchecked": [("mirror.sql", "has_words(data, 3) AND fits(word(data, 0), 160)", "has_words(data, 3)")],
    "calldata_short_zero_padded": [("mirror.sql", "dyn_hex(data, 2, 3) AS calldata",
                                    "rpad(dyn_hex(data, 2, 3), greatest(74, length(dyn_hex(data, 2, 3)))::INTEGER, '0') AS calldata")],
    "calldata_first_word_unchecked": [("mirror.sql", "\n  AND fits(substr(c.calldata, 11, 64), 160)", "")],
    # SPEC §7.2 and §7.3 outputs.
    "lifecycle_joined_on_orderId_only": [("mirror.sql", "e.nesp = l.emitter AND e.order_id", "e.order_id")],
    "listing_owner_roles_swapped": [("mirror.sql", "(e.listing_kind = '0' AND b.role = '1') OR (e.listing_kind = '1' AND b.role = '0')",
                                     "(e.listing_kind = '0' AND b.role = '0') OR (e.listing_kind = '1' AND b.role = '1')")],
}


def diff(a, b):
    out = {}
    for table in schema.TABLES:
        la, lb = Counter(schema.canonical_lines(table, a[table])), Counter(schema.canonical_lines(table, b[table]))
        out[table] = {"only_first": sorted((la - lb).elements()), "only_second": sorted((lb - la).elements())}
    return out


def divergent(d):
    return sum(len(x["only_first"]) + len(x["only_second"]) for x in d.values())


def status(tag):
    return tag["status"] + (":" + tag["reasons"] if tag["reasons"] else "")


def check_truth(tables, exp, rule):
    """Problems with one implementation's tables against what the market recorded."""
    problems = []
    tags = {(t["tx_hash"], t["log_index"]): t for t in tables["tags"]}
    for x in exp["residuals"]:  # disclosed residuals are reported apart, never as a pass
        tags.pop((x["tx_hash"], x["log_index"]), None)
    for want in exp["tags"]:
        got = tags.pop((want["tx_hash"], want["log_index"]), None)
        if got is None:
            problems.append(f"{want['case']}: {want['event']} missing from tags")
        elif (status(got), got["implementation"], got["event"]) != (want["expect"][rule], want["implementation"], want["event"]):
            problems.append(f"{want['case']}: {want['event']} is {status(got)} tagged {got['implementation']}, "
                            f"expected {want['expect'][rule]} tagged {want['implementation']}")
    problems += [f"unexpected tag {t['event']} {t['tx_hash']}/{t['log_index']}" for t in tags.values()]
    got_m = {(m["tx_hash"], m["log_index"], m["event"]) for m in tables["malformed"]}
    want_m = {(m["tx_hash"], m["log_index"], m["event"]) for m in exp["malformed"]}
    problems += [f"malformed mismatch {x}" for x in sorted(got_m ^ want_m)]
    for case in exp["listing_cases"]:
        got = sorted([x["agent_registry"], x["agent_id"], x["listing_uri_hex"], x["listing_hash"]]
                     for x in tables["listings"]
                     if any(e["nesp"] == case["nesp"] and e["order_id"] == case["order_id"]
                            and e["listing_uri_hex"] == x["listing_uri_hex"] for e in tables["edges"]))
        if got != sorted(case["expect"][rule]):
            problems.append(f"{case['case']}: listing nodes {got}, expected {case['expect'][rule]}")
    for case in exp["lifecycle_cases"]:
        got = [r["event"] for r in sorted(tables["lifecycle"], key=lambda r: (int(r["block_number"]), int(r["log_index"])))
               if (r["nesp"], r["order_id"]) == (case["nesp"], case["order_id"])]
        if got != case["events"]:
            problems.append(f"{case['case']}: lifecycle {got}, expected {case['events']}")
    if "tables" in exp:
        for table, rows in exp["tables"].items():
            if table == "lifecycle":
                keys = ("nesp", "order_id", "block_number", "log_index", "tx_hash", "event")
                a = Counter(tuple(r[k] for k in keys) for r in tables[table])
                b = Counter(tuple(r[k] for k in keys) for r in rows)
            else:
                a, b = Counter(schema.canonical_lines(table, tables[table])), Counter(schema.canonical_lines(table, rows))
            if a != b:
                problems.append(f"{table}: {sum((a - b).values())} unexpected rows, {sum((b - a).values())} missing rows")
    return problems


def classification(exp, ref, sql):
    """Per case: what the market expected and what each implementation output, under each rule."""
    rows = {}
    for kind, items in (("tags", exp["tags"]), ("malformed", exp["malformed"])):
        for x in items:
            key = (x["tx_hash"], x["log_index"])
            entry = rows.setdefault(x["case"], {"case": x["case"], "logs": []})
            log = {"event": x["event"]}
            for rule in schema.DUPLICATE_RULES:
                if kind == "tags":
                    log[f"expected_{rule}"] = x["expect"][rule]
                    for impl, tables in (("reference", ref[rule]), ("sql", sql[rule])):
                        got = next((t for t in tables["tags"] if (t["tx_hash"], t["log_index"]) == key), None)
                        log[f"{impl}_{rule}"] = status(got) if got else "absent"
                else:
                    log[f"expected_{rule}"] = "malformed"
                    for impl, tables in (("reference", ref[rule]), ("sql", sql[rule])):
                        hit = any((m["tx_hash"], m["log_index"]) == key for m in tables["malformed"])
                        log[f"{impl}_{rule}"] = "malformed" if hit else "decoded"
            entry["logs"].append(log)
    return list(rows.values())


def disclosed_residuals(exp, ref, sql):
    """SPEC §7.4's disclosed residual: what log readers tag against the implementation in the proxy's slot."""
    labels = exp["labels"]
    out = []
    for x in exp["residuals"]:
        row = {"case": x["case"], "event": x["event"], "verdict": "disclosed residual",
               "tag_spec_requires": labels.get(x["spec_implementation"], x["spec_implementation"]),
               "implementation_in_slot": labels.get(x["slot_implementation"], x["slot_implementation"])}
        for rule in schema.DUPLICATE_RULES:
            for impl, tables in (("reference", ref[rule]), ("sql", sql[rule])):
                got = next(t for t in tables["tags"] if (t["tx_hash"], t["log_index"]) == (x["tx_hash"], x["log_index"]))
                row[f"{impl}_{rule}"] = f"{status(got)} tagged {labels.get(got['implementation'], got['implementation'])}"
        out.append(row)
    return out


def rule_difference(first, second, labels):
    """Edges, bindings and listing nodes that differ between keep_first and reject_all."""
    out = {}
    for table, cols in (("edges", ("nesp", "order_id", "listing_uri_hex", "implementation")),
                        ("bindings", ("nesp", "order_id", "role", "agent_registry", "agent_id", "wallet")),
                        ("listings", ("agent_registry", "agent_id", "listing_uri_hex"))):
        def key(r):
            return tuple(labels.get(r[c], bytes.fromhex(r[c][2:]).decode(errors="replace") if c == "listing_uri_hex" else r[c])
                         for c in cols)
        a, b = {key(r) for r in first[table]}, {key(r) for r in second[table]}
        out[table] = {"columns": cols, "keep_first_only": sorted(map(list, a - b)), "reject_all_only": sorted(map(list, b - a))}
    return out


def main():
    nesp_abi = json.loads((ROOT / ".nesp" / "NESPCore.json").read_text())["abi"]
    results = {"engine": f"DuckDB {duckdb.__version__}", "nesp_commit": (ROOT / ".nesp" / "commit").read_text().strip(),
               "finality": "local anvil with automine; every exported block is final; cutoff is the last block at export",
               "datasets": {}}
    outputs = {}
    for ds in DATASETS:
        data = OUT / ds
        cfg = json.loads((data / "config.json").read_text())
        exp = json.loads((data / "expected.json").read_text())
        logs = json.loads((data / "logs.json").read_text())
        entry = results["datasets"][ds] = {"logs": len(logs), "official_proxies": len(cfg["proxies"]), "rules": {}}
        ref, sql = {}, {}
        for rule in schema.DUPLICATE_RULES:
            ref[rule] = reference.index(logs, cfg, nesp_abi, rule)
            sql[rule] = mirror.run(data, rule)
            digests = {impl: schema.write_canonical(t, data / impl / rule) for impl, t in (("reference", ref[rule]), ("sql", sql[rule]))}
            d = diff(ref[rule], sql[rule])
            entry["rules"][rule] = {
                "rows": {t: len(ref[rule][t]) for t in schema.TABLES},
                "byte_identical": {t: digests["reference"][t] == digests["sql"][t] for t in schema.TABLES},
                "divergent_rows": divergent(d),
                "truth_problems": {"reference": check_truth(ref[rule], exp, rule), "sql": check_truth(sql[rule], exp, rule)},
            }
            if ds == "adversarial":
                entry["rules"][rule]["tag_status"] = dict(sorted(Counter(status(t) for t in ref[rule]["tags"]).items()))
        if ds == "adversarial":
            entry["cases"] = classification(exp, ref, sql)
            entry["disclosed_residuals"] = disclosed_residuals(exp, ref, sql)
            entry["duplicate_rule_difference"] = rule_difference(ref["keep_first"], ref["reject_all"], exp.get("labels", {}))
        outputs[ds] = ref

    sensitivity = {}
    for name, mutation in MUTATIONS.items():
        rows = {}
        for rule in schema.DUPLICATE_RULES:
            mutated = mirror.run(OUT / "adversarial", rule, mutation)
            rows[rule] = divergent(diff(outputs["adversarial"][rule], mutated))
        sensitivity[name] = {"caught": any(rows.values()), "divergent_rows": rows}
    results["mutations"] = sensitivity

    leak = subprocess.run([sys.executable, str(HERE / "leakcheck.py")], capture_output=True, text=True)
    results["leakcheck"] = {"exit_code": leak.returncode, "output": leak.stdout.strip()}

    ok = (all(all(r["byte_identical"].values()) and not r["truth_problems"]["reference"] and not r["truth_problems"]["sql"]
              for e in results["datasets"].values() for r in e["rules"].values())
          and all(m["caught"] for m in sensitivity.values()) and leak.returncode == 0)
    results["all_checks_pass"] = ok
    (HERE / "results.json").write_text(json.dumps(results, indent=1, ensure_ascii=False) + "\n")

    for ds, e in results["datasets"].items():
        for rule, r in e["rules"].items():
            print(f"{ds:11} {rule:10} identical={all(r['byte_identical'].values())} divergent={r['divergent_rows']} "
                  f"truth_problems={len(r['truth_problems']['reference'])}/{len(r['truth_problems']['sql'])} rows={r['rows']}")
            for impl, ps in r["truth_problems"].items():
                for p in ps:
                    print(f"    {impl}: {p}")
    print("mutations caught:", sum(m["caught"] for m in sensitivity.values()), "/", len(sensitivity),
          [n for n, m in sensitivity.items() if not m["caught"]])
    print(results["leakcheck"]["output"])
    print("all checks pass:", ok)
    sys.exit(0 if ok else 1)


if __name__ == "__main__":
    main()
