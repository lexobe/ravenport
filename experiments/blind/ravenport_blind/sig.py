"""Signature checks: ECDSA for code-less signers, ERC-1271 for signers with code (SPEC §2.2, §3; negotiation §4)."""

from eth_keys import keys
from eth_keys.exceptions import BadSignature, ValidationError

SECP256K1_N = 0xFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFEBAAEDCE6AF48A03BBFD25E8CD0364141


def address_of(private_key: bytes) -> str:
    return keys.PrivateKey(private_key).public_key.to_address().lower()


def sign(private_key: bytes, digest: bytes) -> bytes:
    """65-byte r||s||v with v in {27, 28} and low s."""
    s = keys.PrivateKey(private_key).sign_msg_hash(digest)
    r, sv, v = s.r, s.s, s.v
    if sv > SECP256K1_N // 2:
        sv, v = SECP256K1_N - sv, v ^ 1
    return r.to_bytes(32, "big") + sv.to_bytes(32, "big") + bytes([v + 27])


def ecdsa_recover(digest: bytes, signature: bytes) -> str | None:
    """Rules of OpenZeppelin 5.x ECDSA.tryRecover: 65 bytes, v in {27, 28}, s in the lower half."""
    if len(signature) != 65:
        return None
    r, s, v = int.from_bytes(signature[:32], "big"), int.from_bytes(signature[32:64], "big"), signature[64]
    if v not in (27, 28) or not 0 < r < SECP256K1_N or not 0 < s <= SECP256K1_N // 2:
        return None
    try:
        pub = keys.Signature(vrs=(v - 27, r, s)).recover_public_key_from_msg_hash(digest)
    except (BadSignature, ValidationError):
        return None
    return pub.to_address().lower()


def is_valid_signature_now(chain, chain_id: int, signer: str, digest: bytes, signature: bytes) -> bool:
    """Dispatch on code, as SPEC §2.2 words it and as OpenZeppelin 5.x SignatureChecker does."""
    if chain.has_code(chain_id, signer):
        return chain.erc1271(chain_id, signer, digest, signature)
    return ecdsa_recover(digest, signature) == signer.lower()
