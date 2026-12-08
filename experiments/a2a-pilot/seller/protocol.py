"""Ravenport's signed structs (SPEC §2.2, §3; negotiation §4) and negotiation messages (negotiation §3).

`parse` is the boundary: it turns a received JSON message into a normalized dict (ints as int, hex and
addresses lowercase, agents canonical) or raises Bad. Everything past it trusts that shape. `build_*`
make the JSON this party sends; the party re-parses its own output, so one parser defines the format.
"""

import os
import re

from eth_account import Account
from eth_account.messages import encode_typed_data
from eth_keys import keys

from .eth import ZERO32, Chain, ERC1271, checksum, keccak

SPEC_URI = "https://github.com/lexobe/ravenport/blob/main/specs/spec-negotiation.md"
REGISTRATION_TYPE = "https://eips.ethereum.org/EIPS/eip-8004#registration-v1"
ROLE_CLIENT, ROLE_CONTRACTOR = 0, 1
KIND_SERVICE, KIND_DEMAND = 0, 1
HALF_N = 0x7FFFFFFFFFFFFFFFFFFFFFFFFFFFFFFF5D576E7357A4501DDFE92F46681B20A0
ERC1271_MAGIC = bytes.fromhex("1626ba7e") + b"\x00" * 28

# Field lists exactly as SPEC §2.2, SPEC §3 and negotiation §4 write them.
STRUCTS = {
    "AgentOrderAuth": "uint8 role,address identityRegistry,uint256 agentId,address nesp,address client,"
                      "address contractor,address tokenAddr,uint48 dueSec,uint48 revSec,uint48 disSec,"
                      "uint8 listingKind,string listingUri,bytes32 listingHash,bytes32 nonce",
    "RavenportListing": "uint8 kind,string agentRegistry,uint256 agentId,string uri,bytes32 contentHash",
    "RavenportDeal": "bytes32 offerId,uint8 listingKind,string listingUri,bytes32 listingHash,uint256 chainId,"
                     "address nesp,address tokenAddr,uint256 price,uint48 dueSec,uint48 revSec,uint48 disSec,"
                     "address client,address contractor,string clientAgentRegistry,uint256 clientAgentId,"
                     "string contractorAgentRegistry,uint256 contractorAgentId,bytes32 taskHash,uint64 expiresAt",
}
SHORT_DOMAIN = {"name": "Ravenport", "version": "1"}


class Bad(Exception):
    """A message or document that fails a check; the message counts as not received."""


def rand32() -> str:
    return "0x" + os.urandom(32).hex()


# ---------- EIP-712

def struct_fields(primary: str) -> list[dict]:
    return [dict(zip(("type", "name"), f.split(" "))) for f in STRUCTS[primary].split(",")]


def eip712_digest(primary: str, domain: dict, values: dict):
    """Return (signable message, 32-byte digest)."""
    dom = [{"name": "name", "type": "string"}, {"name": "version", "type": "string"}]
    if "chainId" in domain:
        dom += [{"name": "chainId", "type": "uint256"}, {"name": "verifyingContract", "type": "address"}]
    sm = encode_typed_data(full_message={
        "types": {"EIP712Domain": dom, primary: struct_fields(primary)},
        "primaryType": primary, "domain": domain, "message": values,
    })
    return sm, keccak(b"\x19" + sm.version + sm.header + sm.body)


def sign(primary: str, domain: dict, values: dict, key: str) -> str:
    sm, _ = eip712_digest(primary, domain, values)
    return "0x" + bytes(Account.sign_message(sm, key).signature).hex()


def digest(primary: str, domain: dict, values: dict) -> bytes:
    return eip712_digest(primary, domain, values)[1]


def b32(h: str) -> bytes:
    return bytes.fromhex(h[2:])


def listing_values(kind: int, agent: dict, uri: str, content_hash: str) -> dict:
    return {"kind": kind, "agentRegistry": agent["agentRegistry"], "agentId": agent["agentId"], "uri": uri,
            "contentHash": b32(content_hash)}


