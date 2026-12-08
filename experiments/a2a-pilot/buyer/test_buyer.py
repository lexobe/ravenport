"""Buyer self-test on a private anvil (port 8547) with the stand-in seller and bidder.

Run from experiments/a2a-pilot/: .venv/bin/python -m pytest buyer/test_buyer.py -v
"""

import json
import os
import pathlib
import signal
import subprocess
import time

import pytest

import transport
from buyer.eip712 import AUTH, domain_separator, hexbytes, keccak, typed_digest
from buyer.party import DEMAND, SERVICE, Buyer, Reject, auth_values, rand32
from buyer.rpc import AUTH_TUPLE, ORDER_PLACED, topic
from buyer.standin import PRICE, StandInSeller, bid

HERE = pathlib.Path(__file__).resolve().parent
ENV = HERE / "dev-env.json"
ZERO = "0x" + "00" * 20


@pytest.fixture(scope="module")
def world():
    subprocess.run(["sh", "harness/devchain.sh", "8547", "8911,8912,8921", str(ENV)], cwd=HERE.parent, check=True,
                   capture_output=True)
    env = json.loads(ENV.read_text())
    seller, buyer = StandInSeller(env), Buyer(env)
    servers = [transport.serve(seller.port, seller.handle), transport.serve(buyer.port, buyer.handle)]
    yield env, buyer, seller
    for s in servers:
        s.shutdown()
        s.server_close()
    os.kill(int(pathlib.Path(str(ENV) + ".anvil.pid").read_text()), signal.SIGTERM)


def ctl(env, op, body=None):
    url = env["parties"]["buyer"]["baseUrl"] + "/control/" + op
    status, raw = transport.request("POST", url, json.dumps(body or {}).encode(), sender="test")
    return json.loads(raw)


def seller_agent(env):
    return {"agentRegistry": f"eip155:{env['chainId']}:{env['contracts']['identityRegistry']}",
            "agentId": env["parties"]["seller"]["agentId"]}


def deal_on(env, price=PRICE):
    out = ctl(env, "offer", {"agent": seller_agent(env), "price": str(price), "expiresIn": 60})
    assert out["ok"], out
    return out


def nesp_state(buyer, order_id):
    return buyer.order_state(int(order_id))["state"]


def test_own_registration_and_demand_verify(world):
    env, buyer, _ = world
    listing = buyer.discover(buyer.agent, DEMAND)  # tokenURI -> registration.json -> entry signature -> document
    assert listing["contentHash"] == buyer.demand_hash == "0x" + keccak(buyer.demand_bytes).hex()
    assert listing["endpoint"] == buyer.base + "/a2a"
    regfile = json.loads(buyer.registration_bytes)
    assert regfile["registrations"][0]["agentRegistry"].endswith(env["contracts"]["identityRegistry"])  # EIP-55 kept


def test_auth_digest_equals_chain(world):
    env, buyer, _ = world
    offer = {"terms": {"nesp": f"eip155:{env['chainId']}:{buyer.nesp}", "token": ZERO, "price": "1", "dueSec": 0,
                       "revSec": 7, "disSec": 2 ** 48 - 1, "client": buyer.wallet, "contractor": "0x" + "ab" * 20},
             "listing": {"kind": SERVICE, "uri": "https://example.com/é", "contentHash": "0x" + "11" * 32}}
    nonce = rand32()
    values = auth_values(0, buyer.agent, offer, nonce)
    mine = typed_digest(domain_separator(env["chainId"], buyer.ravenport), AUTH, values)
    arg = tuple(hexbytes(values[n]) if t == "bytes32" else values[n] for t, n in AUTH[1])
    chain = buyer.rpc.view(buyer.ravenport, "authDigest(" + AUTH_TUPLE + ")", [AUTH_TUPLE], [arg], ["bytes32"])[0]
    assert mine == chain
    assert buyer.auth_digest(0, buyer.agent, offer, nonce) == chain


@pytest.mark.parametrize("tamper,reason", [
    ("contentHash", "do not hash to the entry's contentHash"),
    ("signature", "entry signature is not the owner's"),
    ("backlink", "do not point back to the agent"),
])
def test_seller_listing_checks(world, tamper, reason):
    env, buyer, seller = world
    assert buyer.discover(seller_agent(env), SERVICE)["uri"] == seller.uri
    seller.tamper = tamper
    seller.publish()
    try:
        with pytest.raises(Reject, match=reason):
            buyer.discover(seller_agent(env), SERVICE)
    finally:
        seller.tamper = None
        seller.publish()


def test_service_order_offer_place_approve(world):
    env, buyer, seller = world
    out = deal_on(env)
    assert out["reply"]["type"] == "ravenport.accept"
    oid = out["offer"]["id"]
    placed = ctl(env, "place", {"offerId": oid})
    assert placed["ok"] and placed["placed"], placed
    assert "one order per deal" in ctl(env, "place", {"offerId": oid})["error"]
    receipt = buyer.rpc.call("eth_getTransactionReceipt", placed["txHash"])
    log = next(lg for lg in receipt["logs"] if lg["topics"][0] == topic(ORDER_PLACED))
    assert int(log["topics"][2], 16) == buyer.agent_id and int(log["topics"][3], 16) == int(seller.agent["agentId"])
    order = buyer.orders[placed["orderId"]]
    assert order["orderPlaced"]["clientRegistry"] == order["orderPlaced"]["contractorRegistry"] == buyer.registry
    assert order["orderPlaced"]["clientOwner"] == buyer.owner and order["orderCreatedFor"]
    assert buyer.order_state(int(placed["orderId"]))["escrow"] == str(PRICE)
    assert nesp_state(buyer, placed["orderId"]) == "Executing"  # the stand-in accepted on ravenport.placed
    seller.nesp_call("markReady", int(placed["orderId"]))
    assert ctl(env, "approve", {"orderId": placed["orderId"]})["state"] == "Settled"


