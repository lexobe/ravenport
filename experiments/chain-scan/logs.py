"""Cached, chunked eth_getLogs.

`logs(address, lo, hi, topics)` returns every log as [block, logIndex, txHash, topics, data].
Each chunk is cached under cache/logs/<key>/<lo>-<hi>.jsonl.gz (written via rename, so an
existing file is complete); reruns read the cache. A range the RPC refuses is split in half.
"""

import concurrent.futures as cf
import gzip
import hashlib
import json
import os

from rpc import CACHE, LOGS_RPC, RpcError, call


def fetch(address, lo, hi, topics=None):
    q = {"address": address, "fromBlock": hex(lo), "toBlock": hex(hi)}
    if topics:
        q["topics"] = topics
    try:
        return call("eth_getLogs", [q], url=LOGS_RPC)
    except RpcError as e:
        msg = str(e.error.get("message", "")).lower()
        if hi > lo and any(s in msg for s in ("range", "too many", "exceed", "limit", "size", "response")):
            mid = (lo + hi) // 2
            return fetch(address, lo, mid, topics) + fetch(address, mid + 1, hi, topics)
        raise


def _chunk(address, topics, lo, hi, out_dir):
    path = os.path.join(out_dir, f"{lo:09d}-{hi:09d}.jsonl.gz")
    if not os.path.exists(path):
        rows = [[int(l["blockNumber"], 16), int(l["logIndex"], 16), l["transactionHash"], l["topics"], l["data"]] for l in fetch(address, lo, hi, topics)]
        tmp = path + ".tmp"
        with gzip.open(tmp, "wt") as f:
            for r in rows:
                f.write(json.dumps(r) + "\n")
        os.replace(tmp, path)
        return rows
    with gzip.open(path, "rt") as f:
        return [json.loads(line) for line in f]


def logs(address, lo, hi, topics=None, step=10_000, workers=3):
    key = hashlib.sha256(json.dumps([address.lower(), topics]).encode()).hexdigest()[:16]
    out_dir = os.path.join(CACHE, "logs", key)
    os.makedirs(out_dir, exist_ok=True)
    ranges = [(b, min(b + step - 1, hi)) for b in range(lo, hi + 1, step)]
    with cf.ThreadPoolExecutor(workers) as ex:
        parts = list(ex.map(lambda r: _chunk(address, topics, r[0], r[1], out_dir), ranges))
    return [r for p in parts for r in p]


def topic_addr(t):
    return "0x" + t[-40:]


__all__ = ["logs", "topic_addr", "RpcError"]
