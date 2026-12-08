"""The runner's scenarios that the seller can reach alone, against the real NESPCore and Ravenport proxy.

Tests run in file order and share one chain; each builds its own deal, so they do not depend on each other's
orders. The seller and bidder run as real processes; the buyer is seller/standin.py.
"""

import os
import time
from dataclasses import replace

import pytest

from seller.codec import Accept, AgentRef, NespRef, hx, parse_message
from seller.eip712 import REPLY_TO_ACCEPT, REPLY_TO_OFFER, deal_digest, decline_digest

ETH_PRICE = 10**15


@pytest.fixture(scope="module")
def ctx(env, seller, buyer):
    reg = env["contracts"]["identityRegistry"].lower()
    seller.ctl("policy", {})
    return {"agent": AgentRef(env["chainId"], reg, 1), "buyer_agent": AgentRef(env["chainId"], reg, 0),
            "endpoint": seller.base + "/a2a", "svc": lambda n: f"{seller.base}/listings/{n}.json"}


def deal_at_price(buyer, ctx, name="svc-eth", price=ETH_PRICE, **kw) -> str:
    r = buyer.offer(ctx["agent"], ctx["svc"](name), price, **kw)
    assert r["reply"] and r["reply"]["type"] == "ravenport.accept" and r["deal"], r["reply"]
    return r["offer"]["id"]


def bound_roles(env, buyer, order_id):
    return [(b.role, b.agent_id, b.wallet) for b in
            buyer.chain.agent_bounds(env["contracts"]["ravenport"].lower(), buyer.nesp, order_id)]


def test_01_service_eth_with_agent(env, seller, buyer, ctx):
    oid_offer = deal_at_price(buyer, ctx)
    oid = buyer.place(oid_offer, ctx["endpoint"])
    o = seller.wait_order(oid)
    assert o["status"] == "accepted" and o["offerId"] == oid_offer, o
    assert buyer.chain.order(buyer.nesp, oid).state == 1
    assert (1, 1, seller.ctl("state")["wallet"]) in bound_roles(env, buyer, oid)
    offer = next(x for x in seller.ctl("state")["offers"] if x["id"] == oid_offer)
    assert offer["state"] == "deal" and offer["sentByMe"] is False
    want = hx(deal_digest(parse_message(buyer.offers[oid_offer]["offer"].json())))
    assert seller.ctl("digest", {"offer": buyer.offers[oid_offer]["offer"].json()})["digest"] == want
    for t in (REPLY_TO_OFFER, REPLY_TO_ACCEPT):
        got = seller.ctl("digest", {"decline": {"replyTo": oid_offer}, "replyType": t})["digest"]
        assert got == hx(decline_digest(oid_offer, t))


def test_02_service_erc20_without_agent(env, seller, buyer, ctx):
    offer_id = deal_at_price(buyer, ctx, "svc-erc20-timed", 5 * 10**18, with_agent=False)
    oid = buyer.place(offer_id, ctx["endpoint"])
    o = seller.wait_order(oid)
    assert o["status"] == "accepted", o
    order = buyer.chain.order(buyer.nesp, oid)
    assert order.token == env["contracts"]["token"].lower() and (order.due, order.rev, order.dis) == (7200, 7200, 1200)
    assert buyer.chain.registration(env["contracts"]["ravenport"], buyer.nesp, oid).client_registry == "0x" + "00" * 20


def test_02b_no_deal_on_zero_window_listing(seller, buyer, ctx):
    r = buyer.offer(ctx["agent"], ctx["svc"]("svc-erc20"), 5 * 10**18, with_agent=False)  # terms copy windows 0
    assert r["reply"] is None and not r["deal"]
    assert r["offer"]["id"] not in {x["id"] for x in seller.ctl("state")["offers"]}         # not received
    r = buyer.offer(ctx["agent"], ctx["svc"]("svc-erc20"), 5 * 10**18, with_agent=False, due=7200, rev=7200, dis=1200)
    assert r["reply"]["type"] == "ravenport.decline" and "windows" in r["reply"]["reason"], r["reply"]


