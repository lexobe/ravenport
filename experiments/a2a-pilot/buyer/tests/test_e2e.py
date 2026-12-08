"""The buyer against the real NESPCore and Ravenport proxy, with the spec-written stand-in seller and bidder.

Needs anvil, the built contracts and PILOT_ROOT (the checkout holding out/, .nesp/ and cli/). Starts a fresh
devchain on port 18745 in buyer/.selftest and drives every party through its control API, as the runner does.
"""

import json
import os
import time

import pytest

from buyer import a2a, eip712
from buyer.chain import Rpc, abi_calldata
from buyer.model import DEMAND, SERVICE, Accept, Agent, Decline, ListingRef, Offer, Terms, parse_message
from buyer.tests.world import ROOT, World

PRICE = {"svc-eth": 10**15, "svc-erc20": 5 * 10**18, "svc-erc20-timed": 5 * 10**18, "svc-long": 10**15}


@pytest.fixture(scope="module")
def w():
    world = World.fresh(ROOT / "buyer" / ".selftest")
    for role in ("seller", "bidder", "buyer"):
        world.start(role)
    yield world
    world.close()


def chain_order(w: World, order_id):
    return Rpc(w.env["rpcUrl"]).get_order(w.env["contracts"]["nesp"], int(order_id))


def offer(w: World, name="svc-eth", price=None, **kw) -> dict:
    r = w.ctl("buyer", "offer", {"agent": w.agent("seller"), "listingUri": w.listing_uri(name),
                                 "price": str(price or PRICE[name]), "expiresIn": 600, **kw})
    assert r["ok"], r
    return r


def deal(w: World, name="svc-eth", **kw) -> str:
    r = offer(w, name, **kw)
    assert r["deal"] and r["reply"]["type"] == "ravenport.accept", r
    return r["offer"]["id"]


def buyer_order(w: World, order_id: str) -> dict:
    return next(o for o in w.ctl("buyer", "state")["orders"] if o["orderId"] == str(order_id))


def offer_state(w: World, oid: str) -> str:
    return next(o["state"] for o in w.ctl("buyer", "state")["offers"] if o["id"] == oid)


def answer(w: World, message, role="buyer"):
    """POST one message to a party's A2A endpoint; the Ravenport object in its response, or None."""
    return a2a.ravenport_part(w.post_raw(role, a2a.request(message.wire(), "ctx-raw"))["result"])


def deposit(w: World, order_id, amount: int) -> None:
    data = abi_calldata(w.env["nespArtifact"], "depositEscrow", [int(order_id), amount])
    assert w.send_tx(w.env["stranger"]["key"], w.env["contracts"]["nesp"], data, amount)["status"] == "0x1"


def test_digest_op_matches_counterparty(w):
    r = offer(w, send=False)
    assert r["endpoint"].endswith("/a2a") and r["envelope"]["method"] == "message/send"
    ours = w.ctl("buyer", "digest", {"offer": r["offer"]})["digest"]
    assert ours == w.ctl("seller", "digest", {"offer": r["offer"]})["digest"]
    decline = {"type": "ravenport.decline", "id": "0x" + "ab" * 32, "from": None, "replyTo": r["offer"]["id"],
               "sig": "0x00"}
    digests = []
    for reply_type in (0, 1):
        body = {"decline": decline, "replyType": reply_type}
        digests.append(w.ctl("buyer", "digest", body)["digest"])
        assert digests[-1] == w.ctl("seller", "digest", body)["digest"]
    assert digests[0] != digests[1]
    assert not w.ctl("buyer", "digest", {"decline": decline})["ok"]


def test_svc_eth_deal_is_created_registered_notified_and_accepted(w):
    oid = deal(w)
    p = w.ctl("buyer", "place", {"offerId": oid})
    assert p["ok"] and p["notified"], p
    assert chain_order(w, p["orderId"]).state == 1
    assert buyer_order(w, p["orderId"])["status"] == "executing"


def test_offer_on_a_listing_with_zero_windows_is_refused_and_not_sent(w):
    before = len(w.ctl("buyer", "state")["offers"])
    r = w.ctl("buyer", "offer", {"agent": w.agent("seller"), "listingUri": w.listing_uri("svc-erc20"),
                                 "price": str(PRICE["svc-erc20"]), "expiresIn": 600})
    assert not r["ok"] and "greater than 0" in r["error"], r
    assert len(w.ctl("buyer", "state")["offers"]) == before


