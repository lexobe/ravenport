"""EIP-712 digests of RavenportListing (SPEC §3), RavenportDeal and RavenportDecline (negotiation §4), and the
ECDSA half of SPEC §2.3. Written from the spec; tests/test_eip712.py checks it against eth_account."""

from eth_abi import encode
from eth_keys import keys

from .codec import ZERO32, AgentRef, ListingRef, Offer, keccak, unhex

DOMAIN_TYPE = "EIP712Domain(string name,string version)"
LISTING_TYPE = "RavenportListing(uint8 kind,string agentRegistry,uint256 agentId,string uri,bytes32 contentHash)"
DEAL_TYPE = ("RavenportDeal(bytes32 offerId,uint8 listingKind,string listingUri,bytes32 listingHash,uint256 chainId,"
             "address nesp,address tokenAddr,uint256 price,uint48 dueSec,uint48 revSec,uint48 disSec,address client,"
             "address contractor,string clientAgentRegistry,uint256 clientAgentId,string contractorAgentRegistry,"
             "uint256 contractorAgentId,bytes32 taskHash,uint64 expiresAt)")
DECLINE_TYPE = "RavenportDecline(bytes32 replyTo,uint8 replyType)"
REPLY_TO_OFFER, REPLY_TO_ACCEPT = 0, 1

RAVENPORT_DOMAIN_HASH = keccak(encode(["bytes32", "bytes32", "bytes32"],
                                 [keccak(DOMAIN_TYPE.encode()), keccak(b"Ravenport"), keccak(b"1")]))
SECP256K1_N = 0xFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFEBAAEDCE6AF48A03BBFD25E8CD0364141
HALF_N = 0x7FFFFFFFFFFFFFFFFFFFFFFFFFFFFFFF5D576E7357A4501DDFE92F46681B20A0


def _digest(struct_hash: bytes) -> bytes:
    return keccak(b"\x19\x01" + RAVENPORT_DOMAIN_HASH + struct_hash)


def listing_digest(kind: int, agent: AgentRef, uri: str, content_hash: str) -> bytes:
    return _digest(keccak(encode(
        ["bytes32", "uint8", "bytes32", "uint256", "bytes32", "bytes32"],
        [keccak(LISTING_TYPE.encode()), kind, keccak(agent.registry_str.encode()), agent.agent_id,
         keccak(uri.encode()), unhex(content_hash)])))


def _agent_fields(a: AgentRef | None) -> tuple[bytes, int]:
    """negotiation §4: a side without an agent signs agentRegistry "" and agentId 0."""
    return (keccak(a.registry_str.encode()), a.agent_id) if a else (keccak(b""), 0)


def deal_digest(offer: Offer) -> bytes:
    t, listing = offer.terms, offer.listing
    client_reg, client_id = _agent_fields(t.client_agent)
    contractor_reg, contractor_id = _agent_fields(t.contractor_agent)
    return _digest(keccak(encode(
        ["bytes32", "bytes32", "uint8", "bytes32", "bytes32", "uint256", "address", "address", "uint256", "uint48",
         "uint48", "uint48", "address", "address", "bytes32", "uint256", "bytes32", "uint256", "bytes32", "uint64"],
        [keccak(DEAL_TYPE.encode()), unhex(offer.id), listing.kind, keccak(listing.uri.encode()),
         unhex(listing.content_hash), t.nesp.chain_id, t.nesp.address, t.token, t.price, t.due, t.rev, t.dis,
         t.client, t.contractor, client_reg, client_id, contractor_reg, contractor_id,
         unhex(offer.task_hash or ZERO32), offer.expires_at])))


def decline_digest(reply_to: str, reply_type: int) -> bytes:
    """negotiation §4: replyType is not in the message; each side takes it from its own record of replyTo."""
    return _digest(keccak(encode(["bytes32", "bytes32", "uint8"],
                                 [keccak(DECLINE_TYPE.encode()), unhex(reply_to), reply_type])))


def sign(digest: bytes, key: str) -> bytes:
    """65-byte r||s||v, v in {27, 28}; eth_keys signs with low s."""
    sig = keys.PrivateKey(unhex(key)).sign_msg_hash(digest)
    return sig.r.to_bytes(32, "big") + sig.s.to_bytes(32, "big") + bytes([sig.v + 27])


def address_of(key: str) -> str:
    return keys.PrivateKey(unhex(key)).public_key.to_checksum_address().lower()


def ecrecover(digest: bytes, sig: bytes) -> str | None:
    """SPEC §2.3 ECDSA rule: 65 bytes r||s||v, v in {27, 28}, s <= n/2. The recovered address, or None."""
    if len(sig) != 65 or sig[64] not in (27, 28):
        return None
    r, s = int.from_bytes(sig[:32], "big"), int.from_bytes(sig[32:64], "big")
    if not (0 < r < SECP256K1_N) or not (0 < s <= HALF_N):
        return None
    try:
        pub = keys.Signature(vrs=(sig[64] - 27, r, s)).recover_public_key_from_msg_hash(digest)
    except Exception:
        return None
    return pub.to_checksum_address().lower()
