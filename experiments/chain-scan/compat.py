"""Does a SPEC §3-shaped registration file survive the ERC-8004 text and the agent0 parsers?

Checks
  erc_text     structural rules quoted from ERC-8004 (ethereum/ERCs, pinned in sources.json).
  agent0_py    RegistrationFile.from_dict from agent0-py (pinned commit), executed for real:
               does it parse, and what survives a from_dict -> to_dict round trip.
  agent0_ts    agent0-sdk (npm, version in output) loader + publish serializer, executed by
               agent0ts_check.mjs when cache/tools holds node and the package (run.sh installs them).
  live_agent0  the same parser over every parsed live registration file (data: all, remote sample),
               to calibrate how often it already rejects real files.
Writes results/compat.json.
"""

import collections
import importlib.util
import json
import os
import subprocess
import sys

from fetch import decode_data_uri, load_state, read_log, scheme
from rpc import CACHE, RESULTS
from stats import parse

TYPE_V1 = "https://eips.ethereum.org/EIPS/eip-8004#registration-v1"
SIG = {"contentHash": "0x" + "11" * 32, "signer": "0x" + "22" * 20, "signature": "0x" + "33" * 65}
REG = [{"agentId": 22, "agentRegistry": "eip155:8453:0x8004A169FB4a3325136EB29fA0ceB6D2e539a432"}]
A2A = {"name": "A2A", "endpoint": "https://a.example/.well-known/agent-card.json", "version": "0.3.0"}
RP_SVC = {"name": "Ravenport", "endpoint": "https://a.example/svc.json", "version": "1", **SIG}
RP_DEM = {"name": "Ravenport", "endpoint": "https://a.example/demand-42.json", "version": "1", **SIG}
BASE = {"type": TYPE_V1, "name": "n", "description": "d", "image": "https://a.example/i.png"}

FIXTURES = {
    "spec3_example": {**BASE, "services": [A2A, RP_SVC], "demands": [RP_DEM], "registrations": REG},
    "spec3_example_plus_active_x402": {**BASE, "services": [A2A, RP_SVC], "demands": [RP_DEM], "x402Support": False, "active": True, "registrations": REG},
    "demands_only_no_ravenport_service": {**BASE, "services": [A2A], "demands": [RP_DEM], "registrations": REG},
    "erc8004_own_example": {
        **BASE,
        "services": [
            {"name": "web", "endpoint": "https://web.agentxyz.com/"},
            A2A,
            {"name": "MCP", "endpoint": "https://mcp.agent.eth/", "version": "2025-06-18"},
            {"name": "OASF", "endpoint": "ipfs://cid", "version": "0.8", "skills": [], "domains": []},
            {"name": "ENS", "endpoint": "vitalik.eth", "version": "v1"},
            {"name": "DID", "endpoint": "did:method:foobar", "version": "v1"},
            {"name": "email", "endpoint": "mail@myagent.com"},
        ],
        "x402Support": False,
        "active": True,
        "registrations": REG,
        "supportedTrust": ["reputation"],
    },
}


def erc_text_check(doc):
    """Rules the ERC-8004 text states for the registration file. It states none about unknown keys."""
    errs = []
    if doc.get("type") != TYPE_V1:
        errs.append("type != registration-v1")
    for k in ("name", "description", "image"):
        if not isinstance(doc.get(k), str):
            errs.append(f"{k} not a string")
    svc = doc.get("services")
    if not isinstance(svc, list) or not all(isinstance(e, dict) and "name" in e and "endpoint" in e for e in svc):
        errs.append("services entries need name and endpoint")
    regs = doc.get("registrations", [])
    if not all(isinstance(r, dict) and {"agentId", "agentRegistry"} <= set(r) for r in regs):
        errs.append("registration missing a mandatory field")
    warns = [f"absent: {k} (shown in the MUST-structure example)" for k in ("x402Support", "active") if k not in doc]
    if not regs:
        warns.append("no registrations (SHOULD have at least one)")
    return {"errors": errs, "warnings": warns}


def load_agent0():
    path = os.path.join(CACHE, "vendor", "agent0py_models.py")
    spec = importlib.util.spec_from_file_location("agent0py_models", path)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    return mod.RegistrationFile


def agent0_check(RF, doc):
    try:
        rf = RF.from_dict(doc)
    except Exception as e:  # noqa: BLE001 - the failure class is the measurement
        return {"parsed": False, "error": f"{type(e).__name__}: {e}"}
    out = rf.to_dict(8453, "0x8004A169FB4a3325136EB29fA0ceB6D2e539a432")
    svc = [e for e in out.get("services", []) if e.get("name") == "Ravenport"]
    return {
        "parsed": True,
        "active_after_parse": rf.active,
        "round_trip_keeps_demands": "demands" in out,
        "round_trip_keeps_ravenport_service": bool(svc),
        "round_trip_keeps_entry_signature_fields": bool(svc) and all(set(SIG) <= set(e) for e in svc),
    }


def agent0_ts():
    here = os.path.dirname(os.path.abspath(__file__))
    node = os.path.join(CACHE, "tools", "node", "bin", "node")
    pkg = os.path.join(CACHE, "tools", "a0ts", "node_modules", "agent0-sdk")
    if not (os.path.exists(node) and os.path.isdir(pkg)):
        return None
    path = os.path.join(CACHE, "fixtures.json")
    with open(path, "w") as f:
        json.dump(FIXTURES, f)
    out = subprocess.run([node, os.path.join(here, "agent0ts_check.mjs"), path, pkg], capture_output=True, text=True, check=True, timeout=120)
    return json.loads(out.stdout)


def live_docs():
    for r in load_state():
        if r[1] is not None and scheme(r[2]) == "data":
            yield "data", parse(decode_data_uri(r[2]))
    fetched = {u: o["sha256"] for u, o in read_log().items() if o.get("sha256")}
    by_id = {r[0]: r for r in load_state()}
    for s, ids in json.load(open(os.path.join(CACHE, "sample.json")))["sample"].items():
        for i in ids:
            h = fetched.get(by_id[i][2])
            if h:
                yield s, parse(open(os.path.join(CACHE, "files", h), "rb").read())


def main():
    RF = load_agent0()
    ts = agent0_ts() or {}
    fixtures = {name: {"erc_text": erc_text_check(doc), "agent0_py": agent0_check(RF, doc), "agent0_ts": ts.get(name)} for name, doc in FIXTURES.items()}
    live = collections.defaultdict(collections.Counter)
    for src, doc in live_docs():
        if doc is None:
            continue
        r = agent0_check(RF, doc)
        live[src]["files"] += 1
        live[src]["parsed" if r["parsed"] else r["error"].split(":")[0]] += 1
        if not r["parsed"] and "is not a valid EndpointType" in r["error"]:
            live[src]["rejected_unknown_service_name"] += 1
    result = {"agent0_ts_version": ts.get("version"), "fixtures": fixtures, "agent0_py_on_live_files": {k: dict(v) for k, v in live.items()}}
    os.makedirs(RESULTS, exist_ok=True)
    with open(os.path.join(RESULTS, "compat.json"), "w") as f:
        json.dump(result, f, indent=1, sort_keys=True)
    print(json.dumps(result, indent=1))


if __name__ == "__main__":
    main()
