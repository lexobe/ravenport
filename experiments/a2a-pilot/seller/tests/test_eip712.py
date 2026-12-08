"""Our EIP-712 code against eth_account's independent typed-data encoder, and the ECDSA rules of SPEC §2.3."""

import os

from eth_account import Account
from eth_account.messages import encode_typed_data
from eth_utils import keccak as eth_keccak

from seller import eip712
from seller.codec import ZERO32, AgentRef, ListingRef, NespRef, Offer, Terms, hx, keccak, parse_message, unhex

KEY = "0x59c6995e998f97a5a0044966f0945389dc9e86dae88c7a8412f4603b6b78690d"
DOMAIN = {"name": "Ravenport", "version": "1"}
DOMAIN_FIELDS = [{"name": "name", "type": "string"}, {"name": "version", "type": "string"}]


def _fields(type_string: str) -> list[dict]:
    inner = type_string[type_string.index("(") + 1:-1]
    return [{"type": p.split(" ")[0], "name": p.split(" ")[1]} for p in inner.split(",")]


def _eth_digest(primary: str, type_string: str, message: dict) -> bytes:
    signable = encode_typed_data(full_message={
        "types": {"EIP712Domain": DOMAIN_FIELDS, primary: _fields(type_string)},
        "primaryType": primary, "domain": DOMAIN, "message": message})
    return eth_keccak(b"\x19" + signable.version + signable.header + signable.body)


def _offer(client_agent=True, task=False) -> Offer:
    reg = "0x5fbdb2315678afecb367f032d93f642f64180aa3"
    return Offer(
        id=hx(os.urandom(32)), reply_to=None, sender=AgentRef(31337, reg, 0) if client_agent else None,
        listing=ListingRef(0, "http://127.0.0.1:1234/listings/svc-eth.json", hx(os.urandom(32))),
        terms=Terms(NespRef(31337, "0xe7f1725e7734ce288f8367e1bb143e90bb3f0512"), "0x" + "00" * 20, 10**15,
                    3600, 3600, 600, "0x90f79bf6eb2c4f870365e785982e1f101e93b906",
                    "0x3c44cdddb6a900fa2b585dd299e03d12fa4293bc",
                    AgentRef(31337, reg, 0) if client_agent else None, AgentRef(31337, reg, 1)),
        task_hash=hx(os.urandom(32)) if task else None, expires_at=1796719653 + 60, deal_sig=b"")


def test_deal_digest_matches_eth_account():
    for client_agent in (True, False):
        for task in (True, False):
            o = _offer(client_agent, task)
            t = o.terms
            msg = {
                "offerId": unhex(o.id), "listingKind": o.listing.kind, "listingUri": o.listing.uri,
                "listingHash": unhex(o.listing.content_hash), "chainId": t.nesp.chain_id, "nesp": t.nesp.address,
                "tokenAddr": t.token, "price": t.price, "dueSec": t.due, "revSec": t.rev, "disSec": t.dis,
                "client": t.client, "contractor": t.contractor,
                "clientAgentRegistry": t.client_agent.registry_str if t.client_agent else "",
                "clientAgentId": t.client_agent.agent_id if t.client_agent else 0,
                "contractorAgentRegistry": t.contractor_agent.registry_str, "contractorAgentId": 1,
                "taskHash": unhex(o.task_hash or ZERO32), "expiresAt": o.expires_at}
            assert eip712.deal_digest(o) == _eth_digest("RavenportDeal", eip712.DEAL_TYPE, msg)


def test_decline_and_listing_digests_match_eth_account():
    rid = hx(os.urandom(32))
    for reply_type in (eip712.REPLY_TO_OFFER, eip712.REPLY_TO_ACCEPT):
        assert eip712.decline_digest(rid, reply_type) == _eth_digest(
            "RavenportDecline", eip712.DECLINE_TYPE, {"replyTo": unhex(rid), "replyType": reply_type})
    # f7a2acf: a decline signed for an accept does not verify as a decline of an offer with the same id
    assert eip712.decline_digest(rid, eip712.REPLY_TO_OFFER) != eip712.decline_digest(rid, eip712.REPLY_TO_ACCEPT)
    agent, h = AgentRef(31337, "0x5fbdb2315678afecb367f032d93f642f64180aa3", 1), hx(os.urandom(32))
    want = _eth_digest("RavenportListing", eip712.LISTING_TYPE, {
        "kind": 0, "agentRegistry": agent.registry_str, "agentId": 1, "uri": "http://x/l.json", "contentHash": unhex(h)})
    assert eip712.listing_digest(0, agent, "http://x/l.json", h) == want


def test_sign_recovers_and_rejects_high_s_and_bad_v():
    d = keccak(b"x")
    sig = eip712.sign(d, KEY)
    me = Account.from_key(KEY).address.lower()
    assert eip712.ecrecover(d, sig) == me
    assert Account._recover_hash(d, signature=sig).lower() == me
    s = int.from_bytes(sig[32:64], "big")
    high = sig[:32] + (eip712.SECP256K1_N - s).to_bytes(32, "big") + bytes([55 - sig[64]])
    assert Account._recover_hash(d, signature=high).lower() == me  # the malleable twin is a real signature
    assert eip712.ecrecover(d, high) is None                       # but SPEC §2.3 rejects it
    assert eip712.ecrecover(d, sig[:64] + bytes([sig[64] - 27])) is None
    assert eip712.ecrecover(d, sig[:64]) is None


def test_json_round_trip_keeps_the_digest():
    o = _offer()
    again = parse_message(o.json())
    assert again == o and eip712.deal_digest(again) == eip712.deal_digest(o)
