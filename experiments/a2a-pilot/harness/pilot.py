"""Run the A2A pilot: start anvil and the three party processes, play every scenario, write the results.

Usage (from experiments/a2a-pilot/): .venv/bin/python harness/pilot.py --out results
Writes OUT/scenarios.json (every check with what was observed), OUT/wire.jsonl (every HTTP exchange,
with a marker line at each scenario start) and OUT/party-state.json (each party's final record).
"""

import argparse
import json
import os
import pathlib
import signal
import subprocess
import sys
import time

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
import transport  # noqa: E402
from chain import Chain, topic  # noqa: E402
from eth_account import Account  # noqa: E402
from crosscheck import crosscheck  # noqa: E402
from metrics import find_ravenport, summarize  # noqa: E402

PILOT = pathlib.Path(__file__).resolve().parents[1]
ANVIL = os.path.expanduser("~/.foundry/bin/anvil")
RPC_PORT = 8545
PRICE = 10**15  # the seller's listing price
ORDER_PLACED = topic("OrderPlaced(uint256,uint256,uint256,address,address,address,address,address,address,"
                     "address,uint8,string,bytes32)")
STATES = ["Initialized", "Executing", "Reviewing", "Disputing", "Settled", "Forfeited", "Cancelled"]


class Party:
    def __init__(self, name: str, base: str):
        self.name, self.base = name, base

    def ctl(self, op: str, **body) -> dict:
        status, raw = transport.request("POST", f"{self.base}/control/{op}", json.dumps(body).encode(), sender="runner")
        out = json.loads(raw) if raw else {}
        out.setdefault("_status", status)
        return out

    def state(self) -> dict:
        return json.loads(transport.request("GET", f"{self.base}/control/state", sender="runner")[1])


