"""Agent payment flows on Base over a bounded window ending at PIN_BLOCK, with wash heuristics.

Sources (addresses confirmed in primary sources, see sources.json):
  eip3009   USDC AuthorizationUsed + the Transfer right after it in the same tx. This is the x402
            `exact` default path, but any EIP-3009 user emits the same logs: a superset of x402.
  x402_p2p  x402ExactPermit2Proxy / x402UptoPermit2Proxy Settled(): token Transfer before it in the tx.
  x402_batch x402BatchSettlement Claimed(channelId, ...): payer/receiver from ChannelCreated.
  acp_*     Virtuals ACP contracts: log counts; for the newest, PaymentReleased joined to JobCreated over
            the whole lookback, since ACP has too few jobs for the window.
Writes results/payments.json (aggregates only).
Usage: python3 payments.py [window_hours] [lookback_blocks]
The window is converted to blocks from the measured block time just before PIN_BLOCK. lookback_blocks
bounds the scans that need older history (ChannelCreated, ACP activity) to what the logs RPC serves.
"""

import collections
import gzip
import json
import os
import statistics
import sys

from logs import logs, topic_addr
from rpc import CACHE, PIN_BLOCK, RESULTS, call

USDC = "0x833589fcd6edb6e08f4c7c32d4f71b54bda02913"
P2P = {"exact": "0x402085c248eea27d92e8b30b2c58ed07f9e20001", "upto": "0x4020a4f3b7b90cca423b9fabcc0ce57c6c240002"}
BATCH = "0x4020074e9df2ce1dee5a9c1b5c3f541d02a10003"
ACP = {
    "acp_node_v1_cfg": "0x6a1fe26d54ab0d3e1e3168f2e0c0cda5cc0a0a4a",
    "acp_node_v2_cfg": "0xa6c9ba866992cfd7fd6460ba912bfa405ada9df0",
    "acp_node_v2_sdk": "0x238e541bfefd82238730d00a2208e5497f1832e0",
}
T = {
    "Transfer": "0xddf252ad1be2c89b69c2b068fc378daa952ba7f163c4a11628f55a4df523b3ef",
    "AuthorizationUsed": "0x98de503528ee59b575ef0c0a2576a82497bfc029a5685b209e9ec333479b10a5",
    "P2PSettled": "0x97088ec3",
    "P2PSettledWithPermit": "0xde5b89d1",
    "Claimed": "0x36bd546b",
    "ChannelCreated": "0x69d8248d",
    "JobCreated": "0xb0f0239b",
    "JobFunded": "0xe3fbcc1e",
    "PaymentReleased": "0x21d71db5",
}
MICRO = 10_000  # 0.01 USDC in 6-decimal units
REPEAT = 10


def word(data, i):
    return int(data[2 + 64 * i : 2 + 64 * (i + 1)], 16)


def transfers_from(addrs, lo, hi, position):
    """USDC Transfer logs whose from (position 1) or to (position 2) is in addrs."""
    out = []
    addrs = sorted(addrs)
    for k in range(0, len(addrs), 100):
        topics = [T["Transfer"], None, None]
        topics[position] = ["0x" + a[2:].rjust(64, "0") for a in addrs[k : k + 100]]
        out += logs(USDC, lo, hi, topics)
    return out


def eip3009(lo, hi):
    au = logs(USDC, lo, hi, [T["AuthorizationUsed"]])
    payers = {topic_addr(l[3][1]) for l in au}
    tr = {(l[2], l[1]): l for l in transfers_from(payers, lo, hi, 1)}
    out, unmatched = [], 0
    for b, li, tx, topics, _ in au:
        t = tr.get((tx, li + 1))
        if t is None or topic_addr(t[3][1]) != topic_addr(topics[1]):
            unmatched += 1
            continue
        out.append({"tx": tx, "block": b, "payer": topic_addr(t[3][1]), "payee": topic_addr(t[3][2]), "amount": int(t[4], 16), "token": USDC})
    return out, {"authorization_used": len(au), "unmatched": unmatched}


def receipt(tx):
    path = os.path.join(CACHE, "receipts", tx + ".json.gz")
    if os.path.exists(path):
        with gzip.open(path, "rt") as f:
            return json.load(f)
    r = call("eth_getTransactionReceipt", [tx])
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with gzip.open(path + ".tmp", "wt") as f:
        json.dump(r, f)
    os.replace(path + ".tmp", path)
    return r


