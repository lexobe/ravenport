"""The buyer against the real NESPCore and Ravenport proxy, with the spec-written stand-in seller and bidder.

Needs anvil, the built contracts and PILOT_ROOT (the checkout holding out/, .nesp/ and cli/). Starts a fresh
devchain on port 18745 in buyer/.selftest and drives every party through its control API, as the runner does.
"""

import json
import os
import time

import pytest

from buyer import a2a
from buyer.chain import Rpc, abi_calldata
from buyer.model import Accept, Agent, Decline
from buyer.tests.world import ROOT, World

PRICE = {"svc-eth": 10**15, "svc-erc20": 5 * 10**18, "svc-long": 10**15}


@pytest.fixture(scope="module")
def w():
    world = World.fresh(ROOT / "buyer" / ".selftest")
    for role in ("seller", "bidder", "buyer"):
        world.start(role)
    yield world
    world.close()


@pytest.fixture(autouse=True)
def calm_gas(w):
    w.calm_gas_oracle()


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
    assert w.ctl("buyer", "digest", {"decline": decline})["digest"] == w.ctl("seller", "digest", {"decline": decline})["digest"]


def test_svc_eth_deal_is_created_registered_notified_and_accepted(w):
    oid = deal(w)
    p = w.ctl("buyer", "place", {"offerId": oid})
    assert p["ok"] and p["notified"], p
    assert chain_order(w, p["orderId"]).state == 1
    assert buyer_order(w, p["orderId"])["status"] == "executing"


def test_svc_erc20_without_agent(w):
    r = offer(w, "svc-erc20", withAgent=False)
    assert r["deal"] and r["offer"]["from"] is None and r["offer"]["terms"]["clientAgent"] is None
    p = w.ctl("buyer", "place", {"offerId": r["offer"]["id"]})
    assert p["ok"] and p["notified"], p
    o = chain_order(w, p["orderId"])
    assert o.state == 1 and o.tokenAddr == w.env["contracts"]["token"].lower() and o.escrow == PRICE["svc-erc20"]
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
    forged = Decline("0x" + os.urandom(32).hex(), Agent.parse(w.agent("seller"), "s"), r["offer"]["id"], "0x" + "11" * 65)
    out = w.post_raw("buyer", a2a.request(forged.wire(), "ctx-forged"))
    assert a2a.ravenport_part(out["result"]) is None
    assert offer_state(w, r["offer"]["id"]) == "valid"
    log = w.ctl("buyer", "state")["log"]
    assert any(e["id"] == forged.id and e["event"] == "not-received" for e in log)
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
    bad = Accept("0x" + os.urandom(32).hex(), Agent.parse(w.agent("seller"), "s"), counter["id"], "0x" + "22" * 65)
    body = a2a.request(bad.wire(), "ctx-bad")
    first = a2a.ravenport_part(w.post_raw("buyer", body)["result"])
    assert first["type"] == "ravenport.decline" and first["replyTo"] == bad.id
    again = a2a.ravenport_part(w.post_raw("buyer", body)["result"])
    assert again["type"] == "ravenport.decline" and again["replyTo"] == bad.id

    reused = Accept(counter["id"], Agent.parse(w.agent("seller"), "s"), counter["id"], "0x" + "22" * 65)
    assert a2a.ravenport_part(w.post_raw("buyer", a2a.request(reused.wire(), "ctx-reuse"))["result"]) is None
    a = w.ctl("seller", "accept", {"offerId": counter["id"]})
    assert a["deal"] and a["reply"] is None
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
    before = w.order_count()
    with pytest.raises(Exception):
        w.ctl("buyer", "place", {"offerId": oid, "crash": "after-send:create"})
    assert w.procs["buyer"].wait(30) == 86
    w.stop("buyer")
    w.start("buyer")
    done = w.ctl("buyer", "resume", {})
    assert done["ok"], done
    placed = [d for d in done["done"] if d.get("what") == "place"]
    assert len(placed) == 1 and placed[0]["notified"], done
    assert w.order_count() == before + 1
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
    other = offer(w, "svc-erc20", send=False)["offer"]["listing"]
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
    before = w.order_count()
    assert w.send_tx(key, w.env["contracts"]["nesp"], data)["status"] == "0x1"
    assert w.order_count() == before + 1
    done = w.ctl("buyer", "resume", {})["done"]
    assert str(before) not in [d.get("orderId") for d in done]
    assert str(before) not in [o["orderId"] for o in w.ctl("buyer", "state")["orders"]]


def test_svc_long_is_refused_unless_forced(w):
    oid = deal(w, "svc-long")
    refused = w.ctl("buyer", "place", {"offerId": oid})
    assert not refused["ok"] and "2^48" in refused["error"]
    p = w.ctl("buyer", "place", {"offerId": oid, "force": True})
    assert p["ok"] and p["notified"] and chain_order(w, p["orderId"]).state == 0
    seller = next(o for o in w.ctl("seller", "state")["orders"] if o["orderId"] == p["orderId"])
    assert any("overflow" in r for r in seller["reasons"])