def deal_values(offer: dict) -> dict:
    """negotiation §4: the RavenportDeal both sides sign for one offer."""
    t, li = offer["terms"], offer["listing"]
    ca, ka = t["clientAgent"], t["contractorAgent"]
    return {
        "offerId": b32(offer["id"]), "listingKind": li["kind"], "listingUri": li["uri"],
        "listingHash": b32(li["contentHash"]), "chainId": t["nespChainId"], "nesp": t["nesp"],
        "tokenAddr": t["token"], "price": t["price"], "dueSec": t["dueSec"], "revSec": t["revSec"],
        "disSec": t["disSec"], "client": t["client"], "contractor": t["contractor"],
        "clientAgentRegistry": ca["agentRegistry"] if ca else "", "clientAgentId": ca["agentId"] if ca else 0,
        "contractorAgentRegistry": ka["agentRegistry"] if ka else "",
        "contractorAgentId": ka["agentId"] if ka else 0,
        "taskHash": b32(offer["taskHash"] or ZERO32), "expiresAt": offer["expiresAt"],
    }


def auth_values(role: int, agent: dict, terms: dict, listing: dict, nonce: str) -> dict:
    """SPEC §2.2 AgentOrderAuth for one agent slot, fields taken from terms and listing (negotiation §3.6)."""
    return {
        "role": role, "identityRegistry": registry_address(agent), "agentId": agent["agentId"],
        "nesp": terms["nesp"], "client": terms["client"], "contractor": terms["contractor"],
        "tokenAddr": terms["token"], "dueSec": terms["dueSec"], "revSec": terms["revSec"], "disSec": terms["disSec"],
        "listingKind": listing["kind"], "listingUri": listing["uri"], "listingHash": b32(listing["contentHash"]),
        "nonce": b32(nonce),
    }


def auth_domain(chain_id: int, proxy: str) -> dict:
    return {**SHORT_DOMAIN, "chainId": chain_id, "verifyingContract": proxy}


def check_signature(chain: Chain, signer: str, dig: bytes, sig_hex: str) -> str | None:
    """SPEC §2.3 (OpenZeppelin 5.x SignatureChecker). Return None if valid, else the reason."""
    sig = bytes.fromhex(sig_hex[2:])
    if chain.has_code(signer):
        try:
            out = chain.rpc("eth_call", {"to": signer, "data": "0x" + ERC1271.calldata(dig, sig).hex()}, "latest")
        except Exception as e:
            return f"ERC-1271 call to {signer} failed: {e}"
        return None if bytes.fromhex(out[2:])[:32] == ERC1271_MAGIC else f"ERC-1271 signer {signer} rejected it"
    if len(sig) != 65:
        return f"signature is {len(sig)} bytes, not 65"
    r, s, v = int.from_bytes(sig[:32], "big"), int.from_bytes(sig[32:64], "big"), sig[64]
    if v not in (27, 28):
        return f"v is {v}, not 27 or 28"
    if s > HALF_N:
        return "s is in the upper half of the curve order"
    try:
        who = keys.Signature(vrs=(v - 27, r, s)).recover_public_key_from_msg_hash(dig).to_address().lower()
    except Exception as e:
        return f"cannot recover signer: {e}"
    return None if who == signer.lower() else f"signed by {who}, expected {signer.lower()}"


# ---------- identifiers (SPEC §2.1)

CANON_REG = re.compile(r"^eip155:([1-9][0-9]*):(0x[0-9a-f]{40})$")
LOOSE_REG = re.compile(r"^eip155:([0-9]+):(0x[0-9a-fA-F]{40})$")
NESP_REF = re.compile(r"^eip155:([1-9][0-9]*):(0x[0-9a-fA-F]{40})$")
UINT = re.compile(r"^(0|[1-9][0-9]*)$")
HEX32 = re.compile(r"^0x[0-9a-fA-F]{64}$")
ADDR = re.compile(r"^0x[0-9a-fA-F]{40}$")
HEXB = re.compile(r"^0x(?:[0-9a-fA-F]{2})+$")


def canonical_registry(s) -> str:
    """Any eip155 registry string (ERC-8004 style, checksummed) to SPEC §2.1 canonical form."""
    m = LOOSE_REG.match(s) if isinstance(s, str) else None
    if not m:
        raise Bad(f"not an eip155 agentRegistry: {s!r}")
    return f"eip155:{int(m.group(1))}:{m.group(2).lower()}"


def registry_address(agent: dict) -> str:
    return agent["agentRegistry"].rsplit(":", 1)[1]


def registry_chain(agent: dict) -> int:
    return int(agent["agentRegistry"].split(":")[1])


def agent_json(agent: dict | None):
    return None if agent is None else {"agentRegistry": agent["agentRegistry"], "agentId": str(agent["agentId"])}