def test_03_bid_on_demand_counter_then_accept(env, seller, buyer, ctx):
    buyer.max_price, buyer.counter_price = 3 * 10**15, 3 * 10**15
    r = seller.ctl("bid", {"agent": ctx["buyer_agent"].json(), "price": str(4 * 10**15), "expiresIn": 60})
    assert r["ok"] and not r["deal"] and r["reply"]["type"] == "ravenport.offer", r
    counter = r["reply"]["id"]
    a = seller.ctl("accept", {"offerId": counter})
    assert a["ok"] and a["deal"] and a["reply"] is None, a
    assert buyer.offers[counter]["status"] == "deal"
    oid = buyer.place(counter, ctx["endpoint"])
    assert seller.wait_order(oid)["status"] == "accepted"
    assert (1, 1, seller.ctl("state")["wallet"]) in bound_roles(env, buyer, oid)
    # a counter the seller declines through the control op reaches the buyer as a valid decline
    r = seller.ctl("bid", {"agent": ctx["buyer_agent"].json(), "price": str(4 * 10**15), "expiresIn": 60})
    d = seller.ctl("decline", {"offerId": r["reply"]["id"], "reason": "no"})
    assert d["ok"] and buyer.offers[r["reply"]["id"]]["status"] == "declined", d


def test_04_bidder_without_agent_finds_order_by_scan(env, bidder, buyer, ctx):
    buyer.max_price, buyer.counter_price = 3 * 10**15, None
    r = bidder.ctl("bid", {"agent": ctx["buyer_agent"].json(), "price": str(2 * 10**15), "expiresIn": 60,
                           "withAgent": False})
    assert r["ok"] and r["deal"] and r["offer"]["from"] is None and r["offer"]["terms"]["contractorAgent"] is None, r
    oid = buyer.place(r["offer"]["id"], None, notify=False)
    mine = next(x for x in bidder.ctl("scan")["orders"] if x["orderId"] == str(oid))
    assert mine["accepted"], mine
    assert bound_roles(env, buyer, oid) == [(0, 0, buyer.wallet)]


