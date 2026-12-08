"""Aggregate statistics over agents at PIN_BLOCK and their registration files.

Exact over all agents: URI scheme mix, owner clusters, agentWallet state, data: file contents.
Sample-based (fetch.py) for https/http/ipfs: fetch outcome and file contents, with 95% Wilson CIs.
Writes results/registry.json and results/content-hashes.json.
"""

import collections
import hashlib
import json
import math
import os
import urllib.parse

from fetch import decode_data_uri, load_state, read_log, scheme
from rpc import CACHE, IDENTITY_REGISTRY, PIN_BLOCK, RESULTS

ZERO = "0x" + "0" * 40
STD_TOP = {"type", "name", "description", "image", "services", "x402Support", "active", "registrations", "supportedTrust"}
STD_ENTRY = {"name", "endpoint", "version", "skills", "domains"}
TYPE_V1 = "https://eips.ethereum.org/EIPS/eip-8004#registration-v1"
PLATFORM_MIN = 1000


def wilson(k, n):
    if n == 0:
        return None
    z, p = 1.96, k / n
    d = 1 + z * z / n
    c = (p + z * z / (2 * n)) / d
    h = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / d
    return {"k": k, "n": n, "p": round(p, 4), "lo": round(max(0, c - h), 4), "hi": round(min(1, c + h), 4)}


def quantiles(xs):
    if not xs:
        return None
    xs = sorted(xs)
    q = lambda p: xs[min(len(xs) - 1, int(p * len(xs)))]
    return {"n": len(xs), "min": xs[0], "p10": q(0.1), "p50": q(0.5), "p90": q(0.9), "p99": q(0.99), "max": xs[-1]}


def parse(data):
    if data is None:
        return None
    try:
        doc = json.loads(data)
    except (ValueError, UnicodeDecodeError):
        return None
    return doc if isinstance(doc, dict) else None


def content_stats(docs, sizes, n_total):
    """docs: list of parsed dicts (None = not JSON object), one per agent."""
    ok = [d for d in docs if d is not None]
    c = collections.Counter
    types, names, top_custom, entry_custom = c(), c(), c(), c()
    has = c()
    for d in ok:
        types[d.get("type") if isinstance(d.get("type"), str) else repr(type(d.get("type")).__name__)] += 1
        for k in d:
            if k not in STD_TOP:
                top_custom[k] += 1
        svc = d.get("services")
        legacy = d.get("endpoints")
        has["services"] += isinstance(svc, list)
        has["legacy_endpoints_key"] += isinstance(legacy, list) and not isinstance(svc, list)
        has["registrations"] += isinstance(d.get("registrations"), list) and len(d["registrations"]) > 0
        has["x402Support"] += "x402Support" in d
        has["active_key"] += "active" in d
        has["active_true"] += d.get("active") is True
        has["supportedTrust"] += "supportedTrust" in d
        has["demands"] += "demands" in d
        entries = svc if isinstance(svc, list) else legacy if isinstance(legacy, list) else []
        names_here = set()
        for e in entries:
            if isinstance(e, dict):
                nm = e.get("name")
                names_here.add(nm.strip().lower() if isinstance(nm, str) else "<non-string>")
                for k in e:
                    if k not in STD_ENTRY:
                        entry_custom[k] += 1
        for nm in names_here:
            names[nm] += 1
        has["any_ravenport_like"] += any("ravenport" in n for n in names_here) or "demands" in d
        has["entry_with_signature_field"] += any(isinstance(e, dict) and ({"signature", "signer", "contentHash"} & set(e)) for e in entries)
    n = len(docs)
    keep = lambda counter, floor: {k: v for k, v in counter.most_common() if v >= floor}
    floor = max(2, math.ceil(0.001 * len(ok)))
    return {
        "agents": n,
        "json_object": wilson(len(ok), n),
        "type": keep(types, floor),
        "type_is_v1": wilson(types[TYPE_V1], len(ok)),
        "presence": {k: wilson(v, len(ok)) for k, v in sorted(has.items())},
        "service_names_share_of_files": {k: wilson(v, len(ok)) for k, v in names.most_common() if v >= floor},
        "custom_top_level_keys": keep(top_custom, floor),
        "custom_entry_keys": keep(entry_custom, floor),
        "size_bytes": quantiles(sizes),
        "distinct_contents": len(set(hashlib.sha256(json.dumps(d, sort_keys=True).encode()).hexdigest() for d in ok)),
        "count_floor_note": f"keys/names below {floor} files omitted",
    }