def agent_matches(entry: dict, agent: dict) -> bool:
    """A registrations[] entry of a registration file or listing (8004 style) against a canonical agent."""
    if not isinstance(entry, dict):
        return False
    aid = entry.get("agentId")
    if isinstance(aid, str) and UINT.match(aid):
        aid = int(aid)  # SPEC §2.1: compared by integer value, JSON integer or decimal string
    if not isinstance(aid, int) or isinstance(aid, bool):
        return False
    try:
        return aid == agent["agentId"] and canonical_registry(entry.get("agentRegistry")) == agent["agentRegistry"]
    except Bad:
        return False


# ---------- message format (negotiation §3)

def _need(obj: dict, key: str):
    if key not in obj:
        raise Bad(f"missing field {key}")
    return obj[key]


def _uint256(v, what: str) -> int:
    if not isinstance(v, str) or not UINT.match(v) or int(v) >= 2**256:
        raise Bad(f"{what} must be a decimal integer string without leading zeros: {v!r}")
    return int(v)


def _int(v, what: str, bits: int) -> int:
    if not isinstance(v, int) or isinstance(v, bool) or not 0 <= v < 2**bits:
        raise Bad(f"{what} must be a JSON integer in uint{bits}: {v!r}")
    return v


def _hex32(v, what: str) -> str:
    if not isinstance(v, str) or not HEX32.match(v):
        raise Bad(f"{what} must be 0x and 32 bytes of hex: {v!r}")
    return v.lower()


def _addr(v, what: str) -> str:
    if not isinstance(v, str) or not ADDR.match(v):
        raise Bad(f"{what} must be a 0x address: {v!r}")
    return v.lower()


def _sig(v, what: str) -> str:
    if not isinstance(v, str) or not HEXB.match(v):
        raise Bad(f"{what} must be 0x hex bytes")
    return v.lower()


def _agent(v, what: str):
    if v is None:
        return None
    if not isinstance(v, dict):
        raise Bad(f"{what} must be an object or null")
    reg = _need(v, "agentRegistry")
    if not isinstance(reg, str) or not CANON_REG.match(reg):
        raise Bad(f"{what}.agentRegistry is not in canonical form (SPEC §2.1): {reg!r}")
    return {"agentRegistry": reg, "agentId": _uint256(_need(v, "agentId"), f"{what}.agentId")}


def _auth(v):
    if v is None:
        return None
    if not isinstance(v, dict):
        raise Bad("auth must be an object")
    return {"nonce": _hex32(_need(v, "nonce"), "auth.nonce"), "signature": _sig(_need(v, "signature"), "auth.signature")}


def _terms(t) -> dict:
    if not isinstance(t, dict):
        raise Bad("terms must be an object")
    m = NESP_REF.match(_need(t, "nesp")) if isinstance(t.get("nesp"), str) else None
    if not m:
        raise Bad(f"terms.nesp must be eip155:{{chainId}}:{{address}}: {t.get('nesp')!r}")
    for k in ("clientAgent", "contractorAgent"):
        _need(t, k)  # all terms fields MUST be present; null is the explicit "no agent"
    return {
        "nespChainId": int(m.group(1)), "nesp": m.group(2).lower(),
        "token": _addr(_need(t, "token"), "terms.token"), "price": _uint256(_need(t, "price"), "terms.price"),
        "dueSec": _int(_need(t, "dueSec"), "terms.dueSec", 48), "revSec": _int(_need(t, "revSec"), "terms.revSec", 48),
        "disSec": _int(_need(t, "disSec"), "terms.disSec", 48),
        "client": _addr(_need(t, "client"), "terms.client"), "contractor": _addr(_need(t, "contractor"), "terms.contractor"),
        "clientAgent": _agent(t["clientAgent"], "terms.clientAgent"),
        "contractorAgent": _agent(t["contractorAgent"], "terms.contractorAgent"),
    }


def _listing(li) -> dict:
    if not isinstance(li, dict):
        raise Bad("listing must be an object")
    kind = _int(_need(li, "kind"), "listing.kind", 8)
    if kind not in (KIND_SERVICE, KIND_DEMAND):
        raise Bad(f"listing.kind must be 0 or 1: {kind}")
    uri = _need(li, "uri")
    if not isinstance(uri, str) or not uri:
        raise Bad("listing.uri must be a non-empty string")
    return {"kind": kind, "uri": uri, "contentHash": _hex32(_need(li, "contentHash"), "listing.contentHash")}