def test_erc20_timed_without_agent(w):
    r = offer(w, "svc-erc20-timed", withAgent=False)
    assert r["deal"] and r["offer"]["from"] is None and r["offer"]["terms"]["clientAgent"] is None
    p = w.ctl("buyer", "place", {"offerId": r["offer"]["id"]})
    assert p["ok"] and p["notified"], p
    o = chain_order(w, p["orderId"])
    assert o.state == 1 and o.tokenAddr == w.env["contracts"]["token"].lower() and o.escrow == PRICE["svc-erc20-timed"]
    reg = Rpc(w.env["rpcUrl"]).registration(w.env["contracts"]["ravenport"], w.env["contracts"]["nesp"], int(p["orderId"]))
    assert int(reg["clientRegistry"], 16) == 0


def test_demand_bid_above_budget_is_countered_and_placed(w):
    w.ctl("buyer", "policy", {"counterPrice": "2500000000000000"})
    b = w.ctl("seller", "bid", {"agent": w.agent("buyer"), "price": "4000000000000000", "expiresIn": 600})
    assert b["ok"] and b["reply"]["type"] == "ravenport.offer" and b["reply"]["terms"]["price"] == "2500000000000000"
    assert b["reply"]["replyTo"] == b["offer"]["id"]
    a = w.ctl("seller", "accept", {"offerId": b["reply"]["id"]})
    assert a["ok"] and a["deal"] and a["reply"] is None, a
    assert offer_state(w, b["reply"]["id"]) == "deal"
    p = w.ctl("buyer", "place", {"offerId": b["reply"]["id"]})
    assert p["ok"] and p["notified"], p
    assert chain_order(w, p["orderId"]).state == 1
    w.ctl("buyer", "policy", {})


def seller_bid(w: World, due=3600, price=10**15, mid=None, nesp=None, listing=None) -> Offer:
    """A bid on the buyer's demand, built and signed here with the seller's owner key."""
    entry = json.loads(w.get_raw("buyer", "/registration.json"))["demands"][0]
    seller, buyer = w.env["parties"]["seller"], w.env["parties"]["buyer"]
    terms = Terms(w.env["chainId"], (nesp or w.env["contracts"]["nesp"]).lower(), "0x" + "00" * 20, price, due, 3600,
                  600, eip712.key_address(buyer["walletKey"]), eip712.key_address(seller["walletKey"]),
                  Agent.parse(w.agent("buyer"), "b"), Agent.parse(w.agent("seller"), "s"))
    bid = Offer(mid or "0x" + os.urandom(32).hex(), terms.contractor_agent, None,
                listing or ListingRef(DEMAND, entry["endpoint"], entry["contentHash"]), terms, None,
                int(time.time()) + 600, "0x")
    return Offer(**{**bid.__dict__, "deal_sig": eip712.sign(eip712.deal_digest(bid), seller["ownerKey"])})


def buyer_offer(w: World, price=10**14, mid=None, nesp=None) -> Offer:
    """An offer on the seller's svc-eth listing without the buyer's agent, signed here with the buyer's wallet key."""
    uri = w.listing_uri("svc-eth")
    entry = next(e for e in json.loads(w.get_raw("seller", "/registration.json"))["services"] if e["endpoint"] == uri)
    seller, buyer = w.env["parties"]["seller"], w.env["parties"]["buyer"]
    terms = Terms(w.env["chainId"], (nesp or w.env["contracts"]["nesp"]).lower(), "0x" + "00" * 20, price, 3600, 3600,
                  600, eip712.key_address(buyer["walletKey"]), eip712.key_address(seller["walletKey"]), None,
                  Agent.parse(w.agent("seller"), "s"))
    o = Offer(mid or "0x" + os.urandom(32).hex(), None, None, ListingRef(SERVICE, uri, entry["contentHash"]), terms,
              None, int(time.time()) + 600, "0x")
    return Offer(**{**o.__dict__, "deal_sig": eip712.sign(eip712.deal_digest(o), buyer["walletKey"])})


