"""Cross-check the two parties against each other and against the runner's own reading of the spec.

- Digests: for every offer and decline on the wire, the RavenportDeal or RavenportDecline digest from the
  buyer's code, the seller's code and the runner's (eth_account's typed-data encoder) must be equal.
- Signers: every offer's and accept's dealSig, and every decline's sig, must recover, over the runner's digest,
  to the signer negotiation §4 names: the agent's owner for a side with an agent, else that side's wallet.
  A decline's replyType (0 offer, 1 accept) is taken from what its replyTo was on the wire.
- Views: for every offer both sides recorded, and every order both sides recorded, what each side concluded.

The pilot calls `crosscheck` while the parties still run (it asks them for digests). Writes RESULTS/crosscheck.json.
"""

import json
import pathlib

from eth_account import Account
from eth_account.messages import encode_typed_data
from metrics import find_ravenport

DOMAIN = {"name": "Ravenport", "version": "1"}
DOMAIN_TYPE = [{"name": "name", "type": "string"}, {"name": "version", "type": "string"}]
DEAL_TYPE = [{"name": n, "type": t} for n, t in (
    ("offerId", "bytes32"), ("listingKind", "uint8"), ("listingUri", "string"), ("listingHash", "bytes32"),
    ("chainId", "uint256"), ("nesp", "address"), ("tokenAddr", "address"), ("price", "uint256"), ("dueSec", "uint48"),
    ("revSec", "uint48"), ("disSec", "uint48"), ("client", "address"), ("contractor", "address"),
    ("clientAgentRegistry", "string"), ("clientAgentId", "uint256"), ("contractorAgentRegistry", "string"),
    ("contractorAgentId", "uint256"), ("taskHash", "bytes32"), ("expiresAt", "uint64"))]


def _b32(h: str) -> bytes:
    return bytes.fromhex(h[2:].rjust(64, "0"))


def deal_digest(offer: dict):
    t, listing = offer["terms"], offer["listing"]
    _, chain_id, nesp = t["nesp"].split(":")
    ca, ka = t.get("clientAgent"), t.get("contractorAgent")
    msg = {"offerId": _b32(offer["id"]), "listingKind": int(listing["kind"]), "listingUri": listing["uri"],
           "listingHash": _b32(listing["contentHash"]), "chainId": int(chain_id), "nesp": nesp,
           "tokenAddr": t["token"], "price": int(t["price"]), "dueSec": int(t["dueSec"]), "revSec": int(t["revSec"]),
           "disSec": int(t["disSec"]), "client": t["client"], "contractor": t["contractor"],
           "clientAgentRegistry": ca["agentRegistry"] if ca else "", "clientAgentId": int(ca["agentId"]) if ca else 0,
           "contractorAgentRegistry": ka["agentRegistry"] if ka else "",
           "contractorAgentId": int(ka["agentId"]) if ka else 0,
           "taskHash": _b32(offer["taskHash"]) if offer.get("taskHash") else bytes(32), "expiresAt": int(offer["expiresAt"])}
    return encode_typed_data(full_message={"types": {"EIP712Domain": DOMAIN_TYPE, "RavenportDeal": DEAL_TYPE},
                                           "primaryType": "RavenportDeal", "domain": DOMAIN, "message": msg})


def decline_digest(decline: dict, reply_type: int):
    return encode_typed_data(full_message={
        "types": {"EIP712Domain": DOMAIN_TYPE, "RavenportDecline": [{"name": "replyTo", "type": "bytes32"},
                                                                    {"name": "replyType", "type": "uint8"}]},
        "primaryType": "RavenportDecline", "domain": DOMAIN,
        "message": {"replyTo": _b32(decline["replyTo"]), "replyType": reply_type}})


def _hex_digest(signable) -> str:
    from eth_utils import keccak
    return "0x" + keccak(b"\x19" + signable.version + signable.header + signable.body).hex()


def _same_agent(a, b) -> bool:
    return bool(a and b) and a["agentRegistry"].lower() == b["agentRegistry"].lower() and int(a["agentId"]) == int(b["agentId"])


def _side(offer: dict, sender) -> str | None:
    """Which side of the offer's terms sent a message from `sender` (an agent ref or null)."""
    t = offer["terms"]
    if sender is None:
        return "client" if t.get("clientAgent") is None else "contractor" if t.get("contractorAgent") is None else None
    return "client" if _same_agent(sender, t.get("clientAgent")) else "contractor" if _same_agent(sender, t.get("contractorAgent")) else None


def _expected_signer(run, offer: dict, side: str) -> str:
    agent = offer["terms"].get(f"{side}Agent")
    if agent is None:
        return offer["terms"][side].lower()
    registry = agent["agentRegistry"].split(":")[2]
    return run.chain.call(registry, "ownerOf(uint256)", ["uint256"], [int(agent["agentId"])], ["address"])[0].lower()


