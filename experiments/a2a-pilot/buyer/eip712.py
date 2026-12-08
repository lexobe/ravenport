"""EIP-712 hashing for the three Ravenport structs signed off chain, and ECDSA signing / recovery.

Domain { name: "Ravenport", version: "1" } (SPEC §3, negotiation §4): no chainId, no verifyingContract.
Written from EIP-712 itself; tests/test_eip712.py checks it against eth_account's typed-data encoder.
"""

from eth_abi import encode
from eth_keys import keys
from eth_utils import keccak

from .model import ZERO32, Offer

DEAL_FIELDS = [
    ("offerId", "bytes32"), ("listingKind", "uint8"), ("listingUri", "string"), ("listingHash", "bytes32"),
    ("chainId", "uint256"), ("nesp", "address"), ("tokenAddr", "address"), ("price", "uint256"),
    ("dueSec", "uint48"), ("revSec", "uint48"), ("disSec", "uint48"), ("client", "address"),
    ("contractor", "address"), ("clientAgentRegistry", "string"), ("clientAgentId", "uint256"),
    ("contractorAgentRegistry", "string"), ("contractorAgentId", "uint256"), ("taskHash", "bytes32"),
    ("expiresAt", "uint64"),
]
DECLINE_FIELDS = [("replyTo", "bytes32"), ("replyType", "uint8")]
DECLINES_OFFER, DECLINES_ACCEPT = 0, 1
LISTING_FIELDS = [("kind", "uint8"), ("agentRegistry", "string"), ("agentId", "uint256"), ("uri", "string"),
                  ("contentHash", "bytes32")]
DOMAIN_FIELDS = [("name", "string"), ("version", "string")]
SECP256K1_HALF_N = 0x7FFFFFFFFFFFFFFFFFFFFFFFFFFFFFFF5D576E7357A4501DDFE92F46681B20A0


def type_string(name: str, fields: list[tuple[str, str]]) -> str:
    return f"{name}(" + ",".join(f"{t} {n}" for n, t in fields) + ")"


def _word(kind: str, value) -> bytes:
    if kind == "string":
        return keccak(value.encode("utf-8"))
    if kind == "bytes32":
        raw = bytes.fromhex(value[2:]) if isinstance(value, str) else value
        if len(raw) != 32:
            raise ValueError("bytes32 value is not 32 bytes")
        return raw
    return encode([kind], [value])


def struct_hash(name: str, fields: list[tuple[str, str]], values: dict) -> bytes:
    body = keccak(type_string(name, fields).encode()) + b"".join(_word(t, values[n]) for n, t in fields)
    return keccak(body)


DOMAIN_HASH = struct_hash("EIP712Domain", DOMAIN_FIELDS, {"name": "Ravenport", "version": "1"})


def digest(name: str, fields: list[tuple[str, str]], values: dict) -> bytes:
    return keccak(b"\x19\x01" + DOMAIN_HASH + struct_hash(name, fields, values))


def deal_values(o: Offer) -> dict:
    """negotiation §4: fields taken from the offer; a side without an agent signs "" and 0."""
    t = o.terms
    ca, ka = t.client_agent, t.contractor_agent
    return {
        "offerId": o.id, "listingKind": o.listing.kind, "listingUri": o.listing.uri,
        "listingHash": o.listing.content_hash, "chainId": t.chain_id, "nesp": t.nesp, "tokenAddr": t.token,
        "price": t.price, "dueSec": t.due, "revSec": t.rev, "disSec": t.dis, "client": t.client,
        "contractor": t.contractor, "clientAgentRegistry": ca.canonical if ca else "",
        "clientAgentId": ca.agent_id if ca else 0, "contractorAgentRegistry": ka.canonical if ka else "",
        "contractorAgentId": ka.agent_id if ka else 0, "taskHash": o.task_hash or ZERO32, "expiresAt": o.expires_at,
    }


def deal_digest(o: Offer) -> bytes:
    return digest("RavenportDeal", DEAL_FIELDS, deal_values(o))


def decline_digest(reply_to: str, reply_type: int) -> bytes:
    """negotiation §4: replyType is 0 for a declined offer, 1 for a declined accept, from the party's own record."""
    return digest("RavenportDecline", DECLINE_FIELDS, {"replyTo": reply_to, "replyType": reply_type})


def listing_digest(kind: int, agent_registry: str, agent_id: int, uri: str, content_hash: str) -> bytes:
    return digest("RavenportListing", LISTING_FIELDS, {"kind": kind, "agentRegistry": agent_registry,
                                                       "agentId": agent_id, "uri": uri, "contentHash": content_hash})


def sign(digest_: bytes, key: str) -> str:
    """65-byte r||s||v, v in {27, 28}; eth_keys produces low-s signatures."""
    sig = keys.PrivateKey(bytes.fromhex(key.removeprefix("0x"))).sign_msg_hash(digest_)
    return "0x" + (sig.r.to_bytes(32, "big") + sig.s.to_bytes(32, "big") + bytes([sig.v + 27])).hex()


def ecdsa_signer(digest_: bytes, sig_hex: str) -> str | None:
    """SPEC §2.3's ECDSA rule: 65 bytes r||s||v, v 27 or 28, s at most half the order. The recovered address or None."""
    raw = bytes.fromhex(sig_hex[2:])
    if len(raw) != 65 or raw[64] not in (27, 28):
        return None
    r, s = int.from_bytes(raw[:32], "big"), int.from_bytes(raw[32:64], "big")
    if s > SECP256K1_HALF_N or r == 0 or s == 0:
        return None
    try:
        pub = keys.Signature(vrs=(raw[64] - 27, r, s)).recover_public_key_from_msg_hash(digest_)
    except Exception:
        return None
    return pub.to_checksum_address().lower()


def key_address(key: str) -> str:
    return keys.PrivateKey(bytes.fromhex(key.removeprefix("0x"))).public_key.to_checksum_address().lower()