def two_offer_request(a: Offer, b: Offer) -> bytes:
    """One A2A Message carrying two Ravenport messages, one per DataPart form (negotiation §6 forbids it)."""
    envelope = json.loads(a2a.request(a.wire(), "ctx-two"))
    envelope["params"]["message"]["parts"].append({"mediaType": "application/json", "data": b.wire()})
    return json.dumps(envelope).encode()


def offer_ids(w: World, role: str) -> list[str]:
    return [o["id"] for o in w.ctl(role, "state")["offers"]]


def received_offer_ids(w: World) -> list[str]:
    return [o["id"] for o in w.ctl("buyer", "state")["offers"]]


def test_bid_with_a_zero_window_is_not_received(w):
    bid = seller_bid(w, due=0)
    out = w.post_raw("buyer", a2a.request(bid.wire(), "ctx-zero"))
    assert a2a.ravenport_part(out["result"]) is None
    assert bid.id not in received_offer_ids(w)
    log = [e for e in w.ctl("buyer", "state")["log"] if e["id"] == bid.id]
    assert log and log[0]["event"] == "not-received" and "greater than 0" in log[0]["detail"]


def test_copies_that_fail_their_checks_take_no_id(w):
    real = seller_bid(w)
    bad_sig = Offer(**{**real.__dict__, "deal_sig": "0x" + "33" * 65})
    no_from = Offer(**{**real.__dict__, "sender": None})
    for copy in (bad_sig, no_from):
        assert a2a.ravenport_part(w.post_raw("buyer", a2a.request(copy.wire(), "ctx-copy"))["result"]) is None
        assert real.id not in received_offer_ids(w)
    log = [e["detail"] for e in w.ctl("buyer", "state")["log"] if e["id"] == real.id]
    assert any("dealSig" in d for d in log) and any("from" in d for d in log), log
    w.post_raw("buyer", a2a.request(real.wire(), "ctx-copy"))
    assert real.id in received_offer_ids(w)


def test_bidder_without_agent_finds_its_order_on_chain(w):
    b = w.ctl("bidder", "bid", {"agent": w.agent("buyer"), "price": "2000000000000000", "expiresIn": 600,
                                "withAgent": False})
    assert b["ok"] and b["deal"] and b["reply"]["type"] == "ravenport.accept", b
    p = w.ctl("buyer", "place", {"offerId": b["offer"]["id"]})
    assert p["ok"] and p["notified"] is False, p
    found = w.ctl("bidder", "scan", {})["orders"]
    assert [o for o in found if o["orderId"] == p["orderId"] and o["accepted"]], found
    assert chain_order(w, p["orderId"]).state == 1


def test_seller_counter_accepted_by_buyer_then_placed(w):
    r = offer(w, price=5 * 10**14)
    assert not r["deal"] and r["reply"]["type"] == "ravenport.offer" and r["reply"]["terms"]["price"] == str(10**15)
    a = w.ctl("buyer", "accept", {"offerId": r["reply"]["id"]})
    assert a["ok"] and a["deal"] and a["reply"] is None, a
    p = w.ctl("buyer", "place", {"offerId": r["reply"]["id"]})
    assert p["ok"] and p["notified"] and chain_order(w, p["orderId"]).state == 1


def test_counters_to_my_agent_then_to_my_bare_wallet_supersede(w):
    first = offer(w, price=5 * 10**14)
    second = offer(w, price=5 * 10**14, withAgent=False)
    c1, c2 = first["reply"], second["reply"]
    assert c1["terms"]["clientAgent"] == w.agent("buyer") and c2["terms"]["clientAgent"] is None
    superseded = {e["id"] for e in w.ctl("buyer", "state")["log"] if e["event"] == "offer.superseded"}
    assert {first["offer"]["id"], c1["id"]} <= superseded and c1["expiresAt"] > time.time()
    assert offer_state(w, c1["id"]) == "expired" and offer_state(w, c2["id"]) == "valid"
    assert not w.ctl("buyer", "accept", {"offerId": c1["id"]})["ok"]
    a = w.ctl("buyer", "accept", {"offerId": c1["id"], "force": True})
    assert a["ok"] and not a["deal"] and a["reply"]["type"] == "ravenport.decline", a


