"""TEST public bytes against event, signed terms and order. ERC-1271 is an in-memory oracle."""

import json

import pytest
from eth_abi import decode

from ravenport.market import discovery, listings
from ravenport.port import ZERO

from ravenport.port.issue36 import plan, protocol, verify_listing
from .test_preview import (
    BASE,
    BLOCK,
    BOND,
    CODE,
    IMPL,
    REG,
    TX,
    URI,
    B,
    N,
    P,
    Reader,
    S,
    enc,
    sel,
)


@pytest.fixture
def r(monkeypatch):
    monkeypatch.setattr(protocol, "CORE", CODE)
    return Reader()


def pack(obj):
    return json.dumps(obj, separators=(",", ":")).encode()


def offer(reader, terms=None, kind=0, omit=None, **extra):
    agent = 22 if kind == 0 else 7
    owner = S if kind == 0 else B
    identity = (f"eip155:31337:{REG}", agent)
    props = dict(
        token=ZERO,
        dueSec=10,
        revSec=20,
        disSec=30,
        maxDueSec=40,
        maxRevSec=50,
        bondToken=ZERO,
        nesp=f"eip155:31337:{N}",
        bondRequired=800,
        consent=7,
    )
    props.update(terms or {})
    if omit:
        del props[omit]
    profile = dict(
        name="TEST reconciliation",
        description="TEST synthetic",
        type=listings.REGISTRATION,
        registrations=[dict(agentRegistry=identity[0], agentId=agent)],
    )
    doc = pack(dict(profile, settlement=props, inputs={}, outputs={}, **extra))
    h = listings.digest(doc)
    info = dict(BASE, listingHash=h, listingKind=kind, publisherId=agent)
    del info["wallet"]
    del info["orderId"]
    entry = dict(
        name="Ravenport",
        version="1",
        signer=owner,
        signature="0xab",
        endpoint=URI,
        contentHash=h,
    )
    profile[listings.SIDES[kind]] = [entry]
    body = pack(profile)
    approved = listings.signable(listings.typed(identity, kind, URI, h))[1]
    marker = dict(
        address=P,
        topics=[
            discovery.PUBLISHED,
            enc("address", REG),
            enc("uint256", agent),
            listings.digest(body),
        ],
        blockNumber="0x1",
        blockHash=BLOCK,
        data="0x",
        logIndex="0x9",
        transactionHash=TX,
    )
    reader.codes[owner] = "0x1234" if kind == 1 else reader.codes[owner]
    reader.fields["ownerOf(uint256)"] = enc("address", owner)
    reader.allow_signature = True
    reader.marker = marker

    def rpc(method, *args):
        if method == "eth_getLogs":
            if args[0]["topics"][0] == discovery.PUBLISHED:
                assert args[0]["topics"] == marker["topics"][:3]
                return [reader.marker]
            if args[0]["topics"][0] == discovery.URI_EVENTS:
                return []
        elif method == "eth_getTransactionReceipt":
            return dict(
                transactionHash=TX, blockHash=BLOCK, status="0x1", logs=[reader.marker]
            )
        elif method == "eth_getStorageAt" and args[0] == P and args[-1] == "0x0":
            return enc("address", IMPL)
        elif method == "eth_call":
            if args[0]["data"][:10] == sel("tokenURI(uint256)"):
                return enc("string", URI)
            if args[0]["to"] == owner and "from" not in args[0]:
                assert args[0]["data"][:10] == "0x1626ba7e"
                digest, sig = decode(
                    ["bytes32", "bytes"], bytes.fromhex(args[0]["data"][10:])
                )
                assert "0x" + digest.hex() == approved and sig == b"\xab"
                return listings.MAGIC if reader.allow_signature else "0x"
        return reader(method, *args)

    return rpc, info, body, doc