def parse(data) -> dict:
    """negotiation §3: validate a received message and normalize it. Unknown fields are ignored."""
    if not isinstance(data, dict):
        raise Bad("message is not a JSON object")
    typ = _need(data, "type")
    if typ not in ("ravenport.offer", "ravenport.accept", "ravenport.decline", "ravenport.placed"):
        raise Bad(f"unknown type {typ!r}")
    m = {"type": typ, "id": _hex32(_need(data, "id"), "id"), "from": _agent(_need(data, "from"), "from")}
    reply = data.get("replyTo")
    if typ == "ravenport.offer":
        m["replyTo"] = None if reply is None else _hex32(reply, "replyTo")
        m["listing"] = _listing(_need(data, "listing"))
        m["terms"] = _terms(_need(data, "terms"))
        th = data.get("taskHash")
        m["taskHash"] = None if th is None else _hex32(th, "taskHash")
        m["expiresAt"] = _int(_need(data, "expiresAt"), "expiresAt", 64)
        m["dealSig"] = _sig(_need(data, "dealSig"), "dealSig")
        m["auth"] = _auth(data.get("auth"))
        _offer_rules(m)
        return m
    m["replyTo"] = _hex32(_need(data, "replyTo"), "replyTo")
    if typ == "ravenport.accept":
        m["dealSig"] = _sig(_need(data, "dealSig"), "dealSig")
        m["auth"] = _auth(data.get("auth"))
    elif typ == "ravenport.decline":
        r = data.get("reason")
        m["reason"] = r if isinstance(r, str) else None
    else:
        m["orderId"] = _uint256(_need(data, "orderId"), "orderId")
        m["txHash"] = _hex32(_need(data, "txHash"), "txHash")
    return m


def _offer_rules(m: dict) -> None:
    """The MUST rules of negotiation §3.2 that need no chain access."""
    t, kind = m["terms"], m["listing"]["kind"]
    ca, ka = t["clientAgent"], t["contractorAgent"]
    if kind == KIND_SERVICE and ka is None:
        raise Bad("a service offer must name contractorAgent (negotiation §3.2)")
    if kind == KIND_DEMAND and ca is None:
        raise Bad("a demand offer must name clientAgent (negotiation §3.2)")
    if ca is not None and ca == ka:
        raise Bad("clientAgent and contractorAgent are the same agent (negotiation §3.2)")
    for a in (ca, ka):
        if a is not None and registry_chain(a) != t["nespChainId"]:
            raise Bad("an agent's registry is not on the NESP's chain (negotiation §3.2)")
    if m["from"] not in (ca, ka):
        raise Bad("from is neither agent named in terms")


def sender_side(m: dict) -> str:
    """Which side of the terms sent this offer, read from `from` (negotiation §3.1)."""
    t = m["terms"]
    if m["from"] is None:
        # exactly one side is agentless, since the listing owner's agent is always named
        return "client" if t["clientAgent"] is None else "contractor"
    return "client" if m["from"] == t["clientAgent"] else "contractor"


# ---------- building messages

def build_offer(*, frm, listing, terms, expires_at, deal_key, reply_to=None, task_hash=None, auth=None,
                msg_id=None) -> dict:
    """negotiation §3.2. `terms` and `listing` are normalized; `auth` is a callable (offer) -> auth JSON."""
    msg = {
        "type": "ravenport.offer", "id": msg_id or rand32(), "from": agent_json(frm),
        "listing": dict(listing),
        "terms": {
            "nesp": f"eip155:{terms['nespChainId']}:{checksum(terms['nesp'])}",
            "token": checksum(terms["token"]), "price": str(terms["price"]),
            "dueSec": terms["dueSec"], "revSec": terms["revSec"], "disSec": terms["disSec"],
            "client": checksum(terms["client"]), "contractor": checksum(terms["contractor"]),
            "clientAgent": agent_json(terms["clientAgent"]), "contractorAgent": agent_json(terms["contractorAgent"]),
        },
        "expiresAt": expires_at,
    }
    if reply_to:
        msg["replyTo"] = reply_to
    if task_hash:
        msg["taskHash"] = task_hash
    norm = parse({**msg, "dealSig": "0x00"})
    msg["dealSig"] = sign("RavenportDeal", SHORT_DOMAIN, deal_values(norm), deal_key)
    if auth:
        msg["auth"] = auth(norm)
    return msg