def test_declines(w):
    w.ctl("seller", "policy", {"onLow": "decline"})
    r = offer(w, price=10**14)
    assert r["reply"]["type"] == "ravenport.decline" and not r["deal"]
    assert offer_state(w, r["offer"]["id"]) == "declined"

    w.ctl("seller", "policy", {"counterExpiresIn": 1})
    counter = offer(w, price=10**14)["reply"]
    time.sleep(2.2)
    assert not w.ctl("buyer", "accept", {"offerId": counter["id"]})["ok"]
    a = w.ctl("buyer", "accept", {"offerId": counter["id"], "force": True})
    assert a["ok"] and not a["deal"] and a["reply"]["type"] == "ravenport.decline"
    assert a["reply"]["replyTo"] == a["accept"]["id"]

    w.ctl("seller", "policy", {})
    counter = offer(w, price=10**14)["reply"]
    assert w.ctl("buyer", "decline", {"offerId": counter["id"], "reason": "too dear"})["ok"]
    a = w.ctl("buyer", "accept", {"offerId": counter["id"], "force": True})
    assert a["ok"] and not a["deal"] and a["reply"]["type"] == "ravenport.decline"

    r = offer(w, price=10**14)
    mine, seller = r["offer"]["id"], Agent.parse(w.agent("seller"), "s")
    owner = w.env["parties"]["seller"]["ownerKey"]
    did = "0x" + os.urandom(32).hex()
    forged = Decline(did, seller, mine, "0x" + "11" * 65)
    as_if_an_accept = Decline(did, seller, mine, eip712.sign(eip712.decline_digest(mine, 1), owner))
    real = Decline(did, seller, mine, eip712.sign(eip712.decline_digest(mine, 0), owner))
    no_from = Decline(did, None, mine, real.sig)
    for d in (forged, as_if_an_accept, no_from):
        out = w.post_raw("buyer", a2a.request(d.wire(), "ctx-forged"))
        assert a2a.ravenport_part(out["result"]) is None
        assert offer_state(w, mine) == "valid"
    log = [e for e in w.ctl("buyer", "state")["log"] if e["id"] == did]
    assert len(log) == 3 and all(e["event"] == "not-received" for e in log), log
    w.post_raw("buyer", a2a.request(real.wire(), "ctx-forged"))
    assert offer_state(w, mine) == "declined"
    late = Accept("0x" + os.urandom(32).hex(), seller, mine,
                  eip712.sign(eip712.deal_digest(parse_message(r["offer"])), owner))
    for _ in range(2):
        d = answer(w, late)
        assert d["type"] == "ravenport.decline" and d["replyTo"] == late.id
        assert eip712.ecdsa_signer(eip712.decline_digest(late.id, 1), d["sig"]) == \
            eip712.key_address(w.env["parties"]["buyer"]["ownerKey"])
    assert offer_state(w, mine) == "declined"
    a = w.ctl("buyer", "accept", {"offerId": r["reply"]["id"]})
    assert a["ok"] and a["deal"]