def test_TEST_listing_public_and_order(r):
    rpc, p, body, doc = offer(r, priceMode="negotiable")
    result = verify_listing(rpc, p, body, doc)
    assert result["priceMode"] == "negotiable" and result["advertisedAmount"] is None
    assert result["status"] == "verified" and not result["orderChecked"]
    p.update(action="create", wallet=B)
    assert plan(rpc, p)["listingCheck"] == dict(status="unchecked")
    with pytest.raises(ValueError):
        plan(rpc, p, profile_bytes=body)
    assert plan(rpc, p, profile_bytes=body, listing_bytes=doc)["listingCheck"] == result
    from ravenport.port.issue36.protocol import _reference

    h = _reference((0, URI, bytes.fromhex(p["listingHash"][2:])))
    r.fields["registration(address,uint256)"] = enc(
        "bytes32 address bool uint256", h, REG, False, 7
    )
    p.update(action="accept", wallet=S, orderId=1)
    result = plan(rpc, p, profile_bytes=body, listing_bytes=doc)["listingCheck"]
    assert (
        result["orderChecked"]
        and result["escrow"] == 150000
        and result["actualBond"] == 0
    )
    r.order["bondRequired"] = 0
    with pytest.raises(ValueError):
        verify_listing(rpc, p, body, doc)


@pytest.mark.parametrize(
    "field", ["bondToken", "bondRequired", "maxDueSec", "maxRevSec", "consent"]
)
def test_TEST_no_implicit_bond_terms(r, field):
    rpc, p, body, doc = offer(r, omit=field)
    with pytest.raises(ValueError):
        verify_listing(rpc, p, body, doc)


def test_TEST_zero_bond_and_explicit_caps(r):
    rpc, p, body, doc = offer(
        r,
        dict(consent=1, maxRevSec=0, maxDueSec=0, bondRequired=0, bondToken=BOND),
        price="180000",
    )
    p.update(consent=1, maxRevSec=20, maxDueSec=10, bondRequired=0, bondToken=BOND)
    result = verify_listing(rpc, p, body, doc)
    assert (
        result["advertisedAmount"] == "180000"
        and result["signedTerms"]["bondRequired"] == 0
    )
    assert (
        result["signedTerms"]["maxDueSec"] == 10
        and result["signedTerms"]["maxRevSec"] == 20
    )
    assert (
        plan(
            rpc,
            dict(p, action="create", wallet=B),
            profile_bytes=body,
            listing_bytes=doc,
        )["gross"]
        == 150000
    )


def test_TEST_demand_budget_independent(r):
    rpc, p, body, doc = offer(r, kind=1, price="990000")
    result = verify_listing(rpc, p, body, doc)
    assert result["priceMode"] == "budget" and result["advertisedAmount"] == "990000"
    assert "escrow" not in result
    with pytest.raises(ValueError):
        verify_listing(rpc, dict(p, buyerId=22), body, doc)


@pytest.mark.parametrize(
    "field,new",
    [
        ("bondToken", BOND),
        ("bondRequired", 0),
        ("bondRequired", True),
        ("maxDueSec", 41),
        ("consent", 1),
        ("maxRevSec", 51),
        ("revSec", 19),
        ("token", BOND),
        ("nesp", f"eip155:31337:{BOND}"),
    ],
)
def test_TEST_signed_terms_must_match(r, field, new):
    rpc, p, body, doc = offer(r, {field: new})
    with pytest.raises(ValueError):
        verify_listing(rpc, p, body, doc)


def test_TEST_wrong_signature_bytes_and_inactive(r):
    rpc, p, body, doc = offer(r)
    for args in [(body, doc + b" "), (body + b" ", doc)]:
        with pytest.raises(ValueError):
            verify_listing(rpc, p, *args)
    r.allow_signature = False
    with pytest.raises(ValueError):
        verify_listing(rpc, p, body, doc)
    for extra in [
        dict(active=False),
        dict(expiresAt=50),
        dict(remaining=0),
        dict(contractor=B),
    ]:
        rpc, p, body, doc = offer(r, **extra)
        with pytest.raises(ValueError):
            verify_listing(rpc, p, body, doc)