def main():
    rows = load_state()
    meta = json.load(open(os.path.join(CACHE, "state.meta.json")))
    assert len(rows) == meta["last_id"] and [r[0] for r in rows] == list(range(len(rows))), "state incomplete"
    live = [r for r in rows if r[1] is not None]
    schemes = collections.Counter(scheme(r[2]) for r in live)

    owners = collections.Counter(r[1] for r in live)
    sizes = sorted(owners.values(), reverse=True)
    buckets = collections.Counter("1" if s == 1 else "2-9" if s < 10 else "10-99" if s < 100 else "100-999" if s < 1000 else ">=1000" for s in sizes)
    agents_in = collections.Counter()
    for s in sizes:
        agents_in["1" if s == 1 else "2-9" if s < 10 else "10-99" if s < 100 else "100-999" if s < 1000 else ">=1000"] += s
    wallet = collections.Counter("zero" if (r[3] in (None, ZERO)) else "owner" if r[3] == r[1] else "other" for r in live)

    hosts = collections.Counter(urllib.parse.urlsplit(r[2]).hostname or "" for r in live if scheme(r[2]) in ("https", "http"))
    platforms = {h: n for h, n in hosts.most_common() if n >= PLATFORM_MIN}

    other = collections.Counter(
        "raw_json" if r[2].lstrip().startswith("{") else "other" for r in live if scheme(r[2]) == "other"
    )
    raw_json_docs = [parse(r[2].encode()) for r in live if scheme(r[2]) == "other" and r[2].lstrip().startswith("{")]
    hashes = {}
    data_docs, data_sizes = [], []
    for r in live:
        if scheme(r[2]) == "data":
            b = decode_data_uri(r[2])
            data_sizes.append(len(b) if b is not None else 0)
            data_docs.append(parse(b))
            if b is not None:
                hashes.setdefault(hashlib.sha256(b).hexdigest(), 0)
                hashes[hashlib.sha256(b).hexdigest()] += 1

    fetched = read_log()
    strata = json.load(open(os.path.join(CACHE, "sample.json")))
    sample = strata["sample"]
    by_id = {r[0]: r for r in rows}
    sampled = {}
    for s, ids in sample.items():
        outcomes, docs, szs, via = collections.Counter(), [], [], collections.Counter()
        for i in ids:
            o = fetched.get(by_id[i][2])
            if o is None:
                outcomes["not_attempted"] += 1
                continue
            outcomes["ok" if o.get("sha256") else (o.get("error") or "unknown")] += 1
            first = (o.get("attempts") or [[None, None, o.get("error")]])[0]
            outcomes["first_attempt_ok"] += bool(o.get("sha256")) and first[2] is None
            if o.get("sha256") and o.get("attempts"):
                via[o["attempts"][-1][0]] += 1
            for host, _, err in o.get("attempts", [])[:-1]:
                via[f"failed:{host}:{err}"] += 1
            if o.get("sha256"):
                b = open(os.path.join(CACHE, "files", o["sha256"]), "rb").read()
                szs.append(len(b))
                docs.append(parse(b))
                hashes.setdefault(o["sha256"], 0)
                hashes[o["sha256"]] += 1
        n = sum(v for k, v in outcomes.items() if k != "first_attempt_ok")
        sampled[s] = {
            "population_agents": strata["population"].get(s, 0),
            "sampled_agents": len(ids),
            "distinct_uris_in_sample": len({by_id[i][2] for i in ids}),
            "fetch_ok": wilson(outcomes["ok"], n),
            "fetch_ok_as_written": wilson(outcomes["first_attempt_ok"], n),
            "fetch_outcomes": dict(outcomes.most_common()),
            "ipfs_gateway_attempts": dict(via.most_common()) if via else None,
            "content": content_stats(docs, szs, len(ids)),
        }

    result = {
        "pin_block": PIN_BLOCK,
        "registry": IDENTITY_REGISTRY,
        "agents_minted": len(rows),
        "agents_live": len(live),
        "agents_burned_or_unreadable": len(rows) - len(live),
        "uri_scheme": dict(schemes.most_common()),
        "https_hosts": {"distinct": len(hosts), "platforms_ge_1000_agents": platforms, "share_on_platforms": round(sum(platforms.values()) / max(1, sum(hosts.values())), 4)},
        "owners": {
            "distinct": len(owners),
            "agents_per_owner": quantiles(sizes),
            "owners_by_cluster_size": dict(buckets),
            "agents_by_cluster_size": dict(agents_in),
            "top1_share": round(sizes[0] / len(live), 4),
            "top10_share": round(sum(sizes[:10]) / len(live), 4),
            "top100_share": round(sum(sizes[:100]) / len(live), 4),
        },
        "agent_wallet": {k: wilson(v, len(live)) for k, v in wallet.items()},
        "other_scheme_kinds": dict(other),
        "raw_json_uri_files": content_stats(raw_json_docs, [len(r[2]) for r in live if scheme(r[2]) == "other" and r[2].lstrip().startswith("{")], len(raw_json_docs)),
        "data_uri_files": content_stats(data_docs, data_sizes, len(data_docs)),
        "sampled_remote_files": sampled,
    }
    os.makedirs(RESULTS, exist_ok=True)
    with open(os.path.join(RESULTS, "registry.json"), "w") as f:
        json.dump(result, f, indent=1, sort_keys=True)
    with open(os.path.join(RESULTS, "content-hashes.json"), "w") as f:
        json.dump({"note": "sha256 of raw registration file bytes -> number of agents in scope (all data: URIs, sampled remote files)", "hashes": dict(sorted(hashes.items()))}, f, indent=0, sort_keys=True)
    print(json.dumps({k: result[k] for k in ("agents_minted", "agents_live", "uri_scheme")}))


if __name__ == "__main__":
    main()
