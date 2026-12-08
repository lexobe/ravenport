"""Publishing and verifying 8004 registration files, A2A cards and listing documents (SPEC §3, §4.1, §6.3).

`Published` builds the bytes a party serves. `verify_listing` is the listing check: the entry sits in the agent's
raw registration file, its RavenportListing signature is the current owner's, the document hashes to the entry's
contentHash and points back at the agent. `a2a_endpoint` finds an agent's message/send URL.
"""

import json
from dataclasses import dataclass

from eth_utils import keccak, to_checksum_address

from . import eip712
from .chain import Rpc
from .model import DEMAND, SERVICE, Agent, FormatError, ListingRef, address, jsonint, split_caip, uint256

REG_TYPE = "https://eips.ethereum.org/EIPS/eip-8004#registration-v1"
NEGOTIATION_EXT = "https://github.com/lexobe/ravenport/blob/main/specs/spec-negotiation.md"
SECTION = {SERVICE: "services", DEMAND: "demands"}


class ListingError(ValueError):
    pass


def dumps(obj) -> bytes:
    return json.dumps(obj, indent=2, sort_keys=False).encode() + b"\n"


def registry_8004(agent: Agent) -> str:
    """registrations[].agentRegistry as 8004 tooling writes it: the registry address EIP-55 checksummed."""
    return f"eip155:{agent.chain_id}:{to_checksum_address(agent.registry)}"


@dataclass(frozen=True)
class ListingSpec:
    name: str
    kind: int
    price: int
    token: str
    due: int
    rev: int
    dis: int
    expires_at: int | None = None


class Published:
    """Everything a party with an agent serves: registration file, agent card, listing documents."""

    def __init__(self, agent: Agent, owner_key: str, base_url: str, nesp: str, title: str, specs: list[ListingSpec]):
        self.agent, self.base_url = agent, base_url
        self.card_path, self.a2a_path = "/.well-known/agent-card.json", "/a2a"
        self.files: dict[str, bytes] = {}
        self.refs: dict[str, ListingRef] = {}
        entries = {"services": [{"name": "A2A", "endpoint": base_url + self.card_path, "version": "0.3.0"}],
                   "demands": []}
        for s in specs:
            path = f"/listings/{s.name}.json"
            doc = {"registrations": [{"agentRegistry": registry_8004(agent), "agentId": agent.agent_id}],
                   "name": s.name, "description": f"{title}: {s.name}",
                   "inputs": {"type": "object"}, "outputs": {"type": "object"}, "price": str(s.price),
                   "settlement": {"nesp": f"eip155:{agent.chain_id}:{nesp.lower()}", "token": s.token.lower(),
                                  "dueSec": s.due, "revSec": s.rev, "disSec": s.dis}}
            if s.expires_at is not None:
                doc["expiresAt"] = s.expires_at
            raw = dumps(doc)
            uri, content_hash = base_url + path, "0x" + keccak(raw).hex()
            self.files[path] = raw
            self.refs[s.name] = ListingRef(s.kind, uri, content_hash)
            sig = eip712.sign(eip712.listing_digest(s.kind, agent.canonical, agent.agent_id, uri, content_hash), owner_key)
            entries[SECTION[s.kind]].append({"name": "Ravenport", "endpoint": uri, "version": "1",
                                             "contentHash": content_hash, "signer": eip712.key_address(owner_key),
                                             "signature": sig})
        self.files["/registration.json"] = dumps({
            "type": REG_TYPE, "name": title, "description": f"{title} (Ravenport pilot)", "image": "",
            "services": entries["services"], "demands": entries["demands"], "active": True,
            "registrations": [{"agentId": agent.agent_id, "agentRegistry": registry_8004(agent)}]})
        self.files[self.card_path] = dumps({
            "protocolVersion": "0.3.0", "name": title, "description": f"{title} (Ravenport pilot)",
            "url": base_url + self.a2a_path, "preferredTransport": "JSONRPC", "version": "1",
            "capabilities": {"extensions": [{"uri": NEGOTIATION_EXT, "required": False}]},
            "defaultInputModes": ["application/json"], "defaultOutputModes": ["application/json"], "skills": []})


@dataclass(frozen=True)
class Listing:
    """A listing that passed verify_listing."""
    agent: Agent
    ref: ListingRef
    price: int
    chain_id: int
    nesp: str
    token: str
    due: int
    rev: int
    dis: int
    expires_at: int | None


def _json(raw: bytes, what: str) -> dict:
    try:
        out = json.loads(raw)
    except ValueError as e:
        raise ListingError(f"{what}: not JSON ({e})") from None
    if not isinstance(out, dict):
        raise ListingError(f"{what}: not a JSON object")
    return out


