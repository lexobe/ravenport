"""Hold vectors.json to independent encoders: eth_account (EIP-712), eth_abi (ABI), eth_keys (ECDSA recovery)."""

from eth_abi import encode
from eth_account.messages import encode_typed_data
from eth_keys import keys
from eth_utils import keccak

from ravenport_blind import ravenport as rp
from ravenport_blind.jsonio import from_json
from ravenport_blind.sig import SECP256K1_N

DOMAIN_FIELDS = [("name", "string"), ("version", "string"), ("chainId", "uint256"), ("verifyingContract", "address")]


def oracle_digest(primary: str, fields: list[tuple[str, str]], domain: dict, message: dict) -> str:
    full = {
        "types": {"EIP712Domain": [{"name": n, "type": t} for n, t in DOMAIN_FIELDS if n in domain],
                  primary: [{"name": n, "type": t} for t, n in fields]},
        "primaryType": primary, "domain": domain, "message": message,
    }
    sm = encode_typed_data(full_message=full)
    return "0x" + keccak(b"\x19" + sm.version + sm.header + sm.body).hex()


def recover(digest: str, sig: str) -> str:
    b = bytes.fromhex(sig[2:])
    return keys.Signature(vrs=(b[64] - 27, int.from_bytes(b[:32], "big"), int.from_bytes(b[32:64], "big"))) \
        .recover_public_key_from_msg_hash(bytes.fromhex(digest[2:])).to_address().lower()


def test_typehashes_match_keccak_of_spec_strings(vectors):
    c = vectors["constants"]
    for enc, th in (("agentOrderAuthEncodeType", "AGENT_ORDER_AUTH_TYPEHASH"), ("ravenportListingEncodeType", "ravenportListingTypeHash"),
                    ("ravenportDealEncodeType", "ravenportDealTypeHash")):
        assert "0x" + keccak(text=c[enc]).hex() == c[th]
    for group in ("selectors", "errors"):
        for item in c[group].values():
            assert "0x" + keccak(text=item["signature"])[:4].hex() == item["selector"]
    for item in c["events"].values():
        assert "0x" + keccak(text=item["signature"]).hex() == item["topic0"]


def test_typed_data_digests_against_eth_account(vectors):
    for section, struct in (("agentOrderAuth", rp.AGENT_ORDER_AUTH), ("ravenportListing", rp.RAVENPORT_LISTING)):
        for v in vectors[section]:
            got = oracle_digest(struct.name, struct.fields, from_json(v["domain"]), from_json(v["message"]))
            assert got == v["digest"], v["name"]
    for v in vectors["ravenportDeal"]:
        got = oracle_digest("RavenportDeal", rp.RAVENPORT_DEAL.fields, rp.LISTING_DOMAIN, from_json(v["deal"]))
        assert got == v["digest"], v["name"]


def test_eoa_signatures_recover_to_signer(vectors):
    for v in vectors["agentOrderAuth"] + vectors["ravenportListing"]:
        if len(v["signature"]) == 132:
            assert recover(v["digest"], v["signature"]) == v["signer"], v["name"]


def test_place_order_calldata_against_eth_abi(vectors):
    for v in vectors["placeOrder"]:
        a = from_json(v["args"])
        o, l = a["order"], a["listing"]
        slot = lambda s: (s["identityRegistry"], s["agentId"], bytes.fromhex(s["nonce"][2:]), bytes.fromhex(s["signature"][2:]))
        body = encode(["(address,address,uint48,uint48,uint48)", "(address,uint256,bytes32,bytes)", "(address,uint256,bytes32,bytes)",
                       "(uint8,string,bytes32)", "uint256"],
                      [(o["contractor"], o["tokenAddr"], o["dueSec"], o["revSec"], o["disSec"]), slot(a["clientAgent"]),
                       slot(a["contractorAgent"]), (l["kind"], l["uri"], bytes.fromhex(l["contentHash"][2:])), a["amount"]])
        assert v["calldata"] == "0x" + (keccak(text=rp.FUNCTIONS["placeOrder"])[:4] + body).hex(), v["name"]


