"""What a party with an agent serves: its 8004 registration file (SPEC §3), an A2A 0.3.0 Agent Card and its listing
documents (SPEC §4.1), each listing entered in the registration file with the owner's RavenportListing signature.

Every document is built from ENV alone, so a restart serves the same bytes and the same contentHash.
"""

import json
from dataclasses import dataclass

from .codec import EXTENSION_URI, KIND_DEMAND, KIND_SERVICE, AgentRef, ListingRef, NespRef, checksum, hx, keccak
from .eip712 import address_of, listing_digest, sign

REGISTRATION_TYPE = "https://eips.ethereum.org/EIPS/eip-8004#registration-v1"
CARD_PATH = "/.well-known/agent-card.json"
A2A_PATH = "/a2a"


@dataclass(frozen=True)
class MyListing:
    name: str
    ref: ListingRef
    price: int
    nesp: NespRef
    token: str
    due: int
    rev: int
    dis: int
    body: bytes


def listing_body(agent: AgentRef, name: str, description: str, price: int, nesp: NespRef, token: str,
                 windows: tuple[int, int, int], expires_at: int | None = None) -> bytes:
    """SPEC §4.1: registrations back to the agent (registry written EIP-55, as 8004 does), price as an integer
    string, settlement.nesp canonical, token lowercase, windows and expiresAt as JSON integers."""
    doc = {
        "registrations": [{"agentRegistry": f"eip155:{agent.chain_id}:{checksum(agent.registry)}",
                           "agentId": agent.agent_id}],
        "name": name,
        "description": description,
        "inputs": {"type": "object", "properties": {"task": {"type": "string"}}, "required": ["task"]},
        "outputs": {"type": "object", "properties": {"result": {"type": "string"}}, "required": ["result"]},
        "price": str(price),
        "settlement": {"nesp": str(nesp), "token": token.lower(), "dueSec": windows[0], "revSec": windows[1],
                       "disSec": windows[2]},
    }
    if expires_at is not None:
        doc["expiresAt"] = expires_at
    return (json.dumps(doc, indent=2) + "\n").encode()


def make_listing(base_url: str, agent: AgentRef, kind: int, name: str, description: str, price: int, nesp: NespRef,
                 token: str, windows: tuple[int, int, int], expires_at: int | None = None) -> MyListing:
    body = listing_body(agent, name, description, price, nesp, token, windows, expires_at)
    ref = ListingRef(kind, f"{base_url}/listings/{name}.json", hx(keccak(body)))
    return MyListing(name, ref, price, nesp, token.lower(), *windows, body)


def seller_listings(env: dict, agent: AgentRef) -> list[MyListing]:
    """The fixed service listings of control-api.md."""
    nesp = NespRef(env["chainId"], env["contracts"]["nesp"].lower())
    eth, base, long = "0x" + "00" * 20, env["parties"]["seller"]["baseUrl"], 140737488355328
    rows = [("svc-eth", 10**15, eth, (3600, 3600, 600), "A small job paid in ETH."),
            ("svc-erc20", 5 * 10**18, env["contracts"]["token"], (0, 0, 0),
             "A job paid in the pilot ERC-20. Its windows are 0, and negotiated windows must be greater than 0, "
             "so no deal can match it."),
            ("svc-erc20-timed", 5 * 10**18, env["contracts"]["token"], (7200, 7200, 1200), "A job paid in the pilot ERC-20."),
            ("svc-long", 10**15, eth, (long, long, long), "A job with very long windows.")]
    return [make_listing(base, agent, KIND_SERVICE, n, d, p, nesp, t, w) for n, p, t, w, d in rows]


def registration_body(base_url: str, agent: AgentRef, owner_key: str, name: str, listings: list[MyListing]) -> bytes:
    owner = checksum(address_of(owner_key))

    def entry(lst: MyListing) -> dict:
        sig = sign(listing_digest(lst.ref.kind, agent, lst.ref.uri, lst.ref.content_hash), owner_key)
        return {"name": "Ravenport", "endpoint": lst.ref.uri, "version": "1", "contentHash": lst.ref.content_hash,
                "signer": owner, "signature": hx(sig)}

    doc = {
        "type": REGISTRATION_TYPE,
        "name": name,
        "description": f"{name}: Ravenport two-step pilot party",
        "image": "",
        "services": [{"name": "A2A", "endpoint": base_url + CARD_PATH, "version": "0.3.0"}]
                    + [entry(x) for x in listings if x.ref.kind == KIND_SERVICE],
        "active": True,
        "registrations": [{"agentId": agent.agent_id,
                           "agentRegistry": f"eip155:{agent.chain_id}:{checksum(agent.registry)}"}],
    }
    demands = [entry(x) for x in listings if x.ref.kind == KIND_DEMAND]
    if demands:
        doc["demands"] = demands
    return (json.dumps(doc, indent=2) + "\n").encode()


def agent_card(base_url: str, name: str, listings: list[MyListing]) -> bytes:
    card = {
        "protocolVersion": "0.3.0",
        "name": name,
        "description": f"{name}: negotiates Ravenport offers (specs/spec-negotiation.md) over A2A",
        "url": base_url + A2A_PATH,
        "preferredTransport": "JSONRPC",
        "version": "1.0.0",
        "capabilities": {"streaming": False, "pushNotifications": False,
                         "extensions": [{"uri": EXTENSION_URI, "required": False,
                                         "description": "Ravenport negotiation messages in DataParts"}]},
        "defaultInputModes": ["application/json", "text/plain"],
        "defaultOutputModes": ["application/json", "text/plain"],
        "skills": [{"id": x.name, "name": x.name, "description": f"Ravenport listing {x.ref.uri}", "tags": ["ravenport"]}
                   for x in listings],
    }
    return (json.dumps(card, indent=2) + "\n").encode()


def site(base_url: str, agent: AgentRef, owner_key: str, name: str, listings: list[MyListing]) -> dict[str, bytes]:
    """path -> bytes for every document the party serves."""
    files = {"/registration.json": registration_body(base_url, agent, owner_key, name, listings),
             CARD_PATH: agent_card(base_url, name, listings)}
    for x in listings:
        files[x.ref.uri.removeprefix(base_url)] = x.body
    return files