def x402_p2p(lo, hi):
    out, meta = [], {}
    for name, addr in P2P.items():
        settled = [l for l in logs(addr, lo, hi) if l[3][0][:10] in (T["P2PSettled"], T["P2PSettledWithPermit"])]
        meta[name] = len(settled)
        for b, li, tx, _, _ in settled:
            prior = [l for l in receipt(tx)["logs"] if l["topics"][0] == T["Transfer"] and int(l["logIndex"], 16) < li and len(l["topics"]) == 3]
            if prior:
                t = prior[-1]
                out.append({"tx": tx, "block": b, "payer": topic_addr(t["topics"][1]), "payee": topic_addr(t["topics"][2]), "amount": int(t["data"], 16), "token": t["address"].lower()})
    return out, meta


def deploy_block(addr):
    lo, hi = 0, PIN_BLOCK
    while hi - lo > 1:
        mid = (lo + hi) // 2
        if len(call("eth_getCode", [addr, hex(mid)])) > 2:
            hi = mid
        else:
            lo = mid
    return hi


def x402_batch(lo, hi, lookback):
    deployed = deploy_block(BATCH)
    start = max(deployed, hi - lookback + 1)
    every = logs(BATCH, start, hi)
    chan = {}
    for _, _, _, topics, data in every:
        if topics[0][:10] == T["ChannelCreated"]:
            chan[topics[1]] = {"payer": "0x" + data[2 + 24 : 2 + 64], "receiver": "0x" + data[2 + 128 + 24 : 2 + 192], "token": "0x" + data[2 + 256 + 24 : 2 + 320]}
    out, unmapped = [], 0
    for b, li, tx, topics, data in every:
        if topics[0][:10] != T["Claimed"] or b < lo:
            continue
        c = chan.get(topics[1])
        if c is None:
            unmapped += 1
            continue
        out.append({"tx": tx, "block": b, "payer": c["payer"], "payee": c["receiver"], "amount": word(data, 0), "token": c["token"]})
    return out, {"deploy_block": deployed, "channel_scan_from_block": start, "channels": len(chan), "claims_unmapped": unmapped}


def acp(lo, hi, lookback):
    meta, out = {}, []
    for name, addr in ACP.items():
        ls = logs(addr, hi - lookback + 1, hi)
        meta[name] = {"logs_in_lookback": len(ls), "last_block": max((l[0] for l in ls), default=None)}
    jobs = {}
    for b, li, tx, topics, data in logs(ACP["acp_node_v2_sdk"], hi - lookback + 1, hi):
        t0 = topics[0][:10]
        if t0 == T["JobCreated"]:
            jobs[topics[1]] = (topic_addr(topics[2]), topic_addr(topics[3]))
        elif t0 == T["PaymentReleased"] and topics[1] in jobs:
            client, provider = jobs[topics[1]]
            out.append({"tx": tx, "block": b, "payer": client, "payee": provider, "amount": word(data, 0), "token": USDC})
    meta["lookback_blocks"] = lookback
    meta["span"] = "whole lookback (ACP is too sparse for the window); funder heuristics still use the window"
    meta["jobs_created"] = len(jobs)
    return out, meta


def quantiles(xs):
    if not xs:
        return None
    xs = sorted(xs)
    q = lambda p: xs[min(len(xs) - 1, int(p * len(xs)))]
    return {"n": len(xs), "min": xs[0], "p10": q(0.1), "p50": q(0.5), "p90": q(0.9), "p99": q(0.99), "max": xs[-1], "sum": sum(xs)}


def agent_index():
    owners, wallets = {}, {}
    sdir = os.path.join(CACHE, "state")
    for fn in os.listdir(sdir):
        if not fn.endswith(".jsonl.gz"):
            continue
        with gzip.open(os.path.join(sdir, fn), "rt") as f:
            for line in f:
                i, owner, _, wallet = json.loads(line)
                if owner:
                    owners.setdefault(owner, set()).add(i)
                if wallet and wallet != "0x" + "0" * 40:
                    wallets.setdefault(wallet, owner)
    return owners, wallets


