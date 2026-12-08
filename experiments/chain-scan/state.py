"""Read owner, agentURI and agentWallet of every agent in the Identity Registry at PIN_BLOCK.

The registry assigns agentId = _lastId++ starting at 0, so ids 0.._lastId-1 are every agent ever
minted. One Multicall3.aggregate3 eth_call per batch, allowFailure=true (a burned id reverts ownerOf).
Output: cache/state/<first_id>.jsonl.gz, one JSON row [agentId, owner|null, uri|null, wallet|null].
Idempotent: existing batch files are skipped.
Usage: python3 state.py [batch] [workers] [limit]
"""

import concurrent.futures as cf
import gzip
import json
import os
import sys

from rpc import CACHE, IDENTITY_REGISTRY, PIN_BLOCK, RpcError, call

MULTICALL3 = "0xca11bde05977b3631167028862be2a173976ca11"
LAST_ID_SLOT = "0xa040f782729de4970518741823ec1276cbcd41a0c7493f62d173341566a04e00"
SEL = {"aggregate3": "82ad56cb", "ownerOf": "6352211e", "tokenURI": "c87b56dd", "getAgentWallet": "00339509"}
OUT = os.path.join(CACHE, "state")


def word(n):
    return f"{n:064x}"


def encode_aggregate3(calls):
    target = IDENTITY_REGISTRY[2:].rjust(64, "0")
    head, body = [], []
    offset = 32 * len(calls)
    for sel, arg in calls:
        data = sel + word(arg)
        tup = target + word(1) + word(0x60) + word(len(data) // 2) + data.ljust(128, "0")
        head.append(word(offset))
        body.append(tup)
        offset += len(tup) // 2
    return "0x" + SEL["aggregate3"] + word(0x20) + word(len(calls)) + "".join(head) + "".join(body)


def decode_aggregate3(hexdata):
    b = bytes.fromhex(hexdata[2:])
    u = lambda o: int.from_bytes(b[o : o + 32], "big")
    base = u(0)
    n = u(base)
    out = []
    for i in range(n):
        el = base + 32 + u(base + 32 + 32 * i)
        ok = u(el) == 1
        d = el + u(el + 32)
        out.append((ok, b[d + 32 : d + 32 + u(d)]))
    return out


def as_address(ret):
    return "0x" + ret[12:32].hex() if len(ret) >= 32 else None


def as_string(ret):
    if len(ret) < 64:
        return None
    off = int.from_bytes(ret[0:32], "big")
    n = int.from_bytes(ret[off : off + 32], "big")
    return ret[off + 32 : off + 32 + n].decode("utf-8", errors="replace")


def read_batch(ids):
    calls = [(SEL[f], i) for i in ids for f in ("ownerOf", "tokenURI", "getAgentWallet")]
    try:
        res = call("eth_call", [{"to": MULTICALL3, "data": encode_aggregate3(calls)}, hex(PIN_BLOCK)])
    except RpcError:
        if len(ids) == 1:
            raise
        h = len(ids) // 2
        return read_batch(ids[:h]) + read_batch(ids[h:])
    dec = decode_aggregate3(res)
    rows = []
    for k, i in enumerate(ids):
        (o_ok, o), (u_ok, uri), (w_ok, w) = dec[3 * k : 3 * k + 3]
        rows.append([i, as_address(o) if o_ok else None, as_string(uri) if u_ok else None, as_address(w) if w_ok else None])
    return rows


def batch_file(first, ids):
    path = os.path.join(OUT, f"{first:09d}.jsonl.gz")
    if os.path.exists(path):
        return 0
    rows = read_batch(ids)
    tmp = path + ".tmp"
    with gzip.open(tmp, "wt") as f:
        for r in rows:
            f.write(json.dumps(r) + "\n")
    os.replace(tmp, path)
    return len(rows)


def last_id():
    return int(call("eth_getStorageAt", [IDENTITY_REGISTRY, LAST_ID_SLOT, hex(PIN_BLOCK)]), 16)


def main():
    batch = int(sys.argv[1]) if len(sys.argv) > 1 else 200
    workers = int(sys.argv[2]) if len(sys.argv) > 2 else 2
    n = last_id()
    if len(sys.argv) > 3:
        n = min(n, int(sys.argv[3]))
    os.makedirs(OUT, exist_ok=True)
    with open(os.path.join(CACHE, "state.meta.json"), "w") as f:
        json.dump({"pin_block": PIN_BLOCK, "last_id": n, "batch": batch}, f)
    starts = range(0, n, batch)
    done = 0
    with cf.ThreadPoolExecutor(workers) as ex:
        for i, k in enumerate(ex.map(lambda s: batch_file(s, list(range(s, min(s + batch, n)))), starts)):
            done += k
            if i % 200 == 0:
                print(f"{i}/{len(starts)} batches, {done} new rows", flush=True)
    print(f"done: {n} agents")


if __name__ == "__main__":
    main()