class Run:
    def __init__(self, out: pathlib.Path):
        self.out = out
        self.wire = out / "wire.jsonl"
        self.checks: list[dict] = []
        self.scenario = ""
        self.procs: list[subprocess.Popen] = []

    # environment

    def start(self) -> None:
        run_dir = self.out / "run"
        run_dir.mkdir(parents=True, exist_ok=True)
        self.wire.write_text("")
        os.environ["PILOT_WIRE_LOG"] = str(self.wire)
        self.procs.append(subprocess.Popen([ANVIL, "--port", str(RPC_PORT), "--silent"]))
        self.chain = Chain(f"http://127.0.0.1:{RPC_PORT}")
        _wait(lambda: self.chain.rpc("eth_chainId"))
        env_path = run_dir / "env.json"
        subprocess.run([sys.executable, str(PILOT / "harness/setup.py"), "--rpc", self.chain.url, "--out", str(env_path)],
                       check=True, stdout=subprocess.DEVNULL)
        self.env = json.loads(env_path.read_text())
        nesp_abi = json.loads(pathlib.Path(self.env["nespAbi"]).read_text())["abi"]
        get_order = next(e for e in nesp_abi if e.get("name") == "getOrder")
        self.order_fields = [c["name"] for c in get_order["outputs"][0]["components"]]
        self.order_type = "(" + ",".join(c["type"] for c in get_order["outputs"][0]["components"]) + ")"
        penv = dict(os.environ, PYTHONUNBUFFERED="1")
        for pkg, role in (("seller", "seller"), ("seller", "bidder"), ("buyer", "buyer")):
            log = open(run_dir / f"{role}.log", "w")
            self.procs.append(subprocess.Popen(
                [sys.executable, "-m", pkg, "--env", str(env_path), "--role", role],
                cwd=PILOT, env=penv, stdout=log, stderr=subprocess.STDOUT))
        p = self.env["parties"]
        self.seller, self.bidder, self.buyer = (Party(r, p[r]["baseUrl"]) for r in ("seller", "bidder", "buyer"))
        for party in (self.seller, self.bidder, self.buyer):
            _wait(party.state)
        reg = self.env["contracts"]["identityRegistry"]
        self.seller_ref = {"agentRegistry": f"eip155:{self.env['chainId']}:{reg.lower()}", "agentId": p["seller"]["agentId"]}
        self.buyer_ref = {"agentRegistry": f"eip155:{self.env['chainId']}:{reg.lower()}", "agentId": p["buyer"]["agentId"]}

    def stop(self) -> None:
        for proc in reversed(self.procs):
            proc.send_signal(signal.SIGTERM)
        for proc in self.procs:
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                proc.kill()

    # bookkeeping

    def begin(self, name: str) -> None:
        self.scenario = name
        with open(self.wire, "a") as f:
            f.write(json.dumps({"marker": name, "t": time.time(), "block": self.block()}) + "\n")

    def check(self, name: str, ok: bool, observed) -> bool:
        self.checks.append({"scenario": self.scenario, "check": name, "pass": bool(ok), "observed": observed})
        print(f"  [{'PASS' if ok else 'FAIL'}] {self.scenario}: {name} -> {_short(observed)}", flush=True)
        return bool(ok)

    def block(self) -> int:
        return int(self.chain.rpc("eth_blockNumber"), 16)

    # chain reads

    def order(self, order_id) -> dict:
        (tup,) = self.chain.call(self.env["contracts"]["nesp"], "getOrder(uint256)", ["uint256"], [int(order_id)],
                                 [self.order_type])
        o = dict(zip(self.order_fields, tup))
        o["state"] = STATES[o["state"]]
        return o

    def wait_state(self, order_id, want: str, timeout: float = 15) -> str:
        end = time.time() + timeout
        while time.time() < end:
            st = self.order(order_id)["state"]
            if st == want:
                return st
            time.sleep(0.25)
        return self.order(order_id)["state"]

    def deposit(self, order_id, amount: int) -> None:
        """depositEscrow from the runner's own account: anyone may top up an order (SPEC §7.2)."""
        me = Account.from_key(self.env["runner"]["key"]).address
        self.chain.transact(me, self.env["contracts"]["nesp"], "depositEscrow(uint256,uint256)", ["uint256", "uint256"],
                            [int(order_id), amount], value=amount)

    def order_placed(self, order_id) -> dict | None:
        logs = self.chain.rpc("eth_getLogs", {"fromBlock": "0x0", "toBlock": "latest",
                                              "address": self.env["contracts"]["ravenport"],
                                              "topics": [ORDER_PLACED, "0x%064x" % int(order_id)]})
        if not logs:
            return None
        lg = logs[0]
        words = bytes.fromhex(lg["data"][2:])
        addr = lambda i: "0x" + words[32 * i + 12:32 * i + 32].hex()  # noqa: E731
        return {"clientAgentId": int(lg["topics"][2], 16), "contractorAgentId": int(lg["topics"][3], 16),
                "clientRegistry": addr(3), "contractorRegistry": addr(4)}


def _wait(fn, timeout: float = 20):
    end = time.time() + timeout
    while True:
        try:
            return fn()
        except Exception:
            if time.time() > end:
                raise
            time.sleep(0.3)


def _short(v) -> str:
    s = json.dumps(v, default=str)
    return s if len(s) < 160 else s[:157] + "..."


def _type(msg) -> str | None:
    return msg.get("type") if isinstance(msg, dict) else None


ZERO = "0x" + "00" * 20


# scenarios


