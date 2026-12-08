"""The buyer's own EIP-712 code against eth_account's independent typed-data encoder."""

import os

from eth_account import Account
from eth_account.messages import _hash_eip191_message, encode_typed_data

from buyer import eip712
from buyer.model import Agent, ListingRef, Offer, Terms, parse_message

KEY = "0x7c852118294e51e653712a81e05800f419141751be58f605c371e15141b007a6"
DOMAIN = {"name": "Ravenport", "version": "1"}
DOMAIN_TYPE = [{"name": "name", "type": "string"}, {"name": "version", "type": "string"}]


def reference(primary: str, fields, message: dict) -> bytes:
    types = {"EIP712Domain": DOMAIN_TYPE, primary: [{"name": n, "type": t} for n, t in fields]}
    signable = encode_typed_data(full_message={"types": types, "primaryType": primary, "domain": DOMAIN,
                                               "message": message})
    return _hash_eip191_message(signable)


def sample_offer(client_agent: bool, task_hash: bool) -> Offer:
    reg = "0x5fbdb2315678afecb367f032d93f642f64180aa3"
    return Offer(
        id="0x" + os.urandom(32).hex(), sender=None, reply_to=None,
        listing=ListingRef(0, "http://127.0.0.1:1/listings/svc-eth.json", "0x" + os.urandom(32).hex()),
        terms=Terms(31337, "0xe7f1725e7734ce288f8367e1bb143e90bb3f0512", "0x" + "00" * 20, 10**15, 3600, 3600, 600,
                    "0x90f79bf6eb2c4f870365e785982e1f101e93b906", "0x3c44cdddb6a900fa2b585dd299e03d12fa4293bc",
                    Agent(31337, reg, 0) if client_agent else None, Agent(31337, reg, 1)),
        task_hash="0x" + os.urandom(32).hex() if task_hash else None, expires_at=1796720000, deal_sig="0x")


def as_reference_message(values: dict) -> dict:
    return {k: (bytes.fromhex(v[2:]) if isinstance(v, str) and v.startswith("0x") and len(v) == 66 else v)
            for k, v in values.items()}


def test_deal_digest_matches_eth_account():
    for client_agent in (True, False):
        for task_hash in (True, False):
            o = sample_offer(client_agent, task_hash)
            values = eip712.deal_values(o)
            ref = reference("RavenportDeal", eip712.DEAL_FIELDS, as_reference_message(values))
            assert eip712.deal_digest(o) == ref


def test_decline_and_listing_digests_match_eth_account():
    reply_to = "0x" + os.urandom(32).hex()
    for reply_type in (eip712.DECLINES_OFFER, eip712.DECLINES_ACCEPT):
        assert eip712.decline_digest(reply_to, reply_type) == reference(
            "RavenportDecline", eip712.DECLINE_FIELDS, {"replyTo": bytes.fromhex(reply_to[2:]), "replyType": reply_type})
    assert eip712.decline_digest(reply_to, 0) != eip712.decline_digest(reply_to, 1)
    h = "0x" + os.urandom(32).hex()
    reg = "eip155:31337:0x5fbdb2315678afecb367f032d93f642f64180aa3"
    ours = eip712.listing_digest(1, reg, 0, "http://x/listings/demand-eth.json", h)
    assert ours == reference("RavenportListing", eip712.LISTING_FIELDS,
                             {"kind": 1, "agentRegistry": reg, "agentId": 0, "uri": "http://x/listings/demand-eth.json",
                              "contentHash": bytes.fromhex(h[2:])})


def test_sign_recovers_and_matches_eth_account_signature():
    o = sample_offer(True, False)
    d = eip712.deal_digest(o)
    sig = eip712.sign(d, KEY)
    assert eip712.ecdsa_signer(d, sig) == Account.from_key(KEY).address.lower()
    assert Account._recover_hash(d, signature=bytes.fromhex(sig[2:])).lower() == Account.from_key(KEY).address.lower()


def test_high_s_and_bad_v_are_rejected():
    d = eip712.deal_digest(sample_offer(True, False))
    raw = bytearray(bytes.fromhex(eip712.sign(d, KEY)[2:]))
    n = 0xFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFEBAAEDCE6AF48A03BBFD25E8CD0364141
    s = int.from_bytes(raw[32:64], "big")
    high = raw[:32] + (n - s).to_bytes(32, "big") + bytes([55 - raw[64]])
    assert eip712.ecdsa_signer(d, "0x" + bytes(high).hex()) is None
    bad_v = raw[:64] + bytes([raw[64] - 27])
    assert eip712.ecdsa_signer(d, "0x" + bytes(bad_v).hex()) is None


def test_wire_round_trip_keeps_the_digest():
    o = sample_offer(True, True)
    o = Offer(**{**o.__dict__, "sender": o.terms.client_agent, "deal_sig": "0x" + "11" * 65})
    assert eip712.deal_digest(parse_message(o.wire())) == eip712.deal_digest(o)