def test_replays_and_reused_ids(w):
    wire = [json.loads(line) for line in open(w.dir / "wire.jsonl")]
    to_buyer = [x for x in wire if x["url"] == w.env["parties"]["buyer"]["baseUrl"] + "/a2a" and x["req"]]
    made_deal = next(x for x in to_buyer if x["sender"] == "seller" and '"ravenport.accept"' in x["req"])
    assert a2a.ravenport_part(w.post_raw("buyer", made_deal["req"].encode())["result"]) is None
    bid = next(x for x in to_buyer if x["sender"] == "bidder" and '"ravenport.offer"' in x["req"])
    assert a2a.ravenport_part(w.post_raw("buyer", bid["req"].encode())["result"]) is None

    w.ctl("buyer", "policy", {"counterPrice": "2500000000000000"})
    counter = w.ctl("seller", "bid", {"agent": w.agent("buyer"), "price": "4000000000000000", "expiresIn": 600})["reply"]
    seller = Agent.parse(w.agent("seller"), "s")
    sig = eip712.sign(eip712.deal_digest(parse_message(counter)), w.env["parties"]["seller"]["ownerKey"])
    aid = "0x" + os.urandom(32).hex()
    junk = [Accept(aid, seller, counter["id"], "0x" + "22" * 65),  # bad dealSig
            Accept(aid, None, counter["id"], sig),  # `from` is not terms.contractorAgent
            Accept(aid, seller, "0x" + os.urandom(32).hex(), sig)]  # replyTo is no offer of mine
    for accept in junk:
        assert answer(w, accept) is None and offer_state(w, counter["id"]) == "valid"
    assert answer(w, Accept(aid, seller, counter["id"], sig)) is None
    assert offer_state(w, counter["id"]) == "deal"
    assert answer(w, Accept(aid, seller, counter["id"], sig)) is None
    assert answer(w, Accept("0x" + os.urandom(32).hex(), seller, counter["id"], sig)) is None
    a = w.ctl("seller", "accept", {"offerId": counter["id"]})
    assert a["deal"] and a["reply"] is None
    log = w.ctl("buyer", "state")["log"]
    assert len([e for e in log if e["event"] == "not-received" and e["id"] == aid]) == 3
    assert len([e for e in log if e["event"] == "accept.same-deal" and counter["id"] in e["detail"]]) == 3

    reuse = seller_bid(w, mid=aid)  # the id of an accept answered with the same deal is taken
    assert answer(w, reuse) is None and aid not in received_offer_ids(w)
    assert any(e["id"] == aid and "already received as a ravenport.accept" in e["detail"]
               for e in w.ctl("buyer", "state")["log"])
    jid = "0x" + os.urandom(32).hex()  # a not-received accept takes nothing
    assert answer(w, Accept(jid, seller, counter["id"], "0x" + "22" * 65)) is None
    assert answer(w, seller_bid(w, mid=jid)) is not None and jid in received_offer_ids(w)
    w.ctl("buyer", "policy", {})


