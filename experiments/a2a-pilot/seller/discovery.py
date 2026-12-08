"""Find and verify a counterparty's listings and A2A endpoint from its 8004 identity alone.

SPEC §3 (listed = an entry in the raw registration file with a valid owner signature), §4.1 (document shape,
contentHash = keccak256 of the raw bytes, registrations pointing back) and §6.3 (verify before creating an order).
"""

import json
from dataclasses import dataclass

import transport

from .chain import Chain
from .codec import (KIND_DEMAND, UINT48_MAX, UINT64_MAX, AgentRef, FormatError, ListingRef, NespRef, hx, keccak,
                    p_addr, p_agent_loose, p_bytes, p_caip, p_hex, p_int, p_uint_str)
from .eip712 import listing_digest

REGISTRATION_TYPE = "https://eips.ethereum.org/EIPS/eip-8004#registration-v1"


class DiscoveryError(Exception):
    pass


@dataclass(frozen=True)
class Listing:
    """A counterparty listing that passed every check."""
    agent: AgentRef
    ref: ListingRef
    price: int
    nesp: NespRef
    token: str
    due: int
    rev: int
    dis: int
    expires_at: int | None


def _get_json(url: str, sender: str) -> tuple[bytes, object]:
    status, raw = transport.request("GET", url, sender=sender)
    if status != 200:
        raise DiscoveryError(f"GET {url}: HTTP {status}")
    try:
        return raw, json.loads(raw)
    except ValueError:
        raise DiscoveryError(f"GET {url}: not JSON") from None


def registration(chain: Chain, agent: AgentRef, sender: str) -> dict:
    if agent.chain_id != chain.chain_id:
        raise DiscoveryError(f"agent registry is on chain {agent.chain_id}; this party reads chain {chain.chain_id}")
    uri = chain.token_uri(agent)
    _, doc = _get_json(uri, sender)
    if not isinstance(doc, dict) or doc.get("type") != REGISTRATION_TYPE:
        raise DiscoveryError(f"{uri}: not an 8004 registration-v1 file")
    return doc


def endpoint(chain: Chain, agent: AgentRef, sender: str) -> str:
    """The `url` of the Agent Card named by the registration file's A2A service entry."""
    reg = registration(chain, agent, sender)
    for e in reg.get("services") or []:
        if isinstance(e, dict) and e.get("name") == "A2A" and isinstance(e.get("endpoint"), str):
            _, card = _get_json(e["endpoint"], sender)
            if isinstance(card, dict) and isinstance(card.get("url"), str):
                return card["url"]
    raise DiscoveryError(f"agent {agent.registry_str}/{agent.agent_id} publishes no A2A endpoint")


def _verify_entry(chain: Chain, agent: AgentRef, kind: int, entry: dict, owner: str, sender: str) -> Listing:
    uri = entry.get("endpoint")
    if not isinstance(uri, str):
        raise DiscoveryError("entry without endpoint")
    content_hash = p_hex(entry.get("contentHash"), 32, "contentHash")
    signer = p_addr(entry.get("signer"), "signer")
    if signer != owner:
        raise DiscoveryError(f"{uri}: signer {signer} is not the agent's current owner {owner}")
    if not chain.signature_valid(signer, listing_digest(kind, agent, uri, content_hash), p_bytes(entry.get("signature"), "signature")):
        raise DiscoveryError(f"{uri}: RavenportListing signature does not verify")
    raw, doc = _get_json(uri, sender)
    if hx(keccak(raw)) != content_hash:
        raise DiscoveryError(f"{uri}: keccak256 of the document is {hx(keccak(raw))}, entry says {content_hash}")
    if not isinstance(doc, dict) or not isinstance(doc.get("registrations"), list):
        raise DiscoveryError(f"{uri}: no registrations")
    if agent not in [p_agent_loose(r, "registrations[]") for r in doc["registrations"]]:
        raise DiscoveryError(f"{uri}: registrations do not point back to the agent")
    s = doc.get("settlement")
    if not isinstance(s, dict):
        raise DiscoveryError(f"{uri}: no settlement")
    chain_id, nesp = p_caip(s.get("nesp"), "settlement.nesp")
    exp = doc.get("expiresAt")
    return Listing(agent, ListingRef(kind, uri, content_hash), p_uint_str(doc.get("price"), "price"),
                   NespRef(chain_id, nesp), p_addr(s.get("token"), "settlement.token"),
                   p_int(s.get("dueSec"), "dueSec", UINT48_MAX), p_int(s.get("revSec"), "revSec", UINT48_MAX),
                   p_int(s.get("disSec"), "disSec", UINT48_MAX), None if exp is None else p_int(exp, "expiresAt", UINT64_MAX))


def listings(chain: Chain, agent: AgentRef, kind: int, sender: str) -> tuple[list[Listing], list[str]]:
    """Every verified listing of that kind, and why each other entry failed."""
    reg = registration(chain, agent, sender)
    owner = chain.owner_of(agent)
    if owner is None:
        raise DiscoveryError("agent has no owner")
    entries = reg.get("demands" if kind == KIND_DEMAND else "services") or []
    good, bad = [], []
    for e in entries:
        if not isinstance(e, dict) or e.get("name") != "Ravenport":
            continue
        try:
            good.append(_verify_entry(chain, agent, kind, e, owner, sender))
        except (DiscoveryError, FormatError) as err:
            bad.append(str(err))
    return good, bad