def test_05_low_offer_countered_then_accepted(seller, buyer, ctx):
    r = buyer.offer(ctx["agent"], ctx["svc"]("svc-eth"), ETH_PRICE // 2)
    assert r["reply"]["type"] == "ravenport.offer" and r["reply"]["terms"]["price"] == str(ETH_PRICE)
    assert r["reply"]["replyTo"] == r["offer"]["id"]
    counter = r["reply"]["id"]
    assert buyer.accept(counter, ctx["endpoint"])["deal"]
    oid = buyer.place(counter, ctx["endpoint"])
    assert seller.wait_order(oid)["status"] == "accepted"


def test_06_declines(seller, buyer, ctx):
    owner = buyer.chain.owner_of(ctx["agent"])
    seller.ctl("policy", {"onLow": "decline"})
    r = buyer.offer(ctx["agent"], ctx["svc"]("svc-eth"), ETH_PRICE // 2)
    d = r["reply"]
    assert d["type"] == "ravenport.decline" and d["replyTo"] == r["offer"]["id"]
    assert buyer.chain.signature_valid(owner, decline_digest(d["replyTo"], REPLY_TO_OFFER), bytes.fromhex(d["sig"][2:]))

    seller.ctl("policy", {"counterExpiresIn": 2})
    r = buyer.offer(ctx["agent"], ctx["svc"]("svc-eth"), ETH_PRICE // 2)
    time.sleep(3.2)
    a = buyer.accept(r["reply"]["id"], ctx["endpoint"])
    assert not a["deal"] and a["reply"]["replyTo"] == a["accept"]["id"]
    ctx["expired_accept"] = a

    seller.ctl("policy", {})
    r = buyer.offer(ctx["agent"], ctx["svc"]("svc-eth"), ETH_PRICE // 2)
    buyer.decline(r["reply"]["id"], ctx["endpoint"])
    a = buyer.accept(r["reply"]["id"], ctx["endpoint"])
    assert not a["deal"] and a["reply"]["type"] == "ravenport.decline"
    assert {x["id"]: x["state"] for x in seller.ctl("state")["offers"]}[r["reply"]["id"]] == "declined"

    r = buyer.offer(ctx["agent"], ctx["svc"]("svc-eth"), ETH_PRICE // 2)
    buyer.decline(r["reply"]["id"], ctx["endpoint"], bad_sig=True)
    buyer.decline(r["reply"]["id"], ctx["endpoint"], reply_type=REPLY_TO_ACCEPT)  # signed as declining an accept
    assert {x["id"]: x["state"] for x in seller.ctl("state")["offers"]}[r["reply"]["id"]] == "valid"
    a = buyer.accept(r["reply"]["id"], ctx["endpoint"])
    assert a["deal"] and a["reply"] is None
    ctx["deal_accept"] = a
    ctx["deal_offer_body"] = r["body"]


def test_07_replays(seller, buyer, ctx):
    url = ctx["endpoint"]
    assert buyer.post(url, body=ctx["deal_offer_body"])[1] == []              # an offer: not received, no reply
    assert buyer.post(url, body=ctx["deal_accept"]["body"])[1] == []          # deal accept: no decline
    first = ctx["expired_accept"]["reply"]
    again = buyer.post(url, body=ctx["expired_accept"]["body"])[1]            # declined accept: decline again
    assert again == [first], again
    offer_id = ctx["deal_accept"]["accept"]["replyTo"]
    fake = {**ctx["deal_accept"]["accept"], "id": offer_id}                   # accept carrying an offer's id
    assert buyer.post(url, [fake])[1] == []
    stray = {**ctx["deal_accept"]["accept"], "id": hx(os.urandom(32)), "replyTo": hx(os.urandom(32))}
    assert buyer.post(url, [stray])[1] == []                                  # accept of no offer of ours: no decline


def test_07a_accept_answered_by_offer_state(seller, buyer, ctx):
    """negotiation §5 (9331f7c): a bad accept sent first fixes nothing; valid accepts are answered by the offer's state."""
    url = ctx["endpoint"]
    counter = buyer.offer(ctx["agent"], ctx["svc"]("svc-eth"), ETH_PRICE // 2)["reply"]["id"]
    o = buyer.offers[counter]["offer"]
    real = Accept(hx(os.urandom(32)), o.id, o.terms.client_agent, buyer.my_sig(deal_digest(o))).json()
    assert buyer.post(url, [{**real, "dealSig": "0x" + "11" * 65}])[1] == []      # forged copy first: silence
    assert buyer.post(url, [{**real, "id": hx(os.urandom(32)), "from": None}])[1] == []  # wrong from: silence
    assert {x["id"]: x["state"] for x in seller.ctl("state")["offers"]}[counter] == "valid"
    assert buyer.post(url, [real])[1] == []                                     # the real accept: deal
    copy = {**real, "id": hx(os.urandom(32))}
    assert buyer.post(url, [copy])[1] == []                                     # copy under a fresh id: same deal
    assert {x["id"]: x["state"] for x in seller.ctl("state")["offers"]}[counter] == "deal"
    # bc57626: every accept answered takes its id (deal, same deal, declined); an offer reusing one is not received
    for taken in (real["id"], copy["id"], ctx["expired_accept"]["accept"]["id"]):
        fresh = parse_message(buyer.offer(ctx["agent"], ctx["svc"]("svc-eth"), ETH_PRICE, send=False)["offer"])
        reused = buyer._signed(replace(fresh, id=taken, deal_sig=b""))
        assert buyer.post(url, [reused.json()])[1] == []
        log = [e for e in seller.ctl("state")["log"] if e["id"] == taken]
        assert log[-1]["event"] == "offer-not-received" and log[-1]["detail"].startswith("id "), log


def test_07d_other_content_hash_is_another_listing(seller, buyer, ctx):
    """negotiation §2 (bc57626): same listing = kind, uri and contentHash; another version supersedes nothing."""
    first = buyer.offer(ctx["agent"], ctx["svc"]("svc-eth"), ETH_PRICE // 2)
    assert first["reply"]["type"] == "ravenport.offer"                         # countered
    other = buyer.offer(ctx["agent"], ctx["svc"]("svc-eth"), ETH_PRICE // 2, content_hash=hx(os.urandom(32)))
    assert other["reply"]["type"] == "ravenport.decline" and "listing version" in other["reply"]["reason"], other
    states = {x["id"]: x["state"] for x in seller.ctl("state")["offers"]}
    assert states[first["offer"]["id"]] == "valid" and states[first["reply"]["id"]] == "valid"
    assert states[other["offer"]["id"]] == "declined"


def test_07e_terms_nesp_must_be_the_listings(env, seller, buyer, ctx):
    """negotiation §3.2 (bc57626): terms.nesp other than settlement.nesp is a format error: silence, no record."""
    r = buyer.offer(ctx["agent"], ctx["svc"]("svc-eth"), ETH_PRICE, nesp=NespRef(env["chainId"], "0x" + "11" * 20))
    assert r["reply"] is None and not r["deal"]
    state = seller.ctl("state")
    assert r["offer"]["id"] not in {x["id"] for x in state["offers"]}
    log = [e for e in state["log"] if e["id"] == r["offer"]["id"]]
    assert log[-1]["event"] == "offer-not-received" and log[-1]["detail"].startswith("format: terms.nesp"), log


def test_07f_one_ravenport_message_per_a2a_message(seller, buyer, ctx):
    """negotiation §6 (bc57626): two offers in one Message are both not received; either alone is."""
    a = buyer.offer(ctx["agent"], ctx["svc"]("svc-eth"), ETH_PRICE, send=False)
    b = buyer.offer(ctx["agent"], ctx["svc"]("svc-erc20-timed"), 5 * 10**18, with_agent=False, send=False)
    assert buyer.post(a["endpoint"], [a["offer"], b["offer"]])[1] == []
    ids = {x["id"] for x in seller.ctl("state")["offers"]}
    assert a["offer"]["id"] not in ids and b["offer"]["id"] not in ids
    replies = buyer.post(a["endpoint"], [a["offer"]])[1]
    assert [m["type"] for m in replies] == ["ravenport.accept"], replies


def test_07b_failed_message_takes_no_id(seller, buyer, ctx):
    """f7a2acf: a copy that fails the checks first does not block the real offer; a wrong `from` is a format error."""
    r = buyer.offer(ctx["agent"], ctx["svc"]("svc-eth"), ETH_PRICE, send=False)
    forged = {**r["offer"], "from": None}
    assert buyer.post(r["endpoint"], [forged])[1] == []
    log = [e for e in seller.ctl("state")["log"] if e["id"] == r["offer"]["id"]]
    assert log[-1]["event"] == "offer-not-received" and log[-1]["detail"].startswith("format: from"), log
    replies = buyer.post(r["endpoint"], body=r["envelope"])[1]
    assert [m["type"] for m in replies] == ["ravenport.accept"], replies


def test_07c_supersede_by_wallets(seller, buyer, ctx):
    """f7a2acf: the buyer with and without its agent is one counterparty, so the second counter replaces the first."""
    first = buyer.offer(ctx["agent"], ctx["svc"]("svc-eth"), ETH_PRICE // 2)
    second = buyer.offer(ctx["agent"], ctx["svc"]("svc-eth"), ETH_PRICE // 2, with_agent=False)
    states = {x["id"]: x["state"] for x in seller.ctl("state")["offers"]}
    assert states[first["reply"]["id"]] == "expired" and states[second["reply"]["id"]] == "valid"
    assert states[first["offer"]["id"]] == "expired"                          # the buyer's own earlier offer too


def test_08_escrow_top_ups(env, seller, buyer, ctx):
    # no client agent and a price of their own: no leftover deal of earlier tests can match these orders
    price = ETH_PRICE + 1
    offer_id = deal_at_price(buyer, ctx, price=price, with_agent=False)
    oid = buyer.place(offer_id, ctx["endpoint"], notify=False)
    buyer.top_up(oid, 1, env["stranger"]["key"])
    c = seller.ctl("check", {"orderId": str(oid)})
    assert c["accepted"] and c["offerId"] == offer_id, c

    price = ETH_PRICE + 2
    offer_id = deal_at_price(buyer, ctx, price=price, with_agent=False)
    oid = buyer.place(offer_id, ctx["endpoint"], amount=price // 2)
    o = seller.wait_order(oid)
    assert o["status"] == "waiting" and any(r.startswith("escrow:") for r in o["reasons"]), o
    buyer.top_up(oid, price - price // 2, env["stranger"]["key"])
    assert seller.ctl("check", {"orderId": str(oid)})["accepted"]


def test_08b_order_without_notice_maps_to_earliest_deal(seller, buyer, ctx):
    """negotiation §3.5 (c162e25): identical deals with no order yet; the order goes to the earliest."""
    price = ETH_PRICE + 3
    first, second = (deal_at_price(buyer, ctx, price=price, with_agent=False) for _ in range(2))
    oid = buyer.place(second, ctx["endpoint"], notify=False)
    c = seller.ctl("check", {"orderId": str(oid)})
    assert c["accepted"] and c["offerId"] == first, c
    oid = buyer.place(first, ctx["endpoint"], notify=False)
    c = seller.ctl("check", {"orderId": str(oid)})
    assert c["accepted"] and c["offerId"] == second, c


def test_08c_different_task_hashes_wait_for_the_notice(seller, buyer, ctx):
    """negotiation §3.5 (f7a2acf): matching deals whose taskHash differ are not mapped by the seller."""
    price = ETH_PRICE + 4
    first, second = (deal_at_price(buyer, ctx, price=price, with_agent=False, task_hash=hx(os.urandom(32)))
                     for _ in range(2))
    oid = buyer.place(second, ctx["endpoint"], notify=False)
    c = seller.ctl("check", {"orderId": str(oid)})
    assert not c["accepted"] and c["reasons"][0].startswith("task:"), c
    assert seller.order(oid)["status"] == "waiting"
    buyer.notify(second, oid, ctx["endpoint"])
    o = seller.wait_order(oid, statuses=("accepted", "refused"))
    assert o["status"] == "accepted" and o["offerId"] == second, o
    oid = buyer.place(first, ctx["endpoint"], notify=False)                   # now the only free deal
    c = seller.ctl("check", {"orderId": str(oid)})
    assert c["accepted"] and c["offerId"] == first, c


def test_09_two_orders_for_one_deal(seller, buyer, ctx):
    offer_id = deal_at_price(buyer, ctx)
    first = buyer.place(offer_id, ctx["endpoint"])
    second = buyer.place(offer_id, ctx["endpoint"])
    assert seller.wait_order(first)["status"] == "accepted"
    o = seller.wait_order(second)
    assert o["status"] == "refused" and any(r.startswith("one-order:") for r in o["reasons"]), o


def test_10_registered_late(seller, buyer, ctx):
    offer_id = deal_at_price(buyer, ctx)
    oid = buyer.create(offer_id)
    mine = next(x for x in seller.ctl("scan")["orders"] if x["orderId"] == str(oid))
    assert not mine["accepted"] and any(r.startswith("registered:") for r in mine["reasons"]), mine
    buyer.register(offer_id, oid)
    buyer.notify(offer_id, oid, ctx["endpoint"])
    assert seller.wait_order(oid, ("accepted", "refused"))["status"] == "accepted"


def test_11_crash_after_bind_then_resume(env, seller, buyer, ctx):
    seller.ctl("policy", {"crash": "after-send:bind"})
    offer_id = deal_at_price(buyer, ctx)
    oid = buyer.place(offer_id, ctx["endpoint"])
    assert seller.p.wait(timeout=60) == 86
    assert buyer.chain.registration(env["contracts"]["ravenport"], buyer.nesp, oid).contractor_bound
    assert buyer.chain.order(buyer.nesp, oid).state == 0
    seller.start()
    done = seller.ctl("resume")["done"]
    assert any(d.get("orderId") == str(oid) and d.get("accepted") for d in done), done
    assert buyer.chain.order(buyer.nesp, oid).state == 1


def refused_with(seller, oid, *codes):
    c = seller.ctl("check", {"orderId": str(oid)})
    assert not c["accepted"] and all(any(r.startswith(code + ":") for r in c["reasons"]) for code in codes), c
    return c


def test_12_cancelled_after_registration(seller, buyer, ctx):
    offer_id = deal_at_price(buyer, ctx)
    oid = buyer.place(offer_id, ctx["endpoint"], notify=False)
    buyer.cancel(oid)
    refused_with(seller, oid, "state")


def test_13_other_listing_registered(seller, buyer, ctx):
    offer_id = deal_at_price(buyer, ctx)
    other = {**buyer.offers[offer_id]["offer"].listing.json(), "uri": ctx["svc"]("svc-long")}
    oid = buyer.place(offer_id, ctx["endpoint"], listing=other)
    o = seller.wait_order(oid)
    assert o["status"] == "refused" and any(r.startswith("listing:") for r in o["reasons"]), o
    refused_with(seller, oid, "listing")


def test_14_windows_differ_and_fee_order(env, seller, buyer, ctx):
    offer_id = deal_at_price(buyer, ctx)
    oid = buyer.place(offer_id, ctx["endpoint"], windows=(7200, 3600, 600))
    assert seller.wait_order(oid)["status"] == "refused"
    refused_with(seller, oid, "windows")

    offer_id = deal_at_price(buyer, ctx)
    oid = buyer.create_with_fee(offer_id, buyer.wallet, 0)  # a non-zero feeBps needs a NESP fee validator
    buyer.notify(offer_id, oid, ctx["endpoint"], tx_hash="0x" + "11" * 32)
    assert seller.wait_order(oid)["status"] == "refused"
    refused_with(seller, oid, "fee", "registered")


def test_15_long_windows_overflow(seller, buyer, ctx):
    offer_id = deal_at_price(buyer, ctx, "svc-long")
    oid = buyer.place(offer_id, ctx["endpoint"])
    assert seller.wait_order(oid)["status"] == "refused"
    refused_with(seller, oid, "overflow")


def test_16_state_record_shape(seller):
    s = seller.ctl("state")
    assert s["role"] == "seller" and s["offers"] and s["orders"] and s["log"]
    assert set(s["offers"][0]) >= {"id", "sentByMe", "state", "listingUri", "price", "replyTo"}
    assert set(s["orders"][0]) >= {"orderId", "offerId", "status", "reasons"}
    assert set(s["log"][0]) == {"t", "event", "id", "detail"}
    assert {o["state"] for o in s["offers"]} <= {"valid", "deal", "declined", "expired"}
