"""Runs the pure-SQL mirror of the SPEC §7 fact graph in DuckDB.

    python indexer/mirror.py <dataset-dir> <reject_all|keep_first> <outdir>

The rules are in sql/. SPEC §7.2's lifecycle events other than SPEC §9's public ones have no layout in this
repository: their decoding SQL is generated here from .nesp/NESPCore.json at run time and written to
<dataset-dir>/generated/nesp_lifecycle.sql, which git ignores.
"""

import json
import sys
from pathlib import Path

import duckdb
from eth_utils import keccak

import schema

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent


def lifecycle_sql(nesp_abi):
    """One SELECT per SPEC §7.2 event: strict decoding and its arguments as canonical JSON (keys sorted)."""
    events = {e["name"]: e for e in nesp_abi if e["type"] == "event"}
    parts = []
    for name in schema.LIFECYCLE_EVENTS:
        inputs = events[name]["inputs"]
        topic0 = "0x" + keccak(text=f"{name}({','.join(i['type'] for i in inputs)})").hex()
        exprs, checks, t, d = {}, [], 0, 0
        for i in inputs:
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
                if int(typ[4:] or 256) < 256:
                    checks.append(f"fits({w}, {typ[4:]})")
            elif typ == "bytes32":
                exprs[i["name"]] = f"'0x' || {w}"
            else:
                raise ValueError(f"{name}: no strict decoding for {typ}")
        assert any(i["name"] == "orderId" and i["indexed"] for i in inputs), name
        count = [f"topic{t} IS NOT NULL"] + ([f"topic{t + 1} IS NULL"] if t < 3 else [])
        args = " || ',' || ".join(f"'\"{k}\":\"' || {exprs[k]} || '\"'" for k in sorted(exprs) if k != "orderId")
        parts.append(
            f"SELECT contract_address AS emitter, {exprs['orderId']} AS order_id, tx_hash, block_number, "
            f"\"index\" AS log_index, block_time, '{name}' AS event, '{{' || {args or repr('')} || '}}' AS args\n"
            f"FROM logs WHERE topic0 = '{topic0}' AND has_words(data, {d}) AND " + " AND ".join(count + checks))
    return "CREATE OR REPLACE VIEW nesp_lifecycle AS\n" + "\nUNION ALL\n".join(parts) + ";\n"


def run(dataset, rule, mutation=()):
    """The mirror's tables for one dataset; `mutation` edits the SQL text first (see run.py)."""
    dataset = Path(dataset)
    cfg = json.loads((dataset / "config.json").read_text())
    src = {f: (HERE / "sql" / f).read_text() for f in ("load.sql", "decode.sql", "mirror.sql")}
    for f, old, new in mutation:
        assert src[f].count(old) == 1, (f, old)
        src[f] = src[f].replace(old, new)
    generated = dataset / "generated" / "nesp_lifecycle.sql"
    generated.parent.mkdir(exist_ok=True)
    generated.write_text(lifecycle_sql(json.loads((ROOT / ".nesp" / "NESPCore.json").read_text())["abi"]))

    db = duckdb.connect()
    db.execute(src["load.sql"].replace("$LOGS_JSON", str(dataset / "logs.json")))
    db.execute("CREATE TABLE params AS SELECT ?::BIGINT AS chain_id, ?::VARCHAR AS duplicate_rule", [cfg["chainId"], rule])
    db.execute("CREATE TABLE cfg_proxies (proxy VARCHAR, deployment_tx VARCHAR)")
    db.execute("CREATE TABLE cfg_proxy_nesps (proxy VARCHAR, nesp VARCHAR)")
    db.execute("CREATE TABLE cfg_proxy_timelocks (proxy VARCHAR, timelock VARCHAR)")
    for proxy, listed in cfg["proxies"].items():
        db.execute("INSERT INTO cfg_proxies VALUES (?, ?)", [proxy.lower(), listed["deployment_tx"].lower()])
        db.executemany("INSERT INTO cfg_proxy_nesps VALUES (?, ?)", [[proxy.lower(), n.lower()] for n in listed["nesps"]])
        db.executemany("INSERT INTO cfg_proxy_timelocks VALUES (?, ?)",
                       [[proxy.lower(), t.lower()] for t in listed["timelocks"]])
    db.execute(src["decode.sql"])
    db.execute(generated.read_text())
    db.execute(src["mirror.sql"])
    tables = {}
    for table, cols in schema.TABLES.items():
        rows = db.execute(f"SELECT {', '.join(cols)} FROM out_{table}").fetchall()
        tables[table] = [dict(zip(cols, (None if v is None else str(v) for v in r))) for r in rows]
    return tables


def main():
    dataset, rule, outdir = sys.argv[1], sys.argv[2], sys.argv[3]
    assert rule in schema.DUPLICATE_RULES
    tables = run(dataset, rule)
    for table, digest in schema.write_canonical(tables, outdir).items():
        print(f"{table:15} {len(tables[table]):5} {digest[:16]}")


if __name__ == "__main__":
    main()