def s1_service_both_agents(r: Run) -> None:
    r.begin("S1 service order, both agents, settled")
    res = r.buyer.ctl("offer", agent=r.seller_ref, price=str(PRICE), expiresIn=300)
    reply = res.get("reply")
    r.check("seller answers an at-price offer with an accept", _type(reply) == "ravenport.accept", reply)
    r.check("the accept carries the seller auth", isinstance(reply, dict) and bool(reply.get("auth")), reply)
    offer = res.get("offer") or {}
    terms = offer.get("terms", {})
    r.check("buyer filled its own agent in terms.clientAgent", terms.get("clientAgent") is not None, terms.get("clientAgent"))
    placed = r.buyer.ctl("place", offerId=offer.get("id"))
    oid = placed.get("orderId")
    # control-api.md left the shape of "placed" open: the buyer returns a boolean, so accept either form
    sent = placed.get("placed") is True or _type(placed.get("placed")) == "ravenport.placed"
    r.check("buyer placed the order and sent ravenport.placed", bool(oid) and sent, placed)
    if not oid:
        return
    ev = r.order_placed(oid)
    r.check("OrderPlaced binds both agents (buyer agent 0 in a filled slot)",
            ev and ev["clientRegistry"] != ZERO and ev["clientAgentId"] == 0 and ev["contractorAgentId"] == 1, ev)
    r.check("seller accepted after its self-check", r.wait_state(oid, "Executing") == "Executing", r.order(oid)["state"])
    r.check("seller markReady", r.seller.ctl("deliver", orderId=oid).get("ok") and r.order(oid)["state"] == "Reviewing",
            r.order(oid)["state"])
    r.check("buyer approveReceipt settles", r.buyer.ctl("approve", orderId=oid).get("ok") and r.order(oid)["state"] == "Settled",
            r.order(oid)["state"])
    w = r.seller.ctl("withdraw", token=ZERO)
    r.check("seller withdraws the price", str(w.get("amount")) == str(PRICE), w)
    r.s1_order = oid


def s2_demand_no_agent_seller(r: Run) -> None:
    r.begin("S2 demand order, seller without agent")
    bid_price = str(2 * PRICE)
    res = r.bidder.ctl("bid", agent=r.buyer_ref, price=bid_price, expiresIn=300)
    reply = res.get("reply")
    offer = res.get("offer") or {}
    r.check("bid offer has from = null and contractorAgent = null",
            offer.get("from", "missing") is None and (offer.get("terms") or {}).get("contractorAgent", "missing") is None,
            {"from": offer.get("from", "missing"), "contractorAgent": (offer.get("terms") or {}).get("contractorAgent", "missing")})
    r.check("buyer accepts the bid in the reply", _type(reply) == "ravenport.accept", reply)
    r.check("buyer's accept carries no auth", isinstance(reply, dict) and "auth" not in reply, reply)
    placed = r.buyer.ctl("place", offerId=offer.get("id"))
    oid = placed.get("orderId")
    r.check("buyer placed the demand order", bool(oid), placed)
    r.check("buyer could not push ravenport.placed to a party with no endpoint", not placed.get("placed"), placed)
    if not oid:
        return
    ev = r.order_placed(oid)
    r.check("OrderPlaced has the buyer slot and an empty seller slot",
            ev and ev["clientRegistry"] != ZERO and ev["contractorRegistry"] == ZERO, ev)
    scan = r.bidder.ctl("scan")
    r.check("bidder discovers the order from chain events and accepts it",
            any(str(o.get("orderId")) == str(oid) and o.get("accepted") for o in scan.get("orders", [])), scan)
    r.check("order is Executing", r.order(oid)["state"] == "Executing", r.order(oid)["state"])
    polite = r.buyer.ctl("place", offerId=offer.get("id"))
    r.check("buyer refuses on its own to place a second order for the same deal", not polite.get("orderId"), polite)
    again = r.buyer.ctl("place", offerId=offer.get("id"), force=True)
    oid2 = again.get("orderId")
    r.check("a second order for the agentless deal lands on chain (no nonce stops it)", bool(oid2), again)
    if oid2:
        mine = [o for o in r.bidder.ctl("scan").get("orders", []) if str(o.get("orderId")) == str(oid2)]
        r.check("seller accepts at most one order per deal", r.order(oid2)["state"] == "Initialized",
                {"scan": mine, "state": r.order(oid2)["state"]})


