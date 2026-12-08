"""Judge the pilot's traffic with a third, independent implementation: the spec-only blind implementation
from origin/exp/blind-impl (experiments/blind/ravenport_blind).

The pilot calls `crosscheck` before it stops anvil. For every Ravenport message between the parties
it records the blind implementation's verdict (parse, signatures, offer state at the logged time),
compares each seller auth digest with the chain's `authDigest`, and checks every listing entry the
parties served (entry signature by the agent owner, contentHash of the served bytes, backlink).
Writes RESULTS/crosscheck.json.

Simplification: the blind replay treats every auth nonce as unused, because the chain is read after
the run, when the nonces of placed orders are already used.
"""

import json
import pathlib
import sys

from chain import Chain, calldata
from eth_utils import keccak
from metrics import find_ravenport

ZERO_TOPIC_ADDR = "0x" + "00" * 20


class AnvilView:
    """The chain interface the blind OfferBook expects, read from anvil."""

    def __init__(self, chain: Chain, env: dict):
        self.c, self.chain_id = chain, env["chainId"]
        self.proxy = env["contracts"]["ravenport"].lower()
        self.nesp = env["contracts"]["nesp"].lower()

    def owner_of(self, chain_id, registry, agent_id):
        if chain_id != self.chain_id:
            return None
        try:
            return self.c.call(registry, "ownerOf(uint256)", ["uint256"], [agent_id], ["address"])[0].lower()
        except RuntimeError:
            return None

    def has_code(self, chain_id, address):
        return chain_id == self.chain_id and self.c.rpc("eth_getCode", address, "latest") not in ("0x", "0x0")

    def erc1271(self, chain_id, address, digest, signature):
        return False  # every signer in the pilot is an EOA

    def is_used(self, chain_id, registry, agent_id, nonce):
        return False


def crosscheck(results: pathlib.Path, env: dict, chain: Chain, blind_dir: pathlib.Path) -> dict:
    sys.path.insert(0, str(blind_dir))
    from ravenport_blind import negotiation as neg
    from ravenport_blind import ravenport as rv
    from ravenport_blind.sig import ecdsa_recover

    view = AnvilView(chain, env)
    book = neg.OfferBook(view)
    lines = [json.loads(x) for x in (results / "wire.jsonl").read_text().splitlines() if x.strip()]
    messages, auths, listings, scenario = [], [], [], ""
    for row in lines:
        if "marker" in row:
            scenario = row["marker"]
            continue
        if row["sender"] == "runner":
            continue
        if row["method"] == "GET":
            if row["url"].endswith("/registration.json") and row["status"] == 200:
                listings += _registration(row, lines, view, rv, ecdsa_recover, scenario)
            continue
        for raw, direction in ((row["req"], "request"), (row["resp"], "response")):
            try:
                found = find_ravenport(json.loads(raw)) if raw else []
            except ValueError:
                found = []
            for m in found:
                effective, reason = book.receive(m, int(row["t"]))
                entry = {"scenario": scenario, "sender": row["sender"], "direction": direction, "type": m["type"],
                         "id": m.get("id"), "blindVerdict": "received" if effective else reason}
                messages.append(entry)
                if m.get("auth") and m["type"] in ("ravenport.offer", "ravenport.accept"):
                    auths.append(_auth(m, book, view, chain, env, rv, neg, scenario))
    out = {"messages": messages, "auths": auths, "listings": listings}
    (results / "crosscheck.json").write_text(json.dumps(out, indent=1) + "\n")
    return out


def _auth(m, book, view, chain, env, rv, neg, scenario) -> dict:
    offer_id = m["id"] if m["type"] == "ravenport.offer" else m.get("replyTo")
    entry = book.entries.get(offer_id)
    if entry is None:
        return {"scenario": scenario, "message": m.get("id"), "result": "offer unknown to the blind book"}
    values = neg.seller_auth_values(entry.offer, m["auth"]["nonce"])
    blind = rv.auth_digest(view.chain_id, env["contracts"]["ravenport"], values)
    tup = tuple(values[n] if t not in ("bytes32",) else bytes.fromhex(values[n][2:]) for t, n in rv.AGENT_ORDER_AUTH.fields)
    raw = chain.rpc("eth_call", {"to": env["contracts"]["ravenport"],
                                 "data": "0x" + calldata(rv.FUNCTIONS["authDigest"], [rv.AUTH_TUPLE], [tup]).hex()}, "latest")
    return {"scenario": scenario, "message": m.get("id"), "blindDigest": "0x" + blind.hex(), "chainDigest": raw,
            "equal": "0x" + blind.hex() == raw}


def _registration(row, lines, view, rv, ecdsa_recover, scenario) -> list[dict]:
    try:
        reg = json.loads(row["resp"])
    except ValueError:
        return [{"scenario": scenario, "url": row["url"], "result": "registration file is not JSON"}]
    owned = reg.get("registrations") or []
    out = []
    for section, kind in (("services", 0), ("demands", 1)):
        for e in reg.get(section) or []:
            if e.get("name") != "Ravenport":
                continue
            for r in owned:
                chain_part, addr = r["agentRegistry"].split(":")[1:]
                canonical = f"eip155:{int(chain_part)}:{addr.lower()}"
                digest = rv.listing_digest({"kind": kind, "agentRegistry": canonical, "agentId": int(r["agentId"]),
                                            "uri": e["endpoint"], "contentHash": e["contentHash"]})
                signer = ecdsa_recover(digest, bytes.fromhex(e["signature"][2:]))
                owner = view.owner_of(int(chain_part), addr, int(r["agentId"]))
                doc = next((x for x in lines if x.get("url") == e["endpoint"] and x.get("method") == "GET"), None)
                doc_hash = "0x" + keccak(doc["resp"].encode()).hex() if doc else None
                back = None
                if doc:
                    regs = json.loads(doc["resp"]).get("registrations") or []
                    back = any(f"eip155:{int(x['agentRegistry'].split(':')[1])}:{x['agentRegistry'].split(':')[2].lower()}" == canonical
                               and int(x["agentId"]) == int(r["agentId"]) for x in regs)
                out.append({"scenario": scenario, "registration": row["url"], "section": section, "endpoint": e["endpoint"],
                            "entrySignedByOwner": signer == owner, "signerField": e.get("signer"),
                            "contentHashMatchesServedBytes": doc_hash == e["contentHash"].lower() if doc_hash else None,
                            "documentPointsBack": back})
    return out
