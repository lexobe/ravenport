"""Messages, sizes, round trips, CLI runs and chain cost per scenario, from the logs the pilot wrote.

The pilot calls `summarize` before it stops anvil, so chain transactions and gas per scenario come from
the block range between markers. Rerun without a chain: PY harness/metrics.py results
Writes RESULTS/metrics.json and prints a table. Party-to-party traffic counts as A2A; the runner's control
calls are left out, and its injected messages (sender runner-mitm) are counted apart.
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


def segments(path: pathlib.Path) -> dict[str, tuple[int | None, list[dict]]]:
    out, name = {}, None
    for line in path.read_text().splitlines():
        if not line.strip():
            continue
        row = json.loads(line)
        if "marker" in row:
            name = row["marker"]
            out[name] = (row["block"], [])
        elif name:
            out[name][1].append(row)
    return out


def _messages(raw: str | None) -> list[dict]:
    try:
        return find_ravenport(json.loads(raw)) if raw else []
    except ValueError:
        return []


def summarize(results: pathlib.Path, chain: Chain | None) -> dict:
    env = json.loads((results / "run/env.json").read_text())
    roles = {p["baseUrl"]: role for role, p in env["parties"].items()}
    wire, clis = segments(results / "wire.jsonl"), segments(results / "cli.jsonl")
    names = list(wire)
    out, sizes = [], {}
    for i, name in enumerate(names):
        if name == "end":
            continue
        block, rows = wire[name]
        a2a = docs = injected = 0
        msgs = []
        for row in rows:
            target = next((r for base, r in roles.items() if row["url"].startswith(base)), "?")
            if row["sender"] == "runner-mitm":
                injected += 1
                continue
            if row["sender"] not in PARTIES or "/control/" in row["url"]:
                continue
            if row["method"] == "GET":
                docs += 1
                continue
            a2a += 1
            for raw, frm, to, envelope in ((row["req"], row["sender"], target, row["reqBytes"]),
                                           (row["resp"], target, row["sender"], row["respBytes"])):
                for m in _messages(raw):
                    msgs.append({"type": m["type"], "from": frm, "to": to, "bytes": compact(m), "envelopeBytes": envelope})
                    sizes.setdefault(m["type"], []).append(compact(m))
        cli_rows = clis.get(name, (None, []))[1]
        cli = [{"by": c["sender"], "cmd": " ".join(a for a in c["argv"][3:5] if not a.startswith("--")),
                "fault": c.get("fault"), "exit": c["code"]} for c in cli_rows]
        txs = gas = price = None
        if chain:
            end = wire[names[i + 1]][0] if i + 1 < len(names) else int(chain.rpc("eth_blockNumber"), 16)
            txs = gas = price = 0
            for n in range(block + 1, end + 1):
                blk = chain.rpc("eth_getBlockByNumber", hex(n), True)
                txs += len(blk["transactions"])
                gas += int(blk["gasUsed"], 16)
                for tx in blk["transactions"]:
                    receipt = chain.rpc("eth_getTransactionReceipt", tx["hash"])
                    price = max(price, int(receipt["effectiveGasPrice"], 16))
        out.append({"scenario": name, "a2aRoundTrips": a2a, "documentFetches": docs, "injectedByRunner": injected,
                    "messages": msgs, "cliRuns": cli, "chainTxs": txs, "gasUsed": gas, "maxGasPriceWei": price})
    summary = {t: {"n": len(v), "min": min(v), "median": statistics.median(v), "max": max(v)} for t, v in sizes.items()}
    exits: dict[str, int] = {}
    for s in out:
        for c in s["cliRuns"]:
            key = f"{c['cmd']} -> {c['exit']}"
            exits[key] = exits.get(key, 0) + 1
    result = {"perScenario": out, "messageBytes": summary, "cliExitCodes": dict(sorted(exits.items()))}
    (results / "metrics.json").write_text(json.dumps(result, indent=1) + "\n")
    print(f"{'scenario':44} {'a2a':>4} {'docs':>4} {'msgs':>4} {'cli':>4} {'txs':>4} {'gas':>9} {'max gwei':>9}")
    for s in out:
        gwei = "-" if s["maxGasPriceWei"] is None else f"{s['maxGasPriceWei'] / 1e9:.3f}"
        print(f"{s['scenario'][:44]:44} {s['a2aRoundTrips']:>4} {s['documentFetches']:>4} {len(s['messages']):>4} "
              f"{len(s['cliRuns']):>4} {str(s['chainTxs']):>4} {str(s['gasUsed']):>9} {gwei:>9}")
    for t, s in summary.items():
        print(f"{t:22} n={s['n']:<3} bytes min={s['min']} median={s['median']} max={s['max']}")
    return result


if __name__ == "__main__":
    summarize(pathlib.Path(sys.argv[1]), None)
