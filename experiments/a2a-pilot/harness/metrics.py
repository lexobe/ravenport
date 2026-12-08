"""Message sizes and round trips per scenario, from the wire log the pilot wrote.

The pilot calls `summarize` before it stops anvil, so chain transactions and gas per scenario come
from the block range between markers. Rerun without a chain: .venv/bin/python harness/metrics.py results
Writes RESULTS/metrics.json and prints a table. Only party-to-party traffic counts; the runner's
control calls and its injected messages are left out.
"""

import json
import pathlib
import statistics
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
from chain import Chain  # noqa: E402

PARTIES = {"seller", "bidder", "buyer"}


def find_ravenport(obj) -> list[dict]:
    """Every Ravenport message object inside an A2A envelope, whatever Part shape carries it."""
    if isinstance(obj, dict):
        if isinstance(obj.get("type"), str) and obj["type"].startswith("ravenport."):
            return [obj]
        return [m for v in obj.values() for m in find_ravenport(v)]
    if isinstance(obj, list):
        return [m for v in obj for m in find_ravenport(v)]
    return []


def compact(obj) -> int:
    return len(json.dumps(obj, separators=(",", ":"), ensure_ascii=False).encode())


def segments(lines: list[dict]):
    name, block, rows = None, None, []
    for ln in lines:
        if "marker" in ln:
            if name:
                yield name, block, ln["block"], rows
            name, block, rows = ln["marker"], ln["block"], []
        elif name:
            rows.append(ln)


def summarize(results: pathlib.Path, chain: Chain | None) -> None:
    env = json.loads((results / "run/env.json").read_text())
    roles = {p["baseUrl"]: role for role, p in env["parties"].items()}
    lines = [json.loads(x) for x in (results / "wire.jsonl").read_text().splitlines() if x.strip()]
    out, sizes = [], {}
    for name, b0, b1, rows in segments(lines):
        a2a = docs = 0
        msgs = []
        for row in rows:
            if row["sender"] not in PARTIES:
                continue
            target = next((r for base, r in roles.items() if row["url"].startswith(base)), "?")
            if row["method"] == "GET":
                docs += 1
                continue
            a2a += 1
            for raw, frm, envelope in ((row["req"], row["sender"], row["reqBytes"]), (row["resp"], target, row["respBytes"])):
                try:
                    found = find_ravenport(json.loads(raw)) if raw else []
                except ValueError:
                    found = []
                for m in found:
                    msgs.append({"type": m["type"], "from": frm, "bytes": compact(m), "envelopeBytes": envelope})
                    sizes.setdefault(m["type"], []).append(compact(m))
        txs = gas = None
        if chain:
            txs = gas = 0
            for n in range(b0 + 1, b1 + 1):
                blk = chain.rpc("eth_getBlockByNumber", hex(n), False)
                txs += len(blk["transactions"])
                gas += int(blk["gasUsed"], 16)
        out.append({"scenario": name, "a2aRoundTrips": a2a, "documentFetches": docs, "messages": msgs,
                    "chainTxs": txs, "gasUsed": gas})
    summary = {t: {"n": len(v), "min": min(v), "median": statistics.median(v), "max": max(v)} for t, v in sizes.items()}
    (results / "metrics.json").write_text(json.dumps({"perScenario": out, "messageBytes": summary}, indent=1) + "\n")
    print(f"{'scenario':48} {'a2a':>4} {'docs':>4} {'msgs':>4} {'txs':>4} {'gas':>9}")
    for s in out:
        print(f"{s['scenario'][:48]:48} {s['a2aRoundTrips']:>4} {s['documentFetches']:>4} {len(s['messages']):>4} "
              f"{str(s['chainTxs']):>4} {str(s['gasUsed']):>9}")
    for t, s in summary.items():
        print(f"{t:20} n={s['n']:<3} bytes min={s['min']} median={s['median']} max={s['max']}")


if __name__ == "__main__":
    summarize(pathlib.Path(sys.argv[1]), None)