def analyze(rows, funders, owners, wallets):
    usdc = [r for r in rows if r["token"] == USDC]
    pairs = collections.Counter((r["payer"], r["payee"]) for r in usdc)
    vol = collections.Counter()
    for r in usdc:
        vol[(r["payer"], r["payee"])] += r["amount"]
    amounts = collections.defaultdict(list)
    for r in usdc:
        amounts[(r["payer"], r["payee"])].append(r["amount"])
    total = sum(vol.values()) or 1
    by_payee_payers = collections.defaultdict(set)
    for p, q in pairs:
        by_payee_payers[q].add(p)

    def owner_of(a):
        return a if a in owners else wallets.get(a)

    flags = {
        "self_payment": {k for k in pairs if k[0] == k[1]},
        "round_trip": {k for k in pairs if (k[1], k[0]) in pairs and k[0] != k[1]},
        "micro_repeat": {k for k in pairs if pairs[k] >= REPEAT and statistics.median(amounts[k]) <= MICRO},
        "payee_funded_payer": {k for k in pairs if k[1] in funders.get(k[0], set())},
        "shared_funder_fanin": set(),
        "same_8004_owner": {k for k in pairs if owner_of(k[0]) and owner_of(k[0]) == owner_of(k[1]) and k[0] != k[1]},
    }
    for payee, ps in by_payee_payers.items():
        fc = collections.Counter(f for p in ps for f in funders.get(p, set()) if f != payee)
        for f, n in fc.items():
            if n >= 3:
                flags["shared_funder_fanin"] |= {(p, payee) for p in ps if f in funders.get(p, set())}
    top10 = sum(v for _, v in vol.most_common(10))
    linked = {"payer_is_8004_owner_or_wallet": sum(1 for r in usdc if owner_of(r["payer"])), "payee_is_8004_owner_or_wallet": sum(1 for r in usdc if owner_of(r["payee"]))}
    return {
        "payments": len(rows),
        "usdc_payments": len(usdc),
        "amount_usdc_units": quantiles([r["amount"] for r in usdc]),
        "unique_payers": len({p for p, _ in pairs}),
        "unique_payees": len({q for _, q in pairs}),
        "unique_pairs": len(pairs),
        "payments_per_pair": quantiles(list(pairs.values())),
        "top10_pairs_volume_share": round(top10 / total, 4),
        "linked_to_8004": linked,
        "heuristics": {
            name: {"pairs": len(ks), "payments": sum(pairs[k] for k in ks), "volume_share": round(sum(vol[k] for k in ks) / total, 4)}
            for name, ks in flags.items()
        },
    }


def main():
    hours = float(sys.argv[1]) if len(sys.argv) > 1 else 6
    lookback = int(sys.argv[2]) if len(sys.argv) > 2 else 6_000_000
    ts = lambda b: int(call("eth_getBlockByNumber", [hex(b), False])["timestamp"], 16)
    hi = PIN_BLOCK
    block_time = (ts(hi) - ts(hi - 10_000)) / 10_000
    lo = hi - int(hours * 3600 / block_time) + 1
    owners, wallets = agent_index()
    sources = {}
    sources["eip3009"] = eip3009(lo, hi)
    sources["x402_p2p"] = x402_p2p(lo, hi)
    sources["x402_batch"] = x402_batch(lo, hi, lookback)
    sources["acp_node_v2_sdk_lookback"] = acp(lo, hi, lookback)
    payers = {r["payer"] for rows, _ in sources.values() for r in rows}
    funders = collections.defaultdict(set)
    for _, _, _, topics, _ in transfers_from(payers, lo, hi, 2):
        funders[topic_addr(topics[2])].add(topic_addr(topics[1]))
    result = {
        "pin_block": hi,
        "window": {"hours": hours, "block_time_s": block_time, "from_block": lo, "to_block": hi, "from_ts": ts(lo), "to_ts": ts(hi)},
        "lookback": {"blocks": lookback, "from_ts": ts(hi - lookback + 1)},
        "heuristics_def": {
            "self_payment": "payer == payee",
            "round_trip": "both A->B and B->A in window",
            "micro_repeat": f">= {REPEAT} payments on the pair with median <= {MICRO} units (0.01 USDC)",
            "payee_funded_payer": "payee sent USDC to payer in window (circular funding)",
            "shared_funder_fanin": ">= 3 payers of one payee received USDC from one common address (not the payee) in window",
            "same_8004_owner": "payer and payee resolve to the same 8004 owner (address is an owner, or an agentWallet mapped to its owner) at PIN_BLOCK",
        },
        "agents_index": {"owners": len(owners), "agent_wallets_set": len(wallets)},
        "sources": {name: {"meta": meta, **analyze(rows, funders, owners, wallets)} for name, (rows, meta) in sources.items()},
    }
    os.makedirs(RESULTS, exist_ok=True)
    with open(os.path.join(RESULTS, "payments.json"), "w") as f:
        json.dump(result, f, indent=1, sort_keys=True)
    print(json.dumps({k: {"n": v["payments"], "pairs": v["unique_pairs"]} for k, v in result["sources"].items()}))


if __name__ == "__main__":
    main()
