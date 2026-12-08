"""Hand-rolled keccak, EIP-712 digests and secp256k1 signatures.

Structs are copied from SPEC §2.2 (AgentOrderAuth), SPEC §3 (RavenportListing) and negotiation §4
(RavenportDeal). Hex values inside the buyer are lowercase 0x strings.
"""

from Crypto.Hash import keccak as _keccak
from eth_abi import encode
from eth_keys import keys

HALF_N = 0x7FFFFFFFFFFFFFFFFFFFFFFFFFFFFFFF5D576E7357A4501DDFE92F46681B20A0
ZERO_ADDR = "0x" + "00" * 20
ZERO32 = "0x" + "00" * 32

AUTH = ("AgentOrderAuth", [
    ("uint8", "role"), ("address", "identityRegistry"), ("uint256", "agentId"), ("address", "nesp"),
    ("address", "client"), ("address", "contractor"), ("address", "tokenAddr"), ("uint48", "dueSec"),
    ("uint48", "revSec"), ("uint48", "disSec"), ("uint8", "listingKind"), ("string", "listingUri"),
    ("bytes32", "listingHash"), ("bytes32", "nonce"),
])
LISTING = ("RavenportListing", [
    ("uint8", "kind"), ("string", "agentRegistry"), ("uint256", "agentId"), ("string", "uri"),
    ("bytes32", "contentHash"),
])
DEAL = ("RavenportDeal", [
    ("bytes32", "offerId"), ("uint8", "listingKind"), ("string", "listingUri"), ("bytes32", "listingHash"),
    ("uint256", "chainId"), ("address", "nesp"), ("address", "tokenAddr"), ("uint256", "price"),
    ("uint48", "dueSec"), ("uint48", "revSec"), ("uint48", "disSec"), ("address", "client"),
    ("address", "contractor"), ("string", "clientAgentRegistry"), ("uint256", "clientAgentId"),
    ("string", "contractorAgentRegistry"), ("uint256", "contractorAgentId"), ("bytes32", "taskHash"),
    ("uint64", "expiresAt"),
])
_NAME_VERSION = [("string", "name"), ("string", "version")]
_FULL_DOMAIN = _NAME_VERSION + [("uint256", "chainId"), ("address", "verifyingContract")]


def keccak(data: bytes) -> bytes:
    return _keccak.new(digest_bits=256, data=data).digest()


def hexbytes(h: str) -> bytes:
    return bytes.fromhex(h.removeprefix("0x"))


def checksum(addr: str) -> str:
    """EIP-55 form of an address."""
    low = addr.lower().removeprefix("0x")
    h = keccak(low.encode()).hex()
    return "0x" + "".join(c.upper() if int(h[i], 16) >= 8 else c for i, c in enumerate(low))


def address_of(key: str) -> str:
    return keys.PrivateKey(hexbytes(key)).public_key.to_address()


def type_string(struct) -> str:
    name, fields = struct
    return name + "(" + ",".join(f"{t} {n}" for t, n in fields) + ")"


def hash_struct(struct, values: dict) -> bytes:
    types, vals = ["bytes32"], [keccak(type_string(struct).encode())]
    for t, n in struct[1]:
        v = values[n]
        if t == "string":
            types.append("bytes32")
            vals.append(keccak(v.encode()))
        elif t == "bytes32":
            types.append("bytes32")
            vals.append(hexbytes(v) if isinstance(v, str) else v)
        else:
            types.append(t)
            vals.append(v)
    return keccak(encode(types, vals))


def domain_separator(chain_id: int | None = None, verifying_contract: str | None = None) -> bytes:
    """No arguments: the listing/deal domain (SPEC §3). With both: the AgentOrderAuth domain (SPEC §2.2)."""
    if chain_id is None:
        return hash_struct(("EIP712Domain", _NAME_VERSION), {"name": "Ravenport", "version": "1"})
    return hash_struct(("EIP712Domain", _FULL_DOMAIN), {
        "name": "Ravenport", "version": "1", "chainId": chain_id, "verifyingContract": verifying_contract})


def typed_digest(domain: bytes, struct, values: dict) -> bytes:
    return keccak(b"\x19\x01" + domain + hash_struct(struct, values))


def sign(digest: bytes, key: str) -> str:
    """65-byte r‖s‖v with v in {27, 28}; eth_keys already returns the low-s form."""
    sig = keys.PrivateKey(hexbytes(key)).sign_msg_hash(digest)
    assert sig.s <= HALF_N
    return "0x" + sig.r.to_bytes(32).hex() + sig.s.to_bytes(32).hex() + bytes([sig.v + 27]).hex()


def ecdsa_signer(digest: bytes, signature: str) -> str | None:
    """The ECDSA branch of SPEC §2.3. Returns the lowercase signer, or None when the form is not allowed."""
    try:
        b = hexbytes(signature)
    except ValueError:
        return None
    if len(b) != 65:
        return None
    r, s, v = int.from_bytes(b[:32]), int.from_bytes(b[32:64]), b[64]
    if v not in (27, 28) or s > HALF_N:
        return None
    try:
        return keys.Signature(vrs=(v - 27, r, s)).recover_public_key_from_msg_hash(digest).to_address()
    except Exception:
        return None
