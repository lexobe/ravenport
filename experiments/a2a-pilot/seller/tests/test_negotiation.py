"""Negotiation rules that need no chain: supersession happens only for offers actually delivered (negotiation §2)."""

import os

import transport

from seller import a2a, discovery
from seller.codec import ZERO_ADDR, AgentRef, ListingRef, NespRef, hx
from seller.eip712 import address_of
from seller.negotiation import Me, Negotiation, Policy
from seller.store import Store

NESP = "0xe7f1725e7734ce288f8367e1bb143e90bb3f0512"
BUYER = AgentRef(31337, "0x5fbdb2315678afecb367f032d93f642f64180aa3", 0)
CLIENT = "0x90f79bf6eb2c4f870365e785982e1f101e93b906"


class _Chain:
    chain_id = 31337

    def agent_wallet(self, agent):
        return CLIENT


def _bidder(tmp_path, monkeypatch) -> Negotiation:
    key = hx(os.urandom(32))
    demand = discovery.Listing(BUYER, ListingRef(1, "http://buyer/listings/demand-eth.json", hx(os.urandom(32))),
                               3 * 10**15, NespRef(31337, NESP), ZERO_ADDR, 3600, 3600, 600, None)
    monkeypatch.setattr(discovery, "listings", lambda *a: ([demand], []))
    monkeypatch.setattr(discovery, "endpoint", lambda *a: "http://buyer/a2a")
    return Negotiation(Store(str(tmp_path)), _Chain(), Me("bidder", address_of(key), key, None, None), {},
                       Policy(), NESP)


def test_undelivered_bid_supersedes_nothing(tmp_path, monkeypatch):
    neg = _bidder(tmp_path, monkeypatch)

    def down(*a, **k):
        raise OSError("connection refused")

    monkeypatch.setattr(transport, "request", down)
    first = neg.bid(BUYER, 10**15, 60, False)["offer"]["id"]
    second = neg.bid(BUYER, 2 * 10**15, 60, False)["offer"]["id"]
    state = lambda oid: neg.offer_state(neg.store.msgs[oid])
    assert state(first) == "valid" and state(second) == "valid"   # never delivered: supersedes nothing

    monkeypatch.setattr(transport, "request", lambda *a, **k: (200, a2a.response("1", [], None)))
    third = neg.bid(BUYER, 2 * 10**15, 60, False)["offer"]["id"]
    assert (state(first), state(second), state(third)) == ("expired", "expired", "valid")


def test_several_messages_in_one_a2a_message_are_none(tmp_path, monkeypatch):
    neg = _bidder(tmp_path, monkeypatch)
    fake = {"type": "ravenport.decline", "id": hx(os.urandom(32))}
    monkeypatch.setattr(transport, "request", lambda *a, **k: (200, a2a.response("1", [fake, fake], None)))
    r = neg.bid(BUYER, 10**15, 60, False)
    assert r["reply"] is None
    assert [e["event"] for e in neg.store.data["log"]].count("not-received") == 2
    assert neg.on_request([fake, fake], None) == ([], [], ["several Ravenport messages in one A2A Message: none "
                                                           "received (negotiation §6)"])