def test_counter_offer_accepted(world):
    env, buyer, _ = world
    out = deal_on(env, price=PRICE // 2)
    counter = out["reply"]
    assert counter["type"] == "ravenport.offer" and counter["replyTo"] == out["offer"]["id"]
    acc = ctl(env, "accept", {"offerId": counter["id"]})
    assert acc["ok"] and acc["reply"] is None, acc
    assert counter["id"] in buyer.deals
    placed = ctl(env, "place", {"offerId": counter["id"]})
    assert placed["ok"] and nesp_state(buyer, placed["orderId"]) == "Executing", placed


def test_expired_offer_and_forced_accept(world):
    env, buyer, seller = world
    out = ctl(env, "offer", {"agent": seller_agent(env), "price": str(PRICE), "expiresIn": -5})
    assert out["reply"]["type"] == "ravenport.decline"
    seller.counter_expires_in = 1
    counter = deal_on(env, price=PRICE // 3)["reply"]
    seller.counter_expires_in = 60
    time.sleep(2.2)
    refused = ctl(env, "accept", {"offerId": counter["id"]})
    assert not refused["ok"] and "expired" in refused["error"]
    forced = ctl(env, "accept", {"offerId": counter["id"], "force": True})
    assert forced["ok"] and forced["reply"]["type"] == "ravenport.decline"
    assert counter["id"] not in buyer.deals
    assert not ctl(env, "place", {"offerId": counter["id"]})["ok"]
    rogue = ctl(env, "place", {"offerId": counter["id"], "force": True})  # the counter's auth, never accepted
    assert rogue["ok"], rogue
    assert nesp_state(buyer, rogue["orderId"]) == "Initialized"  # the stand-in has no deal, so it does not accept


def test_lower_amount_is_placed_and_refused(world):
    env, buyer, _ = world
    oid = deal_on(env)["offer"]["id"]
    placed = ctl(env, "place", {"offerId": oid, "amount": str(PRICE - 1)})
    assert placed["ok"] and nesp_state(buyer, placed["orderId"]) == "Initialized"
    assert not buyer.orders[placed["orderId"]]["checks"][-1]["ok"]  # the amount check is recorded, not blocking


def test_bids_on_demand(world):
    env, buyer, _ = world
    offer, reply = bid(env, 2 * PRICE, 60)
    assert reply["type"] == "ravenport.accept", reply
    placed = ctl(env, "place", {"offerId": offer["id"]})
    assert placed["ok"] and placed["placed"] is False and placed["reply"] is None, placed
    ev = buyer.orders[placed["orderId"]]["orderPlaced"]
    assert ev["contractorRegistry"] == ZERO and ev["listingKind"] == DEMAND and ev["listingHash"] == buyer.demand_hash
    assert nesp_state(buyer, placed["orderId"]) == "Initialized"  # the bidder would call acceptOrder itself
    assert ctl(env, "policy", {"maxPrice": str(PRICE)})["ok"]
    assert bid(env, 2 * PRICE, 60)[1]["type"] == "ravenport.decline"  # above maxPrice now
    assert ctl(env, "policy", {"maxPrice": str(3 * PRICE)})["ok"]
    expired = bid(env, PRICE, -1)[1]
    assert expired["type"] == "ravenport.decline" and "expired" in expired["reason"]
    tampered = bid(env, PRICE, 60, tamper=True)[1]
    assert tampered["type"] == "ravenport.decline" and "dealSig" in tampered["reason"]


def test_supersede_and_state(world):
    env, buyer, _ = world
    first = deal_on(env, price=PRICE // 4)["offer"]["id"]
    second = deal_on(env, price=PRICE // 5)["offer"]["id"]
    status, raw = transport.request("GET", env["parties"]["buyer"]["baseUrl"] + "/control/state", sender="test")
    st = json.loads(raw)
    states = {o["id"]: o["state"] for o in st["offers"]}
    assert states[first] == "superseded" and states[second] == "valid"
    assert any(e["decision"] == "treated as not received" and "dealSig" in e["reason"] for e in st["log"])
    assert all("checks" in o for o in st["orders"] if "offerId" in o)


def test_dispute_then_forfeit(world):
    env, buyer, _ = world
    oid = deal_on(env)["offer"]["id"]
    order_id = ctl(env, "place", {"offerId": oid})["orderId"]
    assert ctl(env, "dispute", {"orderId": order_id})["state"] == "Disputing"
    early = ctl(env, "forfeit", {"orderId": order_id})
    assert not early["ok"] and "NESP." in early["error"], early
    buyer.rpc.call("evm_increaseTime", 601)
    buyer.rpc.call("evm_mine")
    assert ctl(env, "forfeit", {"orderId": order_id})["state"] == "Forfeited"
    assert ctl(env, "withdraw", {"token": ZERO}) == {"ok": True, "amount": "0", "txHash": None}
    unaccepted = next(o for o in buyer.orders.values() if nesp_state(buyer, o["orderId"]) == "Initialized"
                      and o["amount"] != "0")
    buyer.rpc.transact(buyer.wallet_key, buyer.nesp, buyer.nespi.calldata("cancelOrder", [int(unaccepted["orderId"])]))
    w = ctl(env, "withdraw", {"token": ZERO})
    assert w["ok"] and w["amount"] == unaccepted["amount"], w
