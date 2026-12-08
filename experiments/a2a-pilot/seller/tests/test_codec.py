"""Format rules of negotiation §3 as the receiver applies them."""

import copy

import pytest
from eth_abi import encode

from seller.codec import FormatError, ListingRef, hx, keccak, parse_message
from seller.eip712 import deal_digest

REG = "eip155:31337:0x5fbdb2315678afecb367f032d93f642f64180aa3"
OFFER = {
    "type": "ravenport.offer", "id": "0x" + "ab" * 32, "from": {"agentRegistry": REG, "agentId": "0"},
    "listing": {"kind": 0, "uri": "http://x/listings/svc-eth.json", "contentHash": "0x" + "cd" * 32},
    "terms": {"nesp": "eip155:31337:0xe7f1725e7734ce288f8367e1bb143e90bb3f0512", "token": "0x" + "00" * 20,
              "price": "1000000000000000", "dueSec": 3600, "revSec": 3600, "disSec": 600,
              "client": "0x90f79bf6eb2c4f870365e785982e1f101e93b906",
              "contractor": "0x3c44cdddb6a900fa2b585dd299e03d12fa4293bc",
              "clientAgent": {"agentRegistry": REG, "agentId": "0"},
              "contractorAgent": {"agentRegistry": REG, "agentId": "1"}},
    "expiresAt": 1796719713, "dealSig": "0x" + "11" * 65, "unknownField": {"ignored": True},
}


def with_(path: str, value):
    o = copy.deepcopy(OFFER)
    *head, last = path.split(".")
    d = o
    for k in head:
        d = d[k]
    if value is KeyError:
        del d[last]
    else:
        d[last] = value
    return o


@pytest.mark.parametrize("path,value", [
    ("terms.price", 1000000000000000),          # uint256 must be a decimal string
    ("terms.price", "01"),                       # no leading zero
    ("terms.price", "+1"),                       # no sign
    ("from.agentId", 0),                         # agentId is a string in messages
    ("terms.dueSec", "3600"),                    # other integers are JSON integers
    ("terms.dueSec", 0),                         # windows MUST be greater than 0 (c162e25)
    ("terms.revSec", 0),
    ("terms.disSec", 0),
    ("terms.contractorAgent", None),             # a service needs the contractor's agent
    ("terms.clientAgent", {"agentRegistry": REG, "agentId": "1"}),  # the two agents must differ
    ("terms.clientAgent", {"agentRegistry": "eip155:1:0x5fbdb2315678afecb367f032d93f642f64180aa3", "agentId": "0"}),
    ("terms.client", KeyError),                  # every terms field must be filled
    ("from", KeyError),                          # from is required (null when no agent)
    ("id", "0x" + "ab" * 31),                    # 32 bytes
    ("listing.kind", 2),
    ("from", {"agentRegistry": REG.replace("0x5fbdb", "0x5FbDB"), "agentId": "0"}),  # agentRegistry only in canonical form (f7a2acf)
    ("terms.contractorAgent", {"agentRegistry": REG.replace("0x5fbdb", "0x5FbDB"), "agentId": "1"}),
    ("terms.clientAgent", {"agentRegistry": REG.replace(":31337:", ":031337:"), "agentId": "0"}),
])
def test_malformed_offers_are_format_errors(path, value):
    with pytest.raises(FormatError):
        parse_message(with_(path, value))


def test_addresses_compare_by_value():
    mixed = with_("terms.client", "0x90F79bf6EB2c4f870365E785982E1f101E93b906")
    mixed["terms"]["nesp"] = mixed["terms"]["nesp"].replace("0xe7f17", "0xE7F17")
    assert deal_digest(parse_message(mixed)) == deal_digest(parse_message(OFFER))


def test_listing_digest_is_the_contract_formula():
    ref = ListingRef(0, "u", "0x" + "cd" * 32)
    assert ref.digest() == hx(keccak(encode(["uint8", "bytes32", "bytes32"], [0, keccak(b"u"), bytes.fromhex("cd" * 32)])))


def test_zero_windows_still_have_a_digest_for_the_digest_op():
    zero = with_("terms.dueSec", 0)
    with pytest.raises(FormatError):
        parse_message(zero)
    assert len(deal_digest(parse_message(zero, zero_windows_ok=True))) == 32
