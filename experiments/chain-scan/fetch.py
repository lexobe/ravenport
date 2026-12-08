"""Fetch registration files for a seeded, stratified random sample of agents.

data: URIs are decoded locally for every agent (no network). Remote URIs are split into strata:
ipfs, http, one stratum per https host serving >= PLATFORM_MIN agents, and the https long tail.
A fixed-seed sample of agents is drawn per stratum (platform strata get PLATFORM_N); each distinct
URI is fetched once. Content-addressed URIs (ipfs://, or an https URL with an /ipfs/ path) try the
URI as written first, then each of GATEWAYS, one request per GATEWAY_PACE_S per gateway; every
attempt is recorded. Failed content-addressed URIs are retried on each run. Raw bytes go to cache/files/<sha256>;
cache/fetch.jsonl maps uri -> outcome, one line per fetch, appended and flushed per line.
Idempotent: URIs already in the fetch log are not fetched again.
Usage: python3 fetch.py [sample_per_stratum] [workers]
"""

import base64
import collections
import concurrent.futures as cf
import gzip
import hashlib
import json
import os
import random
import sys
import threading
import time
import urllib.parse

from rpc import CACHE, http_get

GATEWAYS = os.environ.get("IPFS_GATEWAYS", "https://ipfs.io/ipfs/ https://ipfs.filebase.io/ipfs/ https://gateway.pinata.cloud/ipfs/").split()
GATEWAY_PACE_S = 1.0
SEED = 8004
FILES = os.path.join(CACHE, "files")
LOG = os.path.join(CACHE, "fetch.jsonl")
PER_HOST = 2
PLATFORM_MIN = 1000
PLATFORM_N = 300
_host_locks = collections.defaultdict(lambda: threading.Semaphore(PER_HOST))
_last = collections.defaultdict(float)


def load_state():
    rows = []
    sdir = os.path.join(CACHE, "state")
    for fn in sorted(os.listdir(sdir)):
        if fn.endswith(".jsonl.gz"):
            with gzip.open(os.path.join(sdir, fn), "rt") as f:
                rows += [json.loads(line) for line in f]
    return rows


def scheme(uri):
    if not uri:
        return "empty"
    s = uri.split(":", 1)[0].lower() if ":" in uri[:12] else "noscheme"
    return s if s in ("data", "https", "http", "ipfs", "ar") else "other"


def decode_data_uri(uri):
    head, _, payload = uri.partition(",")
    if head.endswith(";base64"):
        try:
            return base64.b64decode(payload + "=" * (-len(payload) % 4))
        except ValueError:
            return None
    return urllib.parse.unquote_to_bytes(payload)


def stratum(uri, platforms):
    s = scheme(uri)
    if s != "https":
        return s
    host = urllib.parse.urlsplit(uri).hostname or ""
    return "https:" + host if host in platforms else "https:other"


def platform_hosts(rows):
    hosts = collections.Counter(urllib.parse.urlsplit(r[2]).hostname or "" for r in rows if scheme(r[2]) == "https")
    return {h for h, n in hosts.items() if n >= PLATFORM_MIN}


def read_log():
    """uri -> latest outcome; a torn last line from an interrupted run is ignored."""
    out = {}
    if os.path.exists(LOG):
        with open(LOG) as f:
            for line in f:
                try:
                    o = json.loads(line)
                except ValueError:
                    continue
                out[o["uri"]] = o
    return out


def ipfs_path(uri):
    if uri.lower().startswith("ipfs://"):
        rest = uri[7:]
        return rest[5:] if rest.startswith("ipfs/") else rest
    parts = urllib.parse.urlsplit(uri)
    if parts.scheme in ("http", "https") and parts.path.startswith("/ipfs/"):
        return parts.path[6:] + ("?" + parts.query if parts.query else "")
    return None


def to_urls(uri):
    path = ipfs_path(uri)
    if path is None:
        return [uri]
    urls = [] if uri.lower().startswith("ipfs://") else [uri]
    return urls + [g + path for g in GATEWAYS if g + path not in urls]


def store(data):
    h = hashlib.sha256(data).hexdigest()
    path = os.path.join(FILES, h)
    if not os.path.exists(path):
        with open(path + ".tmp", "wb") as f:
            f.write(data)
        os.replace(path + ".tmp", path)
    return h


def get_polite(url):
    host = urllib.parse.urlsplit(url).hostname or ""
    with _host_locks[host]:
        pace = GATEWAY_PACE_S if any(host == urllib.parse.urlsplit(g).hostname for g in GATEWAYS) else 0.25
        wait = _last[host] + pace - time.time()
        if wait > 0:
            time.sleep(wait)
        _last[host] = time.time()
        return http_get(url)


def fetch_one(uri):
    t0 = time.time()
    attempts = []
    for url in to_urls(uri):
        status, data, err = get_polite(url)
        attempts.append([urllib.parse.urlsplit(url).hostname, status, err])
        if data is not None:
            break
    out = {"uri": uri, "status": status, "error": err, "attempts": attempts, "ms": int(1000 * (time.time() - t0)), "ts": int(time.time())}
    if data is not None:
        out["sha256"] = store(data)
        out["size"] = len(data)
    return out


def main():
    n = int(sys.argv[1]) if len(sys.argv) > 1 else 2000
    workers = int(sys.argv[2]) if len(sys.argv) > 2 else 16
    os.makedirs(FILES, exist_ok=True)
    rows = load_state()
    platforms = platform_hosts(rows)
    strata = collections.defaultdict(list)
    for r in rows:
        if r[1] is not None:
            strata[stratum(r[2], platforms)].append(r)
    for r in strata["data"]:
        data = decode_data_uri(r[2])
        if data is not None:
            store(data)
    rng = random.Random(SEED)
    sample = {}
    for s in sorted(strata):
        if s in ("ipfs", "http", "https:other") or s.startswith("https:"):
            k = n if s in ("ipfs", "http", "https:other") else PLATFORM_N
            sample[s] = sorted(r[0] for r in rng.sample(strata[s], min(k, len(strata[s]))))
    with open(os.path.join(CACHE, "sample.json"), "w") as f:
        json.dump({"population": {s: len(v) for s, v in strata.items()}, "sample": sample}, f)
    by_id = {r[0]: r for r in rows}
    log = read_log()
    retry = {u for u, o in log.items() if ipfs_path(u) is not None and not o.get("sha256")}
    todo = sorted(({by_id[i][2] for ids in sample.values() for i in ids} - set(log)) | retry)
    rng.shuffle(todo)
    print(f"{len(rows)} agents; fetching {len(todo)} distinct URIs", flush=True)
    with open(LOG, "a") as log, cf.ThreadPoolExecutor(workers) as ex:
        for i, fut in enumerate(cf.as_completed([ex.submit(fetch_one, u) for u in todo])):
            out = fut.result()
            log.write(json.dumps(out) + "\n")
            log.flush()
            if i % 250 == 0:
                print(f"{i}/{len(todo)}", flush=True)


if __name__ == "__main__":
    main()