def registration_file(rpc: Rpc, agent: Agent, fetch) -> dict:
    if agent.chain_id != rpc.chain_id():
        raise ListingError(f"agent {agent.canonical}: its registry is on chain {agent.chain_id}, not reachable here")
    reg = _json(fetch(rpc.token_uri(agent.registry, agent.agent_id)), "registration file")
    if not str(reg.get("type", "")).endswith("#registration-v1"):
        raise ListingError(f"registration file type {reg.get('type')!r} is not …#registration-v1")
    return reg


def verify_listing(rpc: Rpc, official_nesp: str, agent: Agent, uri: str, kind: int, fetch) -> Listing:
    """SPEC §3 listed-ness plus SPEC §6.3 / §7.3 document checks. Raises ListingError with the reason."""
    reg = registration_file(rpc, agent, fetch)
    owner = rpc.owner_of(agent.registry, agent.agent_id)
    candidates = [e for e in reg.get(SECTION[kind]) or [] if isinstance(e, dict) and e.get("name") == "Ravenport"
                  and e.get("endpoint") == uri]
    if not candidates:
        raise ListingError(f"no Ravenport entry for {uri} in the agent's {SECTION[kind]}")
    entry, why = None, "no entry"
    for e in candidates:
        try:
            content_hash = ListingRef.parse({"kind": kind, "uri": uri, "contentHash": e.get("contentHash")}).content_hash
            signer = address(e.get("signer"), "signer")
            sig = e.get("signature")
            if not isinstance(sig, str) or not sig.startswith("0x"):
                raise FormatError("signature: not 0x hex")
        except FormatError as err:
            why = f"entry malformed: {err}"
            continue
        if signer != owner:
            why = f"entry signer {signer} is not the agent's current owner {owner}"
            continue
        d = eip712.listing_digest(kind, agent.canonical, agent.agent_id, uri, content_hash)
        if not rpc.signature_valid(agent.chain_id, signer, d, sig.lower()):
            why = "entry RavenportListing signature does not verify"
            continue
        entry = {"contentHash": content_hash}
        break
    if entry is None:
        raise ListingError(f"listing {uri} is not listed: {why}")
    raw = fetch(uri)
    check_document(raw, ListingRef(kind, uri, entry["contentHash"]), agent)
    doc = _json(raw, "listing document")
    try:
        s = doc["settlement"]
        chain_id, nesp = split_caip(s["nesp"], strict=False)
        listing = Listing(agent, ListingRef(kind, uri, entry["contentHash"]), uint256(doc["price"], "price"), chain_id,
                          nesp, address(s["token"], "settlement.token"), jsonint(s["dueSec"], 48, "dueSec"),
                          jsonint(s["revSec"], 48, "revSec"), jsonint(s["disSec"], 48, "disSec"),
                          None if doc.get("expiresAt") is None else jsonint(doc["expiresAt"], 64, "expiresAt"))
        for k in ("name", "description", "inputs", "outputs"):
            if k not in doc:
                raise FormatError(f"{k}: missing")
    except (KeyError, TypeError, FormatError) as err:
        raise ListingError(f"document at {uri} lacks a required field: {err}") from None
    if (listing.chain_id, listing.nesp) != (rpc.chain_id(), official_nesp.lower()):
        raise ListingError(f"listing settles on {s['nesp']}, not on the NESP the official Ravenport proxy supports")
    return listing


def check_document(raw: bytes, ref: ListingRef, agent: Agent) -> None:
    """SPEC §6.3, buyer before creating: the document hashes to contentHash and belongs to the expected agent."""
    if "0x" + keccak(raw).hex() != ref.content_hash:
        raise ListingError(f"document at {ref.uri} no longer hashes to the deal's contentHash {ref.content_hash}")
    doc = _json(raw, "listing document")
    try:
        backrefs = [Agent.from_registration(r) for r in doc.get("registrations") or [] if isinstance(r, dict)]
    except FormatError as err:
        raise ListingError(f"document registrations malformed: {err}") from None
    if agent not in backrefs:
        raise ListingError(f"document at {ref.uri} does not point back at {agent.canonical} agent {agent.agent_id}")


def a2a_endpoint(rpc: Rpc, agent: Agent, fetch) -> str:
    """The message/send URL from the agent's A2A Agent Card, found through its registration file."""
    reg = registration_file(rpc, agent, fetch)
    cards = [e.get("endpoint") for e in reg.get("services") or [] if isinstance(e, dict) and e.get("name") == "A2A"]
    if not cards:
        raise ListingError(f"agent {agent.canonical} {agent.agent_id} lists no A2A endpoint")
    url = _json(fetch(cards[0]), "agent card").get("url")
    if not isinstance(url, str):
        raise ListingError("agent card has no url")
    return url