def crosscheck(results: pathlib.Path, run) -> dict:
    seen: dict[str, dict] = {}
    order = []
    for line in (results / "wire.jsonl").read_text().splitlines():
        row = json.loads(line) if line.strip() else {}
        if "/control/" in row.get("url", "") or row.get("method") != "POST":
            continue
        mitm = row.get("sender") == "runner-mitm"
        for raw, injected in ((row.get("req"), mitm), (row.get("resp"), mitm)):
            try:
                found = find_ravenport(json.loads(raw)) if raw else []
            except ValueError:
                found = []
            for m in found:
                key = json.dumps(m, sort_keys=True)
                if key not in seen:
                    seen[key] = {"message": m, "injected": injected}
                    order.append(key)
    msgs = [seen[k] for k in order]
    offers = {m["message"]["id"].lower(): m["message"] for m in msgs if m["message"]["type"] == "ravenport.offer"}
    # Offers the runner delivered itself: the party that built them never learns how they were answered.
    delivered_by_runner = {m["message"]["id"].lower() for m in msgs
                           if m["injected"] and m["message"]["type"] == "ravenport.offer"}
    accepts = {m["message"]["id"].lower(): m["message"] for m in msgs
               if m["message"]["type"] == "ravenport.accept" and not m["injected"]}

    def reply_type(decline: dict) -> int | None:
        """0 when the decline answers an offer seen on the wire, 1 an accept the parties sent, else unknown."""
        to = str(decline.get("replyTo", "")).lower()
        return 0 if to in offers else 1 if to in accepts else None

    digests = []
    for item in msgs:
        m = item["message"]
        if m["type"] not in ("ravenport.offer", "ravenport.decline"):
            continue
        kind = "offer" if m["type"] == "ravenport.offer" else "decline"
        rt = reply_type(m) if kind == "decline" else None
        if kind == "decline" and rt is None:
            continue  # a decline of a message the parties never sent has no defined digest
        try:
            mine = _hex_digest(deal_digest(m) if kind == "offer" else decline_digest(m, rt))
        except Exception as e:  # noqa: BLE001 - a malformed (injected) message has no digest
            mine = f"error: {e!r}"
        row = {"type": m["type"], "id": m.get("id"), "injected": item["injected"], "runner": mine}
        if kind == "decline":
            row["replyType"] = rt
        for party in (run.buyer, run.seller):
            res = party.ctl("digest", **({kind: m} if kind == "offer" else {"decline": m, "replyType": rt}))
            row[party.role] = res.get("digest", "").lower() if res.get("ok") else f"error: {res.get('error')}"
        row["equal"] = row["runner"] == row["buyer"] == row["seller"]
        digests.append(row)

    signers = []
    for item in msgs:
        m = item["message"]
        if m["type"] == "ravenport.offer":
            offer, side = m, _side(m, m.get("from"))
        elif m["type"] == "ravenport.accept" and m.get("replyTo", "").lower() in offers:
            offer = offers[m["replyTo"].lower()]
            first = _side(offer, offer.get("from"))
            side = {"client": "contractor", "contractor": "client"}.get(first)
        elif m["type"] == "ravenport.decline" and reply_type(m) is not None:
            # declining an offer: its counterparty signs; declining an accept: the offerer, over the accepted offer
            to = m["replyTo"].lower()
            of_offer = to in offers
            offer = offers[to] if of_offer else offers.get(str(accepts[to].get("replyTo", "")).lower())
            if offer is None:
                continue
            first = _side(offer, offer.get("from"))
            side = {"client": "contractor", "contractor": "client"}.get(first) if of_offer else first
        else:
            continue
        try:
            digest = deal_digest(offer) if m["type"] != "ravenport.decline" else decline_digest(m, reply_type(m))
            got = Account.recover_message(digest, signature=m["dealSig"] if "dealSig" in m else m["sig"]).lower()
        except Exception as e:  # noqa: BLE001
            got = f"error: {e!r}"
        want = _expected_signer(run, offer, side) if side else None
        signers.append({"type": m["type"], "id": m["id"], "injected": item["injected"], "side": side,
                        "expected": want, "recovered": got, "ok": got == want})

    states = json.loads((results / "party-state.json").read_text())
    views = []
    sellers = {"seller": states.get("seller", {}), "bidder": states.get("bidder", {})}
    buyer_offers = {o["id"].lower(): o for o in states.get("buyer", {}).get("offers", [])}
    for role, st in sellers.items():
        for o in st.get("offers", []):
            b = buyer_offers.get(o["id"].lower())
            if b and o["id"].lower() not in delivered_by_runner:
                views.append({"offer": o["id"], "between": f"buyer/{role}", "buyer": b.get("state"),
                              role: o.get("state"), "agree": b.get("state") == o.get("state")})
    buyer_orders = {str(o.get("orderId")): o for o in states.get("buyer", {}).get("orders", [])}
    orders = []
    for role, st in sellers.items():
        for o in st.get("orders", []):
            b = buyer_orders.get(str(o.get("orderId")))
            if b:
                orders.append({"orderId": o.get("orderId"), "buyerStatus": b.get("status"), f"{role}Status": o.get("status"),
                               "sameOffer": str(b.get("offerId", "")).lower() == str(o.get("offerId", "")).lower(),
                               f"{role}Reasons": o.get("reasons")})

    organic = [d for d in digests if not d["injected"]]
    summary = {"digests": f"{sum(d['equal'] for d in organic)}/{len(organic)} equal on party traffic, "
                          f"{sum(d['equal'] for d in digests) - sum(d['equal'] for d in organic)}/"
                          f"{len(digests) - len(organic)} on messages the runner injected",
               "signers": f"{sum(s['ok'] for s in signers if not s['injected'])}/"
                          f"{sum(not s['injected'] for s in signers)} party signatures by the expected signer",
               "offerViews": f"{sum(v['agree'] for v in views)}/{len(views)} offers seen the same by both sides",
               "orderViews": f"{sum(o['sameOffer'] for o in orders)}/{len(orders)} orders tied to the same offer by both sides"}
    out = {"summary": summary, "digests": digests, "signers": signers, "offerViews": views, "orderViews": orders}
    (results / "crosscheck.json").write_text(json.dumps(out, indent=1) + "\n")
    return out