def test_order_placed_log_against_eth_abi(vectors):
    """§5.7: unfilled slots log registry, agentId and owner as zero whatever the caller passed."""
    zero = "0x" + "00" * 20
    for v in vectors["placeOrder"]:
        if "orderPlaced" not in v["result"]:
            continue
        a, chain = from_json(v["args"]), v["chain"]
        filled = lambda s: s["identityRegistry"].lower() != zero
        owner = lambda s: chain["owners"][f"{s['identityRegistry'].lower()}:{s['agentId']}"] if filled(s) else zero
        c, k, l = a["clientAgent"], a["contractorAgent"], a["listing"]
        data = encode(["address"] * 7 + ["uint8", "string", "bytes32"], [
            chain["nesp"], v["msgSender"], a["order"]["contractor"], c["identityRegistry"] if filled(c) else zero,
            k["identityRegistry"] if filled(k) else zero, owner(c), owner(k), l["kind"], l["uri"], bytes.fromhex(l["contentHash"][2:])])
        topics = ["0x" + keccak(text=rp.EVENTS["OrderPlaced"]).hex()] + ["0x" + encode(["uint256"], [x]).hex() for x in (
            int(v["nextOrderId"]), c["agentId"] if filled(c) else 0, k["agentId"] if filled(k) else 0)]
        assert v["result"]["orderPlaced"] == {"address": chain["ravenportProxy"], "topics": topics, "data": "0x" + data.hex()}, v["name"]


def test_other_calldata_against_eth_abi(vectors):
    c = vectors["calls"]
    r = c["revokeAuth"]["args"]
    assert c["revokeAuth"]["calldata"] == "0x" + (keccak(text="revokeAuth(address,uint256,bytes32)")[:4] + encode(
        ["address", "uint256", "bytes32"], [r["identityRegistry"], int(r["agentId"]), bytes.fromhex(r["nonce"][2:])])).hex()
    d = c["eip712Domain"]
    assert d["returndata"] == "0x" + encode(["bytes1", "string", "string", "uint256", "address", "bytes32", "uint256[]"],
                                            [b"\x0f", "Ravenport", "1", int(d["chainId"]), d["proxy"], b"\0" * 32, []]).hex()
    for v in vectors["agentOrderAuth"]:
        m = from_json(v["message"])
        tup = tuple(bytes.fromhex(m[n][2:]) if t == "bytes32" else m[n] for t, n in rp.AGENT_ORDER_AUTH.fields)
        assert v["authDigestCalldata"] == "0x" + (keccak(text=rp.FUNCTIONS["authDigest"])[:4] + encode([rp.AUTH_TUPLE], [tup])).hex()
        if "erc1271" in v:
            assert v["erc1271"]["calldata"] == "0x" + (bytes.fromhex("1626ba7e") + encode(
                ["bytes32", "bytes"], [bytes.fromhex(v["digest"][2:]), bytes.fromhex(v["signature"][2:])])).hex()


def test_erc7201_slot_formula(vectors):
    base = int.from_bytes(keccak(text="ravenport.storage.Ravenport"), "big") - 1
    slot = int.from_bytes(keccak(base.to_bytes(32, "big")), "big") & ~0xFF
    assert vectors["constants"]["erc7201"]["slot"] == "0x" + slot.to_bytes(32, "big").hex()


def test_rejected_signatures_are_otherwise_genuine(vectors):
    """The high-s, v=0/1 and EIP-7702 vectors fail only on the rule they target: plain ecrecover still yields the owner."""
    by_name = {v["name"]: v for v in vectors["placeOrder"]}
    for name, owner_id in (("revert-high-s-signature", 22), ("revert-v-0-or-1", 22), ("revert-7702-owner-ecdsa", 24)):
        v = by_name[name]
        a = from_json(v["args"])
        slot = a["contractorAgent"]
        msg = rp.auth_message(1, slot, v["msgSender"], v["chain"]["nesp"], a["order"], a["listing"])
        digest = rp.auth_digest(v["chain"]["chainId"], v["chain"]["ravenportProxy"], msg)
        b = bytes.fromhex(slot["signature"][2:])
        r, s, vv = int.from_bytes(b[:32], "big"), int.from_bytes(b[32:64], "big"), b[64] % 27
        assert keys.Signature(vrs=(vv, r, s)).recover_public_key_from_msg_hash(digest).to_address().lower() == \
            v["chain"]["owners"][f"{slot['identityRegistry'].lower()}:{owner_id}"], name
    assert int(by_name["revert-high-s-signature"]["args"]["contractorAgent"]["signature"][66:130], 16) > SECP256K1_N // 2