def s3_counter_dispute_forfeit(r: Run) -> None:
    r.begin("S3 counter-offer, then dispute and forfeit")
    res = r.buyer.ctl("offer", agent=r.seller_ref, price=str(PRICE // 2), expiresIn=300)
    counter = res.get("reply")
    r.check("seller counters a low offer", _type(counter) == "ravenport.offer", counter)
    r.check("counter replies to the buyer's offer", isinstance(counter, dict) and counter.get("replyTo") == (res.get("offer") or {}).get("id"), counter)
    r.check("counter is at the listing price", isinstance(counter, dict) and (counter.get("terms") or {}).get("price") == str(PRICE), counter)
    r.check("counter carries the seller auth", isinstance(counter, dict) and bool(counter.get("auth")), counter)
    if _type(counter) != "ravenport.offer":
        return
    acc = r.buyer.ctl("accept", offerId=counter["id"])
    r.check("buyer accepts the counter", _type(acc.get("accept")) == "ravenport.accept", acc)
    placed = r.buyer.ctl("place", offerId=counter["id"])
    oid = placed.get("orderId")
    r.check("buyer placed the countered deal", bool(oid), placed)
    if not oid:
        return
    r.check("seller accepted", r.wait_state(oid, "Executing") == "Executing", r.order(oid)["state"])
    r.check("buyer raises a dispute", r.buyer.ctl("dispute", orderId=oid).get("ok") and r.order(oid)["state"] == "Disputing",
            r.order(oid)["state"])
    o = r.order(oid)
    r.chain.warp(int(o["disSec"]) + 1)
    f = r.buyer.ctl("forfeit", orderId=oid)
    r.check("forfeit after disSec", f.get("ok") and r.order(oid)["state"] == "Forfeited", {"ctl": f, "state": r.order(oid)["state"]})


def s4_expired(r: Run) -> None:
    r.begin("S4 expired offer")
    before = len(r.seller.state().get("log", []))
    res = r.buyer.ctl("offer", agent=r.seller_ref, price=str(PRICE), expiresIn=-10)
    r.check("seller ignores an offer already past expiresAt", res.get("reply") is None or _type(res.get("reply")) == "ravenport.decline",
            res.get("reply"))
    r.check("seller logged why", len(r.seller.state().get("log", [])) > before, r.seller.state().get("log", [])[before:])

    r.seller.ctl("policy", minPrice=str(PRICE), counterPrice=str(PRICE), counterExpiresIn=2)
    res = r.buyer.ctl("offer", agent=r.seller_ref, price=str(PRICE // 2), expiresIn=300)
    counter = res.get("reply")
    r.check("seller counters with a 2 s expiry", _type(counter) == "ravenport.offer", counter)
    r.seller.ctl("policy", minPrice=str(PRICE), counterPrice=str(PRICE), counterExpiresIn=60)
    if _type(counter) != "ravenport.offer":
        return
    time.sleep(3)
    polite = r.buyer.ctl("accept", offerId=counter["id"])
    r.check("buyer refuses to accept an expired counter on its own", not polite.get("ok") or polite.get("accept") is None, polite)
    before = len(r.seller.state().get("log", []))
    forced = r.buyer.ctl("accept", offerId=counter["id"], force=True)
    r.check("seller treats a late accept as not received", forced.get("reply") is None, forced)
    log = r.seller.state().get("log", [])[before:]
    r.check("seller logged the late accept as not received", bool(log), log)
    r.expired_counter = counter


def s5_tampered(r: Run) -> None:
    r.begin("S5 tampered offer")
    for field, value in (("price", str(2 * PRICE)), ("contractor", "0x" + "ab" * 20)):
        draft = r.buyer.ctl("offer", agent=r.seller_ref, price=str(PRICE), expiresIn=300, send=False)
        env, url = draft.get("envelope"), draft.get("endpoint")
        if not (env and url):
            r.check(f"buyer drafts an offer without sending ({field})", False, draft)
            continue
        tampered = _tamper(env, field, value)
        r.check(f"runner found terms.{field} to tamper", tampered, field)
        before = len(r.seller.state().get("log", []))
        status, raw = transport.request("POST", url, json.dumps(env).encode(), sender="runner-mitm")
        found = find_ravenport(json.loads(raw)) if raw else []
        r.check(f"seller does not answer an offer with terms.{field} changed", not [m for m in found if m["type"] != "ravenport.decline"],
                {"status": status, "messages": found})
        log = r.seller.state().get("log", [])[before:]
        r.check(f"seller logged the tampered offer ({field}) as not received", bool(log), log)
    draft = r.buyer.ctl("offer", agent=r.seller_ref, price=str(PRICE), expiresIn=300, send=False)
    env, url = draft.get("envelope"), draft.get("endpoint")
    if env and url:
        answers = []
        for _ in range(2):
            raw = transport.request("POST", url, json.dumps(env).encode(), sender="runner-mitm")[1]
            answers.append([m["type"] for m in find_ravenport(json.loads(raw))] if raw else [])
        r.check("a replayed offer gets one accept, not two (one seller auth per offer id)",
                answers[0] == ["ravenport.accept"] and "ravenport.accept" not in answers[1], answers)


def s6_mismatched_orders(r: Run) -> None:
    r.begin("S6 orders that do not match the deal")
    # a) underfunded
    res = r.buyer.ctl("offer", agent=r.seller_ref, price=str(PRICE), expiresIn=300)
    offer = res.get("offer") or {}
    if r.check("deal made", _type(res.get("reply")) == "ravenport.accept", res.get("reply")):
        placed = r.buyer.ctl("place", offerId=offer.get("id"), amount=str(PRICE // 2))
        oid = placed.get("orderId")
        r.check("underfunded order placed on chain", bool(oid), placed)
        if oid:
            time.sleep(1)
            c = r.seller.ctl("check", orderId=oid)
            r.check("seller refuses an order whose escrow is below the price",
                    not c.get("accepted") and r.order(oid)["state"] == "Initialized", {"check": c, "state": r.order(oid)["state"]})
    # b) client agent slot left empty although the deal names the buyer's agent
    res = r.buyer.ctl("offer", agent=r.seller_ref, price=str(PRICE), expiresIn=300)
    offer = res.get("offer") or {}
    if r.check("deal made", _type(res.get("reply")) == "ravenport.accept", res.get("reply")):
        placed = r.buyer.ctl("place", offerId=offer.get("id"), withClientAgent=False)
        oid = placed.get("orderId")
        r.check("order without the client slot placed on chain", bool(oid), placed)
        if oid:
            time.sleep(1)
            c = r.seller.ctl("check", orderId=oid)
            r.check("seller refuses an order whose client slot differs from the deal",
                    not c.get("accepted") and r.order(oid)["state"] == "Initialized", {"check": c, "state": r.order(oid)["state"]})
    # c) auth from a counter the buyer never accepted
    res = r.buyer.ctl("offer", agent=r.seller_ref, price=str(PRICE // 2), expiresIn=300)
    counter = res.get("reply")
    if r.check("seller counters", _type(counter) == "ravenport.offer", counter):
        placed = r.buyer.ctl("place", offerId=counter["id"], force=True)
        oid = placed.get("orderId")
        r.check("order with an unaccepted counter's auth placed on chain", bool(oid), placed)
        if oid:
            time.sleep(1)
            c = r.seller.ctl("check", orderId=oid)
            r.check("seller refuses an order that matches no deal",
                    not c.get("accepted") and r.order(oid)["state"] == "Initialized", {"check": c, "state": r.order(oid)["state"]})


def s7_escrow_timing(r: Run) -> None:
    r.begin("S7 escrow timing: funded later, and a stranger's 1-wei deposit")
    res = r.buyer.ctl("offer", agent=r.seller_ref, price=str(PRICE), expiresIn=300)
    offer = res.get("offer") or {}
    if r.check("deal made", _type(res.get("reply")) == "ravenport.accept", res.get("reply")):
        placed = r.buyer.ctl("place", offerId=offer.get("id"), amount="0")
        oid = placed.get("orderId")
        r.check("order placed with amount 0 (SPEC §6.2 step 4 allows funding later)", bool(oid), placed)
        if oid:
            time.sleep(1)
            r.check("seller does not accept while the escrow is 0", r.order(oid)["state"] == "Initialized", r.order(oid))
            r.deposit(oid, PRICE)
            scan = r.seller.ctl("scan")
            r.check("seller accepts once someone tops the escrow up to the price",
                    r.wait_state(oid, "Executing", 5) == "Executing", {"scan": scan, "state": r.order(oid)["state"]})
    res = r.bidder.ctl("bid", agent=r.buyer_ref, price=str(2 * PRICE), expiresIn=300)
    offer = res.get("offer") or {}
    if r.check("bid accepted", _type(res.get("reply")) == "ravenport.accept", res.get("reply")):
        placed = r.buyer.ctl("place", offerId=offer.get("id"))
        oid = placed.get("orderId")
        if r.check("demand order placed at the bid price", bool(oid), placed):
            r.deposit(oid, 1)
            scan = r.bidder.ctl("scan")
            r.check("a stranger's 1-wei deposit before the seller checks does not block acceptance",
                    r.order(oid)["state"] == "Executing", {"scan": scan, "escrow": r.order(oid)["escrow"],
                                                            "state": r.order(oid)["state"]})


def s8_forged_decline(r: Run) -> None:
    r.begin("S8 forged decline of a live counter-offer")
    res = r.buyer.ctl("offer", agent=r.seller_ref, price=str(PRICE // 2), expiresIn=300)
    counter = res.get("reply")
    if not r.check("seller counters", _type(counter) == "ravenport.offer", counter):
        return
    draft = r.buyer.ctl("offer", agent=r.seller_ref, price=str(PRICE), expiresIn=300, send=False)
    env, url = draft.get("envelope"), draft.get("endpoint")
    msg = find_ravenport(env)[0]
    msg.clear()
    msg.update({"type": "ravenport.decline", "id": "0x" + os.urandom(32).hex(), "replyTo": counter["id"],
                "from": r.buyer_ref, "reason": "sent by the runner, not the buyer"})
    transport.request("POST", url, json.dumps(env).encode(), sender="runner-mitm")
    seller_view = _offer_state(r.seller.state(), counter["id"])
    r.check("an unsigned decline from a third party leaves the counter valid", seller_view == "valid", seller_view)
    acc = r.buyer.ctl("accept", offerId=counter["id"])
    in_buyer = counter["id"] in _deal_ids(r.buyer.state())
    in_seller = counter["id"] in _deal_ids(r.seller.state())
    r.check("buyer and seller agree whether the counter became a deal", in_buyer == in_seller,
            {"buyerHasDeal": in_buyer, "sellerHasDeal": in_seller, "acceptReply": acc.get("reply")})
    placed = r.buyer.ctl("place", offerId=counter["id"])
    oid = placed.get("orderId")
    if oid:
        time.sleep(1)
        r.check("the order the buyer placed for its deal is accepted", r.wait_state(oid, "Executing", 3) == "Executing",
                {"state": r.order(oid)["state"], "check": r.seller.ctl("check", orderId=oid)})


def s9_superseded_counter(r: Run) -> None:
    r.begin("S9 superseded counter-offer")
    first = r.buyer.ctl("offer", agent=r.seller_ref, price=str(PRICE // 2), expiresIn=300).get("reply")
    second = r.buyer.ctl("offer", agent=r.seller_ref, price=str(PRICE // 3), expiresIn=300).get("reply")
    if not r.check("two counters", _type(first) == _type(second) == "ravenport.offer", [first, second]):
        return
    views = {"seller": _offer_state(r.seller.state(), first["id"]), "buyer": _offer_state(r.buyer.state(), first["id"])}
    r.check("both sides see the first counter as superseded", views["seller"] == views["buyer"] != "valid", views)
    polite = r.buyer.ctl("accept", offerId=first["id"])
    r.check("buyer refuses on its own to accept the superseded counter", not polite.get("accept"), polite)
    acc = r.buyer.ctl("accept", offerId=second["id"])
    r.check("the live counter becomes a deal on both sides",
            second["id"] in _deal_ids(r.buyer.state()) and second["id"] in _deal_ids(r.seller.state()), acc.get("reply"))


def _deal_ids(state: dict) -> set:
    deals = state.get("deals") or []
    return {d.get("offerId") for d in (deals.values() if isinstance(deals, dict) else deals)}


def _offer_state(state: dict, offer_id: str):
    offers = state.get("offers") or []
    for o in offers.values() if isinstance(offers, dict) else offers:
        if o.get("id") == offer_id:
            return o.get("state")
    return None


def _tamper(env: dict, field: str, value: str) -> bool:
    msgs = find_ravenport(env)
    if not msgs or "terms" not in msgs[0]:
        return False
    msgs[0]["terms"][field] = value
    return True


# S3 warps the chain past disSec, so it runs last: before it, chain time and wall time agree.
SCENARIOS = [s1_service_both_agents, s2_demand_no_agent_seller, s4_expired, s5_tampered, s6_mismatched_orders,
             s7_escrow_timing, s8_forged_decline, s9_superseded_counter, s3_counter_dispute_forfeit]


def _drop_state_reads(wire: pathlib.Path) -> None:
    """The runner's /control/state reads are most of the log and repeat party-state.json: keep the line, drop the body."""
    rows = [json.loads(x) for x in wire.read_text().splitlines() if x.strip()]
    for row in rows:
        if row.get("sender") == "runner" and row.get("url", "").endswith("/control/state"):
            row["resp"] = None
    wire.write_text("".join(json.dumps(x, separators=(",", ":")) + "\n" for x in rows))


def main() -> None:
    p = argparse.ArgumentParser()
    p.add_argument("--out", default="results")
    p.add_argument("--only", nargs="*", help="scenario function names")
    p.add_argument("--blind", help="directory holding ravenport_blind/ from origin/exp/blind-impl")
    a = p.parse_args()
    out = (PILOT / a.out).resolve()
    out.mkdir(parents=True, exist_ok=True)
    r = Run(out)
    try:
        r.start()
        for s in SCENARIOS:
            if a.only and s.__name__ not in a.only:
                continue
            try:
                s(r)
            except Exception as e:  # record and keep going: one broken scenario must not hide the others
                r.check("scenario ran to the end", False, repr(e))
        r.begin("end")
        states = {p.name: p.state() for p in (r.seller, r.bidder, r.buyer)}
        (out / "party-state.json").write_text(json.dumps(states, indent=1, default=str) + "\n")
        summarize(out, r.chain)
        if a.blind:
            cc = crosscheck(out, r.env, r.chain, pathlib.Path(a.blind).resolve())
            bad = [x for x in cc["auths"] if not x.get("equal")]
            print(f"crosscheck: {len(cc['messages'])} messages, {len(cc['auths'])} auths ({len(bad)} digest mismatches), "
                  f"{len(cc['listings'])} listing entries")
    finally:
        r.stop()
        (out / "scenarios.json").write_text(json.dumps(r.checks, indent=1, default=str) + "\n")
        _drop_state_reads(r.wire)
    failed = [c for c in r.checks if not c["pass"]]
    print(f"{len(r.checks) - len(failed)}/{len(r.checks)} checks passed")


if __name__ == "__main__":
    main()