def test_escrow_topped_up_by_a_stranger_and_half_escrow(w):
    oid = deal(w)
    p = w.ctl("buyer", "place", {"offerId": oid, "notify": False})
    assert p["ok"] and p["notified"] is False
    deposit(w, p["orderId"], 1)
    n = w.ctl("buyer", "notify", {"orderId": p["orderId"]})
    assert n["ok"] and n["notified"]
    o = chain_order(w, p["orderId"])
    assert o.state == 1 and o.escrow == PRICE["svc-eth"] + 1

    oid = deal(w)
    p = w.ctl("buyer", "place", {"offerId": oid, "notify": False, "amount": str(PRICE["svc-eth"] // 2)})
    assert w.ctl("seller", "check", {"orderId": p["orderId"]})["accepted"] is False
    deposit(w, p["orderId"], PRICE["svc-eth"] // 2)
    assert w.ctl("buyer", "notify", {"orderId": p["orderId"]})["notified"]
    assert chain_order(w, p["orderId"]).state == 1


def test_unnotified_order_maps_to_the_earliest_identical_deal(w):
    deal(w)
    second = deal(w)
    p = w.ctl("buyer", "place", {"offerId": second, "notify": False})
    found = [o for o in w.ctl("seller", "scan", {})["orders"] if o["orderId"] == p["orderId"]]
    assert found and found[0]["accepted"], found
    mapped = next(o["offerId"] for o in w.ctl("seller", "state")["orders"] if o["orderId"] == p["orderId"])
    assert mapped != second and offer_state(w, mapped) == "deal"
    assert buyer_order(w, p["orderId"])["offerId"] == second


def test_two_orders_for_one_deal_then_cancel_the_second(w):
    oid = deal(w)
    first = w.ctl("buyer", "place", {"offerId": oid})
    assert first["ok"] and chain_order(w, first["orderId"]).state == 1
    again = w.ctl("buyer", "place", {"offerId": oid})
    assert not again["ok"] and "one deal, one order" in again["error"]
    second = w.ctl("buyer", "place", {"offerId": oid, "force": True})
    assert second["ok"] and second["notified"]
    assert chain_order(w, second["orderId"]).state == 0
    c = w.ctl("buyer", "cancel", {"orderId": second["orderId"]})
    assert c["ok"] and c["state"] == "Cancelled", c
    assert buyer_order(w, second["orderId"])["status"] == "cancelled"


def test_buyer_crash_after_create_resumes_to_one_registered_notified_order(w):
    oid = deal(w)
    before = len(w.created_orders())
    with pytest.raises(Exception):
        w.ctl("buyer", "place", {"offerId": oid, "crash": "after-send:create"})
    assert w.procs["buyer"].wait(30) == 86
    w.stop("buyer")
    w.start("buyer")
    done = w.ctl("buyer", "resume", {})
    assert done["ok"], done
    placed = [d for d in done["done"] if d.get("what") == "place"]
    assert len(placed) == 1 and placed[0]["notified"], done
    assert len(w.created_orders()) == before + 1
    mine = [o for o in w.ctl("buyer", "state")["orders"] if o["offerId"] == oid]
    assert len(mine) == 1 and mine[0]["status"] == "executing"
    assert not [d for d in w.ctl("buyer", "resume", {})["done"] if d.get("what") == "place"]


def test_seller_crash_while_processing_leaves_buyer_running(w):
    oid = deal(w)
    w.ctl("seller", "policy", {"crash": "after-send:bind"})
    p = w.ctl("buyer", "place", {"offerId": oid})
    assert p["ok"] and p["notified"] is False, p
    assert w.procs["seller"].wait(30) == 86
    w.stop("seller")
    w.start("seller")
    assert w.ctl("seller", "resume", {})["ok"]
    assert w.ctl("seller", "check", {"orderId": p["orderId"]})["accepted"]
    assert w.ctl("buyer", "state")["ok"]


def test_cancel_before_the_seller_checks(w):
    oid = deal(w)
    p = w.ctl("buyer", "place", {"offerId": oid, "notify": False})
    assert w.ctl("buyer", "cancel", {"orderId": p["orderId"]})["state"] == "Cancelled"
    c = w.ctl("seller", "check", {"orderId": p["orderId"]})
    assert c["accepted"] is False and any("Cancelled" in r for r in c["reasons"])


def seller_reasons(w: World, order_id: str) -> list[str]:
    return next(o["reasons"] for o in w.ctl("seller", "state")["orders"] if o["orderId"] == order_id)


def test_listing_and_window_overrides_reach_the_seller_and_are_refused(w):
    other = offer(w, "svc-erc20-timed", send=False)["offer"]["listing"]
    p = w.ctl("buyer", "place", {"offerId": deal(w), "listing": other})
    assert p["ok"] and chain_order(w, p["orderId"]).state == 0
    assert any("listing" in r for r in seller_reasons(w, p["orderId"]))
    p = w.ctl("buyer", "place", {"offerId": deal(w), "dueSec": 7200})
    assert p["ok"] and chain_order(w, p["orderId"]).dueSec == 7200 and chain_order(w, p["orderId"]).state == 0
    assert any("windows" in r for r in seller_reasons(w, p["orderId"]))


def test_foreign_order_with_a_fee_is_left_alone(w):
    key = w.env["parties"]["buyer"]["walletKey"]
    stranger = "0x9965507D1a55bcC2695C58ba16FB37d819B0A4dc"
    data = abi_calldata(w.env["nespArtifact"], "createOrder",
                        ["0x" + "00" * 20, "0x3C44CdDdB6a900fa2b585dd299e03d12FA4293BC", 3600, 3600, 600, stranger, 0, 0])
    before = set(w.created_orders())
    assert w.send_tx(key, w.env["contracts"]["nesp"], data)["status"] == "0x1"
    (foreign,) = set(w.created_orders()) - before
    done = w.ctl("buyer", "resume", {})["done"]
    assert str(foreign) not in [d.get("orderId") for d in done]
    assert str(foreign) not in [o["orderId"] for o in w.ctl("buyer", "state")["orders"]]


def test_svc_long_is_refused_unless_forced(w):
    oid = deal(w, "svc-long")
    refused = w.ctl("buyer", "place", {"offerId": oid})
    assert not refused["ok"] and "2^48" in refused["error"]
    p = w.ctl("buyer", "place", {"offerId": oid, "force": True})
    assert p["ok"] and p["notified"] and chain_order(w, p["orderId"]).state == 0
    seller = next(o for o in w.ctl("seller", "state")["orders"] if o["orderId"] == p["orderId"])
    assert any("overflow" in r for r in seller["reasons"])


def test_unnotified_order_waits_when_identical_deals_differ_in_task_hash(w):
    deal(w, "svc-erc20-timed", taskHash="0x" + "01" * 32)
    second = deal(w, "svc-erc20-timed", taskHash="0x" + "02" * 32)
    p = w.ctl("buyer", "place", {"offerId": second, "notify": False})
    found = [o for o in w.ctl("seller", "scan", {})["orders"] if o["orderId"] == p["orderId"]]
    assert found and not found[0]["accepted"] and "taskHash" in found[0]["reasons"][0], found
    assert chain_order(w, p["orderId"]).state == 0
    n = w.ctl("buyer", "notify", {"orderId": p["orderId"]})
    assert n["notified"], n
    assert chain_order(w, p["orderId"]).state == 1
    assert next(o["offerId"] for o in w.ctl("seller", "state")["orders"] if o["orderId"] == p["orderId"]) == second


def test_bids_on_listings_that_differ_only_in_content_hash_do_not_supersede(w):
    w.ctl("buyer", "policy", {"counterPrice": "2500000000000000"})
    b1 = seller_bid(w, price=4 * 10**15)
    assert answer(w, b1)["type"] == "ravenport.offer" and offer_state(w, b1.id) == "valid"
    other = ListingRef(b1.listing.kind, b1.listing.uri, "0x" + "ee" * 32)
    b2 = seller_bid(w, price=4 * 10**15, listing=other)
    assert answer(w, b2)["type"] == "ravenport.decline" and offer_state(w, b2.id) == "declined"
    assert offer_state(w, b1.id) == "valid"
    b3 = seller_bid(w, price=4 * 10**15)
    assert answer(w, b3)["type"] == "ravenport.offer"
    assert offer_state(w, b1.id) == "expired" and offer_state(w, b3.id) == "valid"
    w.ctl("buyer", "policy", {})


def test_an_offer_built_but_not_sent_supersedes_nothing(w):
    first = offer(w, price=5 * 10**14)
    assert first["reply"]["type"] == "ravenport.offer" and offer_state(w, first["offer"]["id"]) == "valid"
    built = offer(w, price=6 * 10**14, send=False)
    assert offer_state(w, first["offer"]["id"]) == "valid"
    a = w.ctl("seller", "accept", {"offerId": first["offer"]["id"]})
    assert a["ok"] and a["deal"] and a["reply"] is None, a
    assert offer_state(w, first["offer"]["id"]) == "deal" and offer_state(w, built["offer"]["id"]) == "valid"
    log = [e for e in w.ctl("buyer", "state")["log"] if e["event"] == "offer.superseded"]
    assert first["offer"]["id"] not in [e["id"] for e in log]


def test_an_offer_whose_nesp_is_not_the_listings_is_not_received(w):
    bad = seller_bid(w, nesp=w.env["contracts"]["token"])
    assert answer(w, bad) is None and bad.id not in received_offer_ids(w)
    log = [e["detail"] for e in w.ctl("buyer", "state")["log"] if e["id"] == bad.id]
    assert log and "settlement.nesp" in log[-1], log
    assert answer(w, seller_bid(w, mid=bad.id)) is not None and bad.id in received_offer_ids(w)


def test_a_message_with_two_offers_is_not_received(w):
    b1, b2 = seller_bid(w), seller_bid(w)
    out = w.post_raw("buyer", two_offer_request(b1, b2))
    assert a2a.ravenport_parts(out["result"]) == []
    assert b1.id not in received_offer_ids(w) and b2.id not in received_offer_ids(w)
    assert answer(w, b1) is not None and b1.id in received_offer_ids(w)


def test_the_standin_seller_follows_the_same_receive_rules(w):
    bad = buyer_offer(w, nesp=w.env["contracts"]["token"])
    assert answer(w, bad, "seller") is None and bad.id not in offer_ids(w, "seller")
    o1, o2 = buyer_offer(w), buyer_offer(w)
    assert a2a.ravenport_parts(w.post_raw("seller", two_offer_request(o1, o2))["result"]) == []
    assert o1.id not in offer_ids(w, "seller") and o2.id not in offer_ids(w, "seller")
    assert answer(w, o1, "seller")["type"] == "ravenport.offer" and o1.id in offer_ids(w, "seller")
    assert answer(w, buyer_offer(w, mid=bad.id), "seller")["type"] == "ravenport.offer"
