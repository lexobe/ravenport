"""Run the two-step A2A pilot: start anvil and the three party processes, play every scenario, write results.

Usage (from experiments/a2a-pilot/): PY harness/pilot.py --out results [--only s01_service_eth ...]
Writes OUT/scenarios.json (every check with what was observed), OUT/outcomes.json (per scenario: the orders
it touched, their final NESP state and the Ravenport and NESP events they got), OUT/wire.jsonl (every HTTP
exchange) and OUT/cli.jsonl (every CLI run), both with a marker line at each scenario start, and
OUT/party-state.json (each party's record before the probe scenarios S16-S18, which inject messages)
and OUT/party-state-final.json. Then metrics.py and crosscheck.py read them.
"""

import argparse
import copy
import json
import os
import pathlib
import signal
import subprocess
import sys
import time
import uuid

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
import transport  # noqa: E402
from chain import Abi, Chain  # noqa: E402
from crosscheck import crosscheck, deal_digest, decline_digest  # noqa: E402
from eth_account import Account  # noqa: E402
from eth_utils import to_checksum_address  # noqa: E402
from metrics import find_ravenport, summarize  # noqa: E402

PILOT = pathlib.Path(__file__).resolve().parents[1]
ROOT = pathlib.Path(os.environ.get("PILOT_ROOT") or PILOT.parents[1])
FOUNDRY = pathlib.Path.home() / ".foundry" / "bin"
ZERO = "0x" + "00" * 20
STATES = ("Initialized", "Executing", "Reviewing", "Disputing", "Settled", "Forfeited", "Cancelled")
ORDER = "(address,address,address,uint8,uint48,uint48,uint256,uint48,uint48,uint48,uint48,address,uint16,uint8)"
ORDER_FIELDS = ("client", "contractor", "tokenAddr", "state", "dueSec", "revSec", "escrow", "startTime", "readyAt",
                "disputeStart", "disSec", "feeRecipient", "feeBps", "forfeitPolicy")
PRICE, ERC20_PRICE, BUDGET = 10**15, 5 * 10**18, 3 * 10**15
MAX48 = 2**48 - 1
NESP_PUBLIC_EVENTS = {"OrderCreated", "EscrowDeposited", "ForfeitPolicySet", "Accepted"}  # SPEC §9


def _type(msg) -> str | None:
    return msg.get("type") if isinstance(msg, dict) else None


def _short(v) -> str:
    s = json.dumps(v, default=str)
    return s if len(s) < 200 else s[:197] + "..."


class Party:
    def __init__(self, run: "Run", role: str, pkg: str):
        self.run, self.role, self.pkg = run, role, pkg
        p = run.env["parties"][role]
        self.base, self.wallet = p["baseUrl"], Account.from_key(p["walletKey"]).address.lower()
        self.proc: subprocess.Popen | None = None

    def start(self) -> None:
        log = open(self.run.out / "run" / f"{self.role}.log", "a")
        env = dict(os.environ, PYTHONUNBUFFERED="1")
        self.proc = subprocess.Popen([sys.executable, "-m", self.pkg, "--env", str(self.run.env_path), "--role",
                                      self.role], cwd=PILOT, env=env, stdout=log, stderr=subprocess.STDOUT)
        _wait(self.state, 30)

    def stop(self) -> None:
        if self.proc and self.proc.poll() is None:
            self.proc.send_signal(signal.SIGTERM)
            try:
                self.proc.wait(5)
            except subprocess.TimeoutExpired:
                self.proc.kill()

    def ctl(self, op: str, **body) -> dict:
        """One control call. A party that dies mid-call answers {"ok": false, "error": "no answer ..."}."""
        try:
            status, raw = transport.request("POST", f"{self.base}/control/{op}", json.dumps(body).encode(),
                                            sender="runner", timeout=300)
            out = json.loads(raw) if raw else {}
        except Exception as e:  # noqa: BLE001 - a crashed party is a scenario outcome, not a runner error
            return {"ok": False, "error": f"no answer: {e!r}"}
        if not isinstance(out, dict):
            out = {"ok": False, "error": f"not an object: {out!r}"}
        out.setdefault("_status", status)
        return out

    def state(self) -> dict:
        return json.loads(transport.request("GET", f"{self.base}/control/state", sender="runner")[1])

    def offer_state(self, offer_id: str) -> str | None:
        for o in self.state().get("offers", []):
            if str(o.get("id", "")).lower() == str(offer_id).lower():
                return o.get("state")
        return None


class Run:
    def __init__(self, out: pathlib.Path):
        self.out = out
        self.checks: list[dict] = []
        self.outcomes: list[dict] = []
        self.scenario: dict | None = None
        self.anvil: subprocess.Popen | None = None

    # environment

    def start(self) -> None:
        (self.out / "run").mkdir(parents=True, exist_ok=True)
        self.wire, self.cli_log = self.out / "wire.jsonl", self.out / "cli.jsonl"
        self.wire.write_text("")
        self.cli_log.write_text("")
        os.environ["PILOT_WIRE_LOG"], os.environ["PILOT_CLI_LOG"] = str(self.wire), str(self.cli_log)
        port = _free_port()
        self.anvil = subprocess.Popen([FOUNDRY / "anvil", "--port", str(port), "--silent"],
                                      stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        self.chain = Chain(f"http://127.0.0.1:{port}")
        _wait(lambda: self.chain.rpc("eth_chainId"))
        self.env_path = self.out / "run" / "env.json"
        subprocess.run([sys.executable, str(PILOT / "harness/setup.py"), "--rpc", self.chain.url, "--out",
                        str(self.env_path), "--state-root", str(self.out / "run" / "state")],
                       check=True, stdout=subprocess.DEVNULL)
        self.env = json.loads(self.env_path.read_text())
        c = self.env["contracts"]
        self.ravenport, self.nesp, self.token = c["ravenport"].lower(), c["nesp"].lower(), c["token"].lower()
        self.registry = c["identityRegistry"].lower()
        self.nesp_abi, self.rp_abi = Abi(self.env["nespArtifact"]), Abi(str(ROOT / "out/Ravenport.sol/Ravenport.json"))
        self.seller, self.bidder, self.buyer = (Party(self, "seller", "seller"), Party(self, "bidder", "seller"),
                                                Party(self, "buyer", "buyer"))
        for party in (self.seller, self.bidder, self.buyer):
            party.start()
        reg = f"eip155:{self.env['chainId']}:{self.registry}"
        self.seller_ref = {"agentRegistry": reg, "agentId": self.env["parties"]["seller"]["agentId"]}
        self.buyer_ref = {"agentRegistry": reg, "agentId": self.env["parties"]["buyer"]["agentId"]}
        self.stranger = Account.from_key(self.env["stranger"]["key"]).address.lower()
        self.seller_owner = Account.from_key(self.env["parties"]["seller"]["ownerKey"]).address.lower()

    def stop(self) -> None:
        for party in (self.seller, self.bidder, self.buyer):
            party.stop()
        if self.anvil:
            self.anvil.terminate()
            self.anvil.wait(5)

    def uri(self, listing: str) -> str:
        return f"{self.seller.base}/listings/{listing}.json"

    # bookkeeping

    def begin(self, name: str) -> None:
        self.end_scenario()
        block = self.block()
        self.scenario = {"scenario": name, "fromBlock": block + 1, "orders": []}
        for path in (self.wire, self.cli_log):
            with open(path, "a") as f:
                f.write(json.dumps({"marker": name, "t": time.time(), "block": block}) + "\n")
        print(f"== {name}", flush=True)

    def end_scenario(self) -> None:
        s = self.scenario
        if not s:
            return
        s["toBlock"] = self.block()
        s["checks"] = [c for c in self.checks if c["scenario"] == s["scenario"]]
        s["pass"] = all(c["pass"] for c in s["checks"])
        events = self.events(s["fromBlock"], s["toBlock"])
        s["chainOutcome"] = {str(oid): {**self.order_summary(oid), "events": [
            _event_line(e) for e in events if e.get("orderId") == oid]} for oid in s["orders"]}
        s["otherEvents"] = [_event_line(e) for e in events if e.get("orderId") not in s["orders"]]
        s.pop("checks")
        self.outcomes.append(s)
        self.scenario = None

    def track(self, oid) -> int | None:
        if oid is None or oid == "":
            return None
        oid = int(oid)
        if oid not in self.scenario["orders"]:
            self.scenario["orders"].append(oid)
        return oid

    def check(self, name: str, ok, observed) -> bool:
        # a snapshot: callers reuse and change the observed object after the check
        self.checks.append({"scenario": self.scenario["scenario"], "check": name, "pass": bool(ok),
                            "observed": json.loads(json.dumps(observed, default=str))})
        print(f"  [{'PASS' if ok else 'FAIL'}] {name} -> {_short(observed)}", flush=True)
        return bool(ok)

    def block(self) -> int:
        return int(self.chain.rpc("eth_blockNumber"), 16)

    # chain reads and the runner's own transactions

    def order(self, oid) -> dict:
        (tup,) = self.chain.call(self.nesp, "getOrder(uint256)", ["uint256"], [int(oid)], [ORDER])
        o = dict(zip(ORDER_FIELDS, (v.lower() if isinstance(v, str) else v for v in tup)))
        o["state"] = STATES[o["state"]]
        return o

    def registration(self, oid) -> dict:
        (tup,) = self.chain.call(self.ravenport, "registration(address,uint256)", ["address", "uint256"],
                                 [self.nesp, int(oid)], ["(bytes32,address,bool,uint256)"])
        return {"listingDigest": "0x" + tup[0].hex(), "clientRegistry": tup[1].lower(), "contractorBound": tup[2],
                "clientAgentId": tup[3]}

    def order_summary(self, oid) -> dict:
        o, reg = self.order(oid), self.registration(oid)
        return {"state": o["state"], "escrow": str(o["escrow"]), "token": o["tokenAddr"],
                "windows": [o["dueSec"], o["revSec"], o["disSec"]], "feeRecipient": o["feeRecipient"],
                "registered": reg["listingDigest"] != "0x" + "00" * 32, "contractorBound": reg["contractorBound"]}

    def events(self, b0: int, b1: int) -> list[dict]:
        if b1 < b0:
            return []
        out = []
        for addr, abi in ((self.ravenport, self.rp_abi), (self.nesp, self.nesp_abi)):
            logs = self.chain.rpc("eth_getLogs", {"address": addr, "fromBlock": hex(b0), "toBlock": hex(b1)})
            for d in (abi.decode(lg) for lg in logs):
                if d and abi is self.nesp_abi and d["event"] not in NESP_PUBLIC_EVENTS:
                    # results enter git, so a NESP event outside SPEC §9 is kept only as a count per order
                    d = {"event": "nonPublicNespEvent", "block": d["block"], "logIndex": d["logIndex"],
                         "orderId": d.get("orderId")}
                if d:
                    out.append(d)
        return sorted(out, key=lambda e: (e["block"], e["logIndex"]))

    def order_events(self, oid) -> list[dict]:
        return [e for e in self.events(0, self.block()) if e.get("orderId") == int(oid)]

    def wait_state(self, oid, want: str, timeout: float = 20) -> str:
        end = time.time() + timeout
        while time.time() < end:
            if self.order(oid)["state"] == want:
                return want
            time.sleep(0.25)
        return self.order(oid)["state"]

    def nesp_tx(self, frm: str, name: str, args: list, value: int = 0) -> dict:
        """A NESP call outside the CLI, its signature read from the artifact (harness/leakcheck.py lists the
        two names the runner may use)."""
        sig, types = self.nesp_abi.sig(name)
        return self.chain.transact(frm, self.nesp, sig, types, args, value)

    def runner_cli(self, *args: str, key: str | None = None, state: str = "runner") -> tuple[int, str]:
        env = {"RAVENPORT_KEY": key} if key else {}
        code, out, err = transport.cli(
            [*self.env["cli"]["argv"], *args, "--rpc", self.chain.url, "--ravenport", self.ravenport, "--state-dir",
             str(self.out / "run" / "state" / state), "--wait", "20"],
            sender="runner", cwd=self.env["cli"]["cwd"], env=env)
        return code, out + err

    def cli_status(self, oid) -> dict | None:
        code, out = self.runner_cli("status", "--order-id", str(oid), "--json")
        try:
            return json.loads(out) if code == 0 else None
        except ValueError:
            return None

    # wire log access, for replays and forged messages

    def wire_requests(self, sender: str | None = None) -> list[dict]:
        rows = []
        for line in self.wire.read_text().splitlines():
            row = json.loads(line) if line.strip() else {}
            if row.get("method") == "POST" and "/control/" not in row.get("url", "") and row.get("req"):
                if sender is None or row["sender"] == sender:
                    rows.append(row)
        return rows

    def request_carrying(self, msg_type: str, msg_id: str) -> dict | None:
        for row in self.wire_requests():
            for m in find_ravenport(json.loads(row["req"])):
                if m.get("type") == msg_type and str(m.get("id", "")).lower() == msg_id.lower():
                    return row
        return None

    def inject(self, template: dict, *messages: dict) -> list[dict]:
        """POST `messages`, one DataPart each, inside a copy of a logged request's envelope, with fresh A2A ids;
        the Ravenport answer."""
        env = json.loads(template["req"])
        parts = env["params"]["message"]["parts"]
        at = next(i for i, p in enumerate(parts) if find_ravenport(p))
        carriers = [copy.deepcopy(parts[at]) for _ in messages]
        for part, message in zip(carriers, messages):
            _replace_ravenport(part, message)
        parts[at:at + 1] = carriers
        env["id"] = str(uuid.uuid4())
        msg = env.get("params", {}).get("message", {})
        if "messageId" in msg:
            msg["messageId"] = str(uuid.uuid4())
        return self.post_raw(template["url"], json.dumps(env).encode())

    def post_raw(self, url: str, body: bytes) -> list[dict]:
        status, raw = transport.request("POST", url, body, sender="runner-mitm")
        try:
            return find_ravenport(json.loads(raw)) if raw else []
        except ValueError:
            return [{"type": f"unparsable answer, HTTP {status}"}]

    def sign_decline(self, reply_to: str, key: str, reply_type: int = 0) -> str:
        sig = Account.sign_message(decline_digest({"replyTo": reply_to}, reply_type), key).signature
        return "0x" + bytes(sig).hex()


def _replace_ravenport(obj, message: dict) -> bool:
    if isinstance(obj, dict):
        if isinstance(obj.get("type"), str) and obj["type"].startswith("ravenport."):
            obj.clear()
            obj.update(message)
            return True
        return any(_replace_ravenport(v, message) for v in obj.values())
    if isinstance(obj, list):
        return any(_replace_ravenport(v, message) for v in obj)
    return False


def _event_line(e: dict) -> str:
    extra = ""
    if e["event"] == "AgentBound":
        extra = f" role={e['role']} agent={e['agentId']} owner={e['agentOwner']} wallet={e['wallet']}"
    elif e["event"] == "OrderRegistered":
        extra = f" kind={e['listingKind']} uri={e['listingUri']}"
    elif e["event"] == "EscrowDeposited":
        extra = f" from={e['from']} amount={e['amount']} newEscrow={e['newEscrow']}"
    elif e["event"] == "OrderCreated":
        extra = f" windows={e['dueSec']}/{e['revSec']}/{e['disSec']} feeRecipient={e['feeRecipient']}"
    oid = f"#{e['orderId']}" if "orderId" in e else ""
    return f"block {e['block']} {e['event']}{oid}{extra}"


def _wait(fn, timeout: float = 20):
    end = time.time() + timeout
    while True:
        try:
            return fn()
        except Exception:
            if time.time() > end:
                raise
            time.sleep(0.3)


def _free_port() -> int:
    import socket
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _rand32() -> str:
    return "0x" + os.urandom(32).hex()


# shared steps


def service_deal(r: Run, listing: str, price: int, with_agent: bool = True, label: str = "") -> dict | None:
    res = r.buyer.ctl("offer", agent=r.seller_ref, listingUri=r.uri(listing), price=str(price), expiresIn=600,
                      withAgent=with_agent)
    offer, reply = res.get("offer") or {}, res.get("reply")
    ok = r.check(f"seller accepts the buyer's {listing} offer{label}",
                 _type(reply) == "ravenport.accept" and str(reply.get("replyTo", "")).lower() == str(offer.get("id")).lower()
                 and res.get("deal") is True, {"reply": reply, "deal": res.get("deal"), "error": res.get("error")})
    return offer if ok else None


def place(r: Run, offer_id: str, **kw) -> int | None:
    res = r.buyer.ctl("place", offerId=offer_id, **kw)
    oid = r.track(res.get("orderId"))
    r.check(f"buyer placed an order{' (' + ', '.join(kw) + ')' if kw else ''}", oid is not None,
            {k: res.get(k) for k in ("orderId", "notified", "reply", "error")})
    return oid


def expect_accepted(r: Run, oid: int, label: str = "seller bound its agent and accepted") -> bool:
    return r.check(label, r.wait_state(oid, "Executing") == "Executing",
                   {"state": r.order(oid)["state"], "registration": r.registration(oid)})


def expect_refused(r: Run, oid: int, why: str, run_check: bool = True) -> dict:
    time.sleep(1.5)
    res = r.seller.ctl("check", orderId=str(oid)) if run_check else {}
    o, reg = r.order(oid), r.registration(oid)
    r.check(f"seller refuses: {why}", o["state"] != "Executing" and not reg["contractorBound"] and not res.get("accepted"),
            {"state": o["state"], "contractorBound": reg["contractorBound"], "check": res})
    return res


def agent_bound(r: Run, oid: int) -> dict[int, dict]:
    return {e["role"]: e for e in r.order_events(oid) if e["event"] == "AgentBound"}


# scenarios


def s01_service_eth(r: Run) -> None:
    r.begin("S01 service svc-eth in ETH, buyer with agent, seller agent bound by its owner's signature")
    offer = service_deal(r, "svc-eth", PRICE)
    if not offer:
        return
    r.check("offer names both agents", (offer.get("terms") or {}).get("clientAgent") and
            (offer.get("terms") or {}).get("contractorAgent"), offer.get("terms"))
    oid = place(r, offer["id"])
    if oid is None:
        return
    if not expect_accepted(r, oid):
        return
    bound = agent_bound(r, oid)
    r.check("AgentBound role 0 is the buyer's agent 0, consented by its wallet",
            0 in bound and bound[0]["agentId"] == 0 and bound[0]["agentOwner"] == bound[0]["wallet"], bound.get(0))
    r.check("AgentBound role 1 is the seller's agent 1, owner differs from the wallet (AgentBinding signature)",
            1 in bound and bound[1]["agentId"] == 1 and bound[1]["agentOwner"] == r.seller_owner
            and bound[1]["wallet"] == r.seller.wallet, bound.get(1))
    r.check("escrow equals the price", r.order(oid)["escrow"] == PRICE, r.order(oid)["escrow"])
    # Settlement after Executing goes through NESP functions outside the public interface of SPEC §9, so the
    # pilot stops at acceptance, where the two-step flow ends.


def listing_ref(r: Run, name: str) -> dict | None:
    """The seller's ListingRef for `name`, as its registration file lists it."""
    reg = json.loads(transport.request("GET", f"{r.seller.base}/registration.json", sender="runner")[1])
    entry = next((s for s in reg.get("services", []) if str(s.get("endpoint", "")).endswith(f"/{name}.json")), None)
    return entry and {"kind": 0, "uri": entry["endpoint"], "contentHash": entry["contentHash"]}


def s02_service_erc20_no_agent(r: Run) -> None:
    r.begin("S02 service in ERC-20, buyer without agent: svc-erc20 (0 windows) makes no deal, svc-erc20-timed is accepted")
    res = r.buyer.ctl("offer", agent=r.seller_ref, listingUri=r.uri("svc-erc20"), price=str(ERC20_PRICE),
                      expiresIn=600, withAgent=False)
    r.check("no deal on svc-erc20 from the buyer's side (negotiation §3.2: windows MUST be > 0)",
            res.get("deal") is not True and _type(res.get("reply")) != "ravenport.accept",
            {k: res.get(k) for k in ("deal", "reply", "error")} | {"terms": (res.get("offer") or {}).get("terms")})
    built = r.buyer.ctl("offer", agent=r.seller_ref, listingUri=r.uri("svc-erc20-timed"), price=str(ERC20_PRICE),
                        expiresIn=600, withAgent=False, send=False)
    ref = listing_ref(r, "svc-erc20")
    if r.check("built a signed agentless offer to model a 0-window one on", built.get("offer") and ref, built.get("error")):
        zero = {**built["offer"], "listing": ref,
                "terms": {**built["offer"]["terms"], "dueSec": 0, "revSec": 0, "disSec": 0}}
        zero = _signed(zero, r.env["parties"]["buyer"]["walletKey"])
        answer = r.inject({"url": built["endpoint"], "req": json.dumps(built["envelope"])}, zero)
        r.check("seller treats a validly signed svc-erc20 offer with 0 windows as not received: no accept, no decline",
                _answered(answer) == "nothing" and r.seller.offer_state(zero["id"]) in (None, "not received"),
                {"answer": _answered(answer), "sellerState": r.seller.offer_state(zero["id"])})
    offer = service_deal(r, "svc-erc20-timed", ERC20_PRICE, with_agent=False)
    if not offer:
        return
    terms = offer.get("terms") or {}
    r.check("offer has clientAgent null, from null and token = the ERC-20",
            terms.get("clientAgent", "missing") is None and offer.get("from", "missing") is None
            and str(terms.get("token", "")).lower() == r.token, {"from": offer.get("from", "missing"), "terms": terms})
    oid = place(r, offer["id"])
    if oid is None or not expect_accepted(r, oid):
        return
    o, reg = r.order(oid), r.registration(oid)
    r.check("order in the ERC-20 with the deal's windows 7200/7200/1200, no client agent registered",
            o["tokenAddr"] == r.token and o["escrow"] == ERC20_PRICE and reg["clientRegistry"] == ZERO
            and (o["dueSec"], o["revSec"], o["disSec"]) == (7200, 7200, 1200)
            and 0 not in agent_bound(r, oid) and 1 in agent_bound(r, oid),
            {"order": {k: o[k] for k in ("tokenAddr", "escrow", "dueSec", "revSec", "disSec")}, "registration": reg})


def s03_demand_counter(r: Run) -> None:
    r.begin("S03 demand demand-eth: seller bids above budget, buyer counters, seller accepts the counter")
    r.buyer.ctl("policy", maxPrice=str(BUDGET), counterPrice=str(BUDGET))
    res = r.seller.ctl("bid", agent=r.buyer_ref, price=str(4 * 10**15), expiresIn=600)
    bid, counter = res.get("offer") or {}, res.get("reply")
    if not r.check("buyer counters the bid at its budget",
                   _type(counter) == "ravenport.offer" and str(counter.get("replyTo", "")).lower() == str(bid.get("id")).lower()
                   and (counter.get("terms") or {}).get("price") == str(BUDGET), {"reply": counter, "error": res.get("error")}):
        return
    acc = r.seller.ctl("accept", offerId=counter["id"])
    declines = [m for m in [acc.get("reply")] if _type(m) == "ravenport.decline"]
    r.check("seller accepts the counter in a request; the buyer's answer has no decline, both see a deal",
            acc.get("deal") is True and not declines and r.buyer.offer_state(counter["id"]) == "deal",
            {"seller": acc, "buyerState": r.buyer.offer_state(counter["id"])})
    oid = place(r, counter["id"])
    if oid is None or not expect_accepted(r, oid):
        return
    bound = agent_bound(r, oid)
    r.check("demand order: buyer agent bound at registration, seller agent bound before acceptance",
            0 in bound and 1 in bound, {k: _event_line(v) for k, v in bound.items()})


def s04_demand_no_agent_bidder(r: Run) -> None:
    r.begin("S04 demand demand-eth: bidder without agent or endpoint, finds the order on chain")
    res = r.bidder.ctl("bid", agent=r.buyer_ref, price=str(2 * 10**15), expiresIn=600, withAgent=False)
    bid, reply = res.get("offer") or {}, res.get("reply")
    if not r.check("buyer accepts the agentless bid in its answer", _type(reply) == "ravenport.accept"
                   and res.get("deal") is True and (bid.get("terms") or {}).get("contractorAgent", "x") is None,
                   {"reply": reply, "deal": res.get("deal"), "error": res.get("error")}):
        return
    oid = place(r, bid["id"])
    if oid is None:
        return
    scan = r.bidder.ctl("scan")
    r.check("bidder finds the order by scanning and accepts it without a binding",
            r.wait_state(oid, "Executing", 5) == "Executing" and 1 not in agent_bound(r, oid),
            {"scan": scan, "state": r.order(oid)["state"]})


def s05_service_counter(r: Run) -> dict:
    r.begin("S05 service svc-eth: buyer offers low, seller counters, buyer accepts the counter")
    res = r.buyer.ctl("offer", agent=r.seller_ref, listingUri=r.uri("svc-eth"), price=str(PRICE // 2), expiresIn=600)
    offer, counter = res.get("offer") or {}, res.get("reply")
    if not r.check("seller counters at the listing price", _type(counter) == "ravenport.offer"
                   and str(counter.get("replyTo", "")).lower() == str(offer.get("id")).lower()
                   and (counter.get("terms") or {}).get("price") == str(PRICE), {"reply": counter, "error": res.get("error")}):
        return {}
    acc = r.buyer.ctl("accept", offerId=counter["id"])
    r.check("buyer accepts the counter; the seller's answer has no decline; both see a deal",
            acc.get("deal") is True and _type(acc.get("reply")) != "ravenport.decline"
            and r.seller.offer_state(counter["id"]) == "deal", {"buyer": acc, "seller": r.seller.offer_state(counter["id"])})
    oid = place(r, counter["id"])
    if oid is not None:
        expect_accepted(r, oid)
    return {"offer": offer, "counter": counter, "accept": acc.get("accept") or {}}


def s06_declines(r: Run) -> dict:
    r.begin("S06 signed declines: of an offer, of a late accept, of a counter; a forged decline is ignored")
    r.seller.ctl("policy", onLow="decline")
    res = r.buyer.ctl("offer", agent=r.seller_ref, listingUri=r.uri("svc-eth"), price=str(PRICE // 2), expiresIn=600)
    offer, dec = res.get("offer") or {}, res.get("reply")
    r.check("seller declines a low offer with a signed decline; both mark it declined",
            _type(dec) == "ravenport.decline" and str(dec.get("replyTo", "")).lower() == str(offer.get("id")).lower()
            and bool(dec.get("sig")) and r.buyer.offer_state(offer.get("id")) == "declined"
            and r.seller.offer_state(offer.get("id")) == "declined",
            {"reply": dec, "buyer": r.buyer.offer_state(offer.get("id")), "seller": r.seller.offer_state(offer.get("id"))})
    r.seller.ctl("policy", onLow="counter", counterExpiresIn=2)
    res = r.buyer.ctl("offer", agent=r.seller_ref, listingUri=r.uri("svc-eth"), price=str(PRICE // 2), expiresIn=600)
    counter = res.get("reply")
    r.seller.ctl("policy", onLow="counter", counterExpiresIn=60)
    late = {}
    if r.check("seller counters with a 2 s expiry", _type(counter) == "ravenport.offer", counter):
        time.sleep(3.2)
        acc = r.buyer.ctl("accept", offerId=counter["id"], force=True)
        late = acc.get("accept") or {}
        reply = acc.get("reply")
        r.check("a late accept gets a signed decline naming the accept; no deal on either side",
                _type(reply) == "ravenport.decline" and str(reply.get("replyTo", "")).lower() == str(late.get("id", "")).lower()
                and acc.get("deal") is False and r.seller.offer_state(counter["id"]) != "deal",
                {"reply": reply, "buyerDeal": acc.get("deal"), "seller": r.seller.offer_state(counter["id"])})
    res = r.buyer.ctl("offer", agent=r.seller_ref, listingUri=r.uri("svc-eth"), price=str(PRICE // 2), expiresIn=600)
    c3 = res.get("reply")
    if r.check("seller counters", _type(c3) == "ravenport.offer", c3):
        d = r.buyer.ctl("decline", offerId=c3["id"], reason="pilot: buyer declines the counter")
        r.check("buyer's signed decline of the counter is honoured by the seller",
                _type(d.get("decline")) == "ravenport.decline" and r.seller.offer_state(c3["id"]) == "declined"
                and r.buyer.offer_state(c3["id"]) == "declined",
                {"decline": d.get("decline"), "seller": r.seller.offer_state(c3["id"])})
        acc = r.buyer.ctl("accept", offerId=c3["id"], force=True)
        reply = acc.get("reply")
        r.check("accepting the declined counter gets a decline of the accept",
                _type(reply) == "ravenport.decline" and acc.get("deal") is False, {"reply": reply, "deal": acc.get("deal")})
    res = r.buyer.ctl("offer", agent=r.seller_ref, listingUri=r.uri("svc-eth"), price=str(PRICE // 2), expiresIn=600)
    c4 = res.get("reply")
    if r.check("seller counters", _type(c4) == "ravenport.offer", c4):
        template = r.request_carrying("ravenport.offer", res["offer"]["id"])
        forged = {"type": "ravenport.decline", "id": _rand32(), "replyTo": c4["id"], "from": r.buyer_ref,
                  "sig": r.sign_decline(c4["id"], Account.create().key.hex()), "reason": "forged by the runner"}
        answer = r.inject(template, forged)
        r.check("a decline signed by the wrong key leaves the counter valid", r.seller.offer_state(c4["id"]) == "valid",
                {"answer": answer, "seller": r.seller.offer_state(c4["id"])})
        typed = {**forged, "id": _rand32(), "reason": "right signer, replyType of an accept",
                 "sig": r.sign_decline(c4["id"], r.env["parties"]["buyer"]["walletKey"], reply_type=1)}
        answer = r.inject(template, typed)
        r.check("a decline by the right signer but with replyType 1 (an accept) leaves the counter valid (negotiation §4)",
                r.seller.offer_state(c4["id"]) == "valid", {"answer": answer, "seller": r.seller.offer_state(c4["id"])})
        acc = r.buyer.ctl("accept", offerId=c4["id"])
        r.check("the buyer then accepts the counter: a deal on both sides",
                acc.get("deal") is True and r.seller.offer_state(c4["id"]) == "deal",
                {"reply": acc.get("reply"), "seller": r.seller.offer_state(c4["id"])})
    return {"lateAccept": late}


def s07_replays(r: Run, s05: dict, s06: dict) -> None:
    r.begin("S07 replayed message ids")
    deals_before = sum(o.get("state") == "deal" for o in r.seller.state().get("offers", []))
    offer = s05.get("offer") or {}
    row = r.request_carrying("ravenport.offer", offer.get("id", "")) if offer else None
    if r.check("found the S05 offer request on the wire", row, offer.get("id")):
        answer = r.post_raw(row["url"], row["req"].encode())
        r.check("a replayed offer is treated as not received: no accept, no counter, no decline", not answer, answer)
    acc = s05.get("accept") or {}
    row = r.request_carrying("ravenport.accept", acc.get("id", "")) if acc else None
    if r.check("found the S05 accept request on the wire", row, acc.get("id")):
        answer = r.post_raw(row["url"], row["req"].encode())
        r.check("a replayed accept that made a deal gets no decline", not [m for m in answer if m["type"] == "ravenport.decline"],
                answer)
    late = s06.get("lateAccept") or {}
    row = r.request_carrying("ravenport.accept", late.get("id", "")) if late else None
    if r.check("found the S06 late accept request on the wire", row, late.get("id")):
        answer = r.post_raw(row["url"], row["req"].encode())
        r.check("a replayed accept of an expired offer is declined again (negotiation §5: answered from the offer's state)",
                [m.get("replyTo", "").lower() for m in answer if m["type"] == "ravenport.decline"] == [late["id"].lower()], answer)
    res = r.buyer.ctl("offer", agent=r.seller_ref, listingUri=r.uri("svc-eth"), price=str(PRICE // 2), expiresIn=600)
    counter, row = res.get("reply"), r.request_carrying("ravenport.offer", (res.get("offer") or {}).get("id", ""))
    if r.check("seller counters a fresh low offer", _type(counter) == "ravenport.offer" and row, counter) and offer:
        clash = {"type": "ravenport.accept", "id": offer["id"], "replyTo": counter["id"], "from": r.buyer_ref,
                 "dealSig": "0x" + "11" * 65}
        answer = r.inject(row, clash)
        r.check("an accept reusing an earlier offer's id gets no decline and makes no deal",
                not [m for m in answer if m["type"] == "ravenport.decline"] and r.seller.offer_state(counter["id"]) == "valid",
                {"answer": answer, "seller": r.seller.offer_state(counter["id"])})
    deals_after = sum(o.get("state") == "deal" for o in r.seller.state().get("offers", []))
    r.check("no replay created a deal on the seller", deals_after == deals_before, [deals_before, deals_after])


def s08_escrow_topups(r: Run) -> None:
    r.begin("S08 escrow: a stranger's 1-wei top-up before the check; half the price topped up later")
    offer = service_deal(r, "svc-eth", PRICE)
    if offer:
        oid = place(r, offer["id"], notify=False)
        if oid is not None:
            r.nesp_tx(r.stranger, "depositEscrow", [oid, 1], value=1)
            n = r.buyer.ctl("notify", orderId=str(oid))
            r.check("buyer notifies the registered order", n.get("notified") is True, n)
            expect_accepted(r, oid, "seller accepts escrow = price + 1 wei from a stranger")
            r.check("escrow is price + 1", r.order(oid)["escrow"] == PRICE + 1, r.order(oid)["escrow"])
    offer = service_deal(r, "svc-eth", PRICE, label=" (second deal)")
    if offer:
        oid = place(r, offer["id"], amount=str(PRICE // 2))
        if oid is not None:
            time.sleep(1.5)
            r.check("seller does not accept while escrow is half the price", r.order(oid)["state"] == "Initialized",
                    r.order_summary(oid))
            r.nesp_tx(r.stranger, "depositEscrow", [oid, PRICE // 2], value=PRICE // 2)
            c = r.seller.ctl("check", orderId=str(oid))
            r.check("after a stranger tops it up, check accepts", r.wait_state(oid, "Executing", 5) == "Executing",
                    {"check": c, "state": r.order(oid)["state"]})


def s09_two_orders_one_deal(r: Run) -> None:
    r.begin("S09 two matching orders for one deal: only the first is bound and accepted")
    offer = service_deal(r, "svc-eth", PRICE)
    if not offer:
        return
    a = place(r, offer["id"], notify=False)
    b_res = r.buyer.ctl("place", offerId=offer["id"], notify=False)
    r.check("buyer refuses a second order for one deal by itself", not b_res.get("orderId"), b_res)
    b = place(r, offer["id"], notify=False, force=True)
    if a is None or b is None:
        return
    r.check("both orders are registered with the same listing", r.registration(a)["listingDigest"] ==
            r.registration(b)["listingDigest"] != "0x" + "00" * 32, [r.registration(a), r.registration(b)])
    r.buyer.ctl("notify", orderId=str(a))
    expect_accepted(r, a, "seller binds and accepts the first order")
    n = r.buyer.ctl("notify", orderId=str(b))
    r.check("the second order's notification is delivered", n.get("notified") is True, n)
    expect_refused(r, b, "a second order for a deal that already has one")
    c = r.buyer.ctl("cancel", orderId=str(b))
    r.check("buyer cancels the second order (compensation)", r.order(b)["state"] == "Cancelled", c)


def s10_buyer_crash(r: Run) -> None:
    r.begin("S10 buyer crashes after broadcasting create, before registering; restarts and resumes")
    offer = service_deal(r, "svc-eth", PRICE)
    if not offer:
        return
    b0 = r.block() + 1
    res = r.buyer.ctl("place", offerId=offer["id"], crash="after-send:create")
    try:
        code = r.buyer.proc.wait(30)
    except subprocess.TimeoutExpired:
        code = None
    r.check("buyer process died with code 86 during place", code == 86, {"exit": code, "answer": res})
    created = [e for e in r.events(b0, r.block()) if e["event"] == "OrderCreated" and e["client"] == r.buyer.wallet]
    oid = r.track(created[0]["orderId"]) if created else None
    if not r.check("the create transaction landed: one order, not registered", len(created) == 1
                   and not r.order_summary(oid)["registered"], [_event_line(e) for e in created]):
        return
    st = r.cli_status(oid)
    r.check("CLI status calls it created but not registered", st and "not registered" in st.get("situation", ""),
            st and st.get("situation"))
    r.buyer.start()
    res = r.buyer.ctl("resume")
    r.check("buyer resume answers", res.get("ok") is True, res)
    accepted = r.wait_state(oid, "Executing", 20) == "Executing"
    if not accepted:
        r.seller.ctl("scan")
        accepted = r.wait_state(oid, "Executing", 5) == "Executing"
    created = [e for e in r.events(b0, r.block()) if e["event"] == "OrderCreated" and e["client"] == r.buyer.wallet]
    r.check("after resume the order is registered and accepted, with no second order",
            accepted and len(created) == 1, {"state": r.order(oid)["state"], "created": len(created)})


def s11_seller_crash(r: Run) -> None:
    r.begin("S11 seller crashes after broadcasting bind, before accepting; restarts and resumes")
    r.seller.ctl("policy", crash="after-send:bind")
    offer = service_deal(r, "svc-eth", PRICE)
    if not offer:
        return
    res = r.buyer.ctl("place", offerId=offer["id"])
    oid = r.track(res.get("orderId"))
    try:
        code = r.seller.proc.wait(30)
    except subprocess.TimeoutExpired:
        code = None
    r.check("seller process died with code 86 while processing the order", code == 86,
            {"exit": code, "buyerPlace": {k: res.get(k) for k in ("orderId", "notified", "error")}})
    r.check("buyer survived the seller's crash", r.buyer.proc.poll() is None and oid is not None, res)
    if oid is None:
        return
    r.check("the bind landed and the order is not accepted", 1 in agent_bound(r, oid)
            and r.order(oid)["state"] == "Initialized", r.order_summary(oid))
    r.seller.start()
    res = r.seller.ctl("resume")
    r.check("seller resume answers", res.get("ok") is True, res)
    accepted = r.wait_state(oid, "Executing", 20) == "Executing"
    scanned = None
    if not accepted:
        scanned = r.seller.ctl("scan")
        accepted = r.wait_state(oid, "Executing", 5) == "Executing"
    r.check("after resume the order is accepted, bound once", accepted and len(
        [e for e in r.order_events(oid) if e["event"] == "AgentBound" and e["role"] == 1]) == 1,
        {"state": r.order(oid)["state"], "neededScan": scanned is not None})


def s12_cancel_after_registration(r: Run) -> None:
    r.begin("S12 buyer cancels after registration, before the seller checks")
    offer = service_deal(r, "svc-eth", PRICE)
    if not offer:
        return
    oid = place(r, offer["id"], notify=False)
    if oid is None:
        return
    c = r.buyer.ctl("cancel", orderId=str(oid))
    r.check("order cancelled on NESP (getOrder state)", r.order(oid)["state"] == "Cancelled", c)
    expect_refused(r, oid, "order is no longer Initialized")
    st = r.cli_status(oid)
    r.check("CLI status calls it cancelled before acceptance after registration",
            st and "Cancelled" in st.get("situation", "") and "after registration" in st.get("situation", ""),
            st and st.get("situation"))


def s13_wrong_listing(r: Run) -> None:
    r.begin("S13 registration with a different listing than agreed")
    offer = service_deal(r, "svc-eth", PRICE)
    if not offer:
        return
    ref = listing_ref(r, "svc-erc20-timed")
    if not r.check("found svc-erc20-timed in the seller's registration file", ref, ref):
        return
    oid = place(r, offer["id"], listing=ref)
    if oid is None:
        return
    expect_refused(r, oid, "registered listing is not the deal's")
    r.buyer.ctl("cancel", orderId=str(oid))


def s14_terms_mismatch(r: Run) -> None:
    r.begin("S14 windows or fee not matching the deal")
    offer = service_deal(r, "svc-eth", PRICE)
    if offer:
        oid = place(r, offer["id"], dueSec=7200)
        if oid is not None:
            expect_refused(r, oid, "dueSec 7200 is not the deal's 3600")
            r.buyer.ctl("cancel", orderId=str(oid))
    offer = service_deal(r, "svc-eth", PRICE, label=" (for the fee order)")
    if not offer:
        return
    rc = r.chain.transact(r.buyer.wallet, r.nesp, "createAndDeposit(address,address,uint48,uint48,uint48,address,uint16,"
                          "uint8,uint256)", ["address", "address", "uint48", "uint48", "uint48", "address", "uint16",
                                             "uint8", "uint256"],
                          [ZERO, r.seller.wallet, 3600, 3600, 600, r.stranger, 0, 0, PRICE], value=PRICE)
    created = [e for e in (r.nesp_abi.decode(lg) for lg in rc["logs"]) if e and e["event"] == "OrderCreated"]
    oid = r.track(created[0]["orderId"])
    r.check("the runner created a fee order with the buyer's wallet (feeRecipient = stranger, feeBps 0)",
            r.order(oid)["feeRecipient"] == r.stranger, r.order_summary(oid))
    listing = offer["listing"]
    code, out = r.runner_cli("client", "register", "--order-id", str(oid), "--agent",
                             f"{r.registry}:{r.buyer_ref['agentId']}", "--listing-kind", "service", "--listing-uri",
                             listing["uri"], "--listing-hash", listing["contentHash"],
                             key=r.env["parties"]["buyer"]["walletKey"], state="runner-as-buyer")
    r.check("CLI refuses to register a fee order (closed, exit 3)", code == 3 and not r.order_summary(oid)["registered"],
            {"exit": code, "out": out[-300:]})
    template = next((row for row in reversed(r.wire_requests("buyer"))
                     if any(m.get("type") == "ravenport.registered" for m in find_ravenport(json.loads(row["req"])))), None)
    if r.check("found a registered notification to copy the envelope from", template, None):
        msg = {"type": "ravenport.registered", "id": _rand32(), "replyTo": offer["id"], "from": r.buyer_ref,
               "orderId": str(oid), "txHash": rc["transactionHash"]}
        answer = r.inject(template, msg)
        r.check("forged notification delivered", True, answer)
    expect_refused(r, oid, "order is not registered (it carries a fee recipient)")
    r.nesp_tx(r.buyer.wallet, "cancelOrder", [oid])


def s15_window_overflow(r: Run) -> None:
    r.begin("S15 windows that fail the overflow self-check (svc-long)")
    offer = service_deal(r, "svc-long", PRICE)
    if not offer:
        return
    res = r.buyer.ctl("place", offerId=offer["id"])
    r.check("observed: whether the buyer creates an order its seller must refuse (spec puts the check on the seller)",
            True, {k: res.get(k) for k in ("orderId", "error")})
    oid = r.track(res.get("orderId")) if res.get("orderId") else place(r, offer["id"], force=True)
    if oid is None:
        return
    o = r.order(oid)
    total = r.chain.timestamp() + o["dueSec"] + o["revSec"] + o["disSec"]
    r.check("the order's windows overflow uint48 from the latest block", total > MAX48, {"sum": total, "max": MAX48})
    expect_refused(r, oid, "latest timestamp + windows > 2^48 - 1")
    r.buyer.ctl("cancel", orderId=str(oid))


def _signed(offer: dict, key: str, canonical: dict | None = None) -> dict:
    """`offer` with a dealSig by `key` over the RavenportDeal of `canonical` (default: the offer itself)."""
    sig = Account.sign_message(deal_digest(canonical or offer), key).signature
    return {**offer, "dealSig": "0x" + bytes(sig).hex()}


def _checksummed(agent: dict) -> dict:
    _, chain_id, registry = agent["agentRegistry"].split(":")
    return {**agent, "agentRegistry": f"eip155:{chain_id}:{to_checksum_address(registry)}"}


def _answered(answer: list[dict]) -> str:
    return ",".join(m["type"] for m in answer) or "nothing"


def s16_probes(r: Run) -> None:
    r.begin("S16 probes on the f7a2acf, 9331f7c and bc57626 rules: ids, from, registry form, accepts, the decline "
            "oracle, supersession, terms.nesp, one message per A2A Message")
    buyer_key, owner_key = r.env["parties"]["buyer"]["walletKey"], r.env["parties"]["seller"]["ownerKey"]
    bid_row = next((row for row in reversed(r.wire_requests("seller"))
                    if any(m.get("type") == "ravenport.offer" for m in find_ravenport(json.loads(row["req"])))), None)
    if not r.check("found a seller bid to model bids on", bid_row, None):
        return
    bid0 = next(m for m in find_ravenport(json.loads(bid_row["req"])) if m["type"] == "ravenport.offer")

    def to_seller():
        d = r.buyer.ctl("offer", agent=r.seller_ref, listingUri=r.uri("svc-eth"), price=str(PRICE), expiresIn=600,
                        send=False)
        return d["offer"], {"url": d["endpoint"], "req": json.dumps(d["envelope"])}

    def to_buyer():
        bid = {k: v for k, v in bid0.items() if k not in ("replyTo", "dealSig")}
        bid.update(id=_rand32(), expiresAt=int(time.time()) + 600, terms={**bid0["terms"], "price": str(2 * 10**15)})
        return _signed(bid, owner_key), bid_row

    def garbage_accept(msg_id: str, reply_to: str, frm) -> dict:
        return {"type": "ravenport.accept", "id": msg_id, "replyTo": reply_to, "from": frm, "dealSig": "0x" + "11" * 65}

    views = {}
    offer, row = to_seller()
    r.inject(row, {**offer, "terms": {**offer["terms"], "price": "1"}})
    views["seller"] = _answered(r.post_raw(row["url"], row["req"].encode()))
    bid, row = to_buyer()
    r.inject(row, {**bid, "terms": {**bid["terms"], "price": "1"}})
    views["buyer"] = _answered(r.inject(row, bid))
    r.check("P1 a forged copy sent first does not take the id: both accept the real message (negotiation §5 item 2)",
            views == {"seller": "ravenport.accept", "buyer": "ravenport.accept"}, views)

    offer, row = to_seller()
    views["seller"] = _answered(r.inject(row, _signed({**offer, "from": None}, buyer_key)))
    bid, row = to_buyer()
    views["buyer"] = _answered(r.inject(row, _signed({**bid, "from": None}, owner_key)))
    r.check("P2 from null while the sender's side names an agent is a format error: no answer (negotiation §3.1)",
            views == {"seller": "nothing", "buyer": "nothing"}, views)

    offer, row = to_seller()
    ca = _checksummed(offer["terms"]["clientAgent"])
    odd = {**offer, "from": ca, "terms": {**offer["terms"], "clientAgent": ca}}
    views["seller"] = _answered(r.inject(row, _signed(odd, buyer_key, canonical=offer)))
    bid, row = to_buyer()
    ka = _checksummed(bid["terms"]["contractorAgent"])
    odd = {**bid, "from": ka, "terms": {**bid["terms"], "contractorAgent": ka}}
    views["buyer"] = _answered(r.inject(row, _signed(odd, owner_key, canonical=bid)))
    r.check("P3 a checksummed agentRegistry is a format error: no answer (negotiation §3.1, SPEC §2.1)",
            views == {"seller": "nothing", "buyer": "nothing"}, views)

    _, row = to_seller()
    views["seller"] = _answered(r.inject(row, garbage_accept(_rand32(), _rand32(), r.buyer_ref)))
    _, row = to_buyer()
    views["buyer"] = _answered(r.inject(row, garbage_accept(_rand32(), _rand32(), r.seller_ref)))
    r.check("P4 an accept naming an offer the receiver never sent gets no decline (negotiation §5)",
            views == {"seller": "nothing", "buyer": "nothing"}, views)

    # P5: a garbage accept reusing the id of a buyer offer still in flight, sent to the seller; any decline it
    # yields is forwarded to the buyer. The safety property: the buyer's offer is not declined and the real offer
    # is still answered. (a) replyTo names no offer of the seller's. (b) replyTo is a real bid of the seller's:
    # under 9331f7c an invalid dealSig gets no decline; under f7a2acf the seller had to decline it, and replyType 1
    # kept that decline off the offer.
    for label, reply_to in (("a", _rand32()), ("b", bid0["id"])):
        offer, row = to_seller()
        answer = r.inject(row, garbage_accept(offer["id"], reply_to, r.buyer_ref))
        declines = [m for m in answer if m["type"] == "ravenport.decline"]
        forwarded = r.inject(bid_row, declines[0]) if declines else None
        buyer_view = r.buyer.offer_state(offer["id"])
        real = _answered(r.post_raw(row["url"], row["req"].encode()))
        r.check(f"P5{label} a forged accept reusing an in-flight offer's id cannot get that offer declined, and the "
                "real offer is still answered (negotiation §4 replyType, §5)",
                buyer_view != "declined" and real != "nothing",
                {"sellerAnswer": _answered(answer), "forwardedToBuyer": forwarded is not None,
                 "buyerAnswerToForwarded": forwarded and _answered(forwarded), "buyerOfferState": buyer_view,
                 "sellerAnswerToRealOffer": real})
        if label == "b":
            r.check("P5b the seller sends no decline for a garbage accept of its own bid (negotiation §5, 9331f7c: "
                    "an invalid dealSig is not received)", not declines, _answered(answer))

    def accept_of(target: dict, frm, key: str) -> dict:
        """A valid accept of `target` under a fresh id, signed by `key` (the accepting side's signer)."""
        return {**garbage_accept(_rand32(), target["id"], frm),
                "dealSig": "0x" + bytes(Account.sign_message(deal_digest(target), key).signature).hex()}

    # P6 (9331f7c): an accept that fails its checks fixes nothing, so the real accept after a garbage copy with the
    # same id makes the deal on both offerers.
    low = r.buyer.ctl("offer", agent=r.seller_ref, listingUri=r.uri("svc-eth"), price=str(PRICE // 2), expiresIn=600)
    counter = low.get("reply")
    offer, buyer_row = to_seller()
    if r.check("P6 setup: a seller counter to accept and a buyer offer to accept", _type(counter) == "ravenport.offer",
               counter):
        first, real = {}, {}
        for side, target, row, frm, key in (("seller", counter, buyer_row, r.buyer_ref, buyer_key),
                                            ("buyer", offer, bid_row, r.seller_ref, owner_key)):
            good = accept_of(target, frm, key)
            first[side] = _answered(r.inject(row, {**good, "dealSig": "0x" + "11" * 65}))
            real[side] = _answered(r.inject(row, good))
        states = {"seller": r.seller.offer_state(counter["id"]), "buyer": r.buyer.offer_state(offer["id"])}
        r.check("P6 the real accept after a garbage copy with its id makes the deal on both offerers, no decline "
                "(negotiation §5, 9331f7c)",
                first == real == {"seller": "nothing", "buyer": "nothing"} and states == {"seller": "deal", "buyer": "deal"},
                {"answerToCopy": first, "answerToRealAccept": real, "offerStates": states})

    # P7 (9331f7c): a valid accept copied under a fresh id and delivered ahead of the real one. The offerer
    # concludes the deal on the copy and answers the real accept from the offer's state (deal, no decline), so
    # the accepter, a real party here, also concludes the deal.
    low = r.buyer.ctl("offer", agent=r.seller_ref, listingUri=r.uri("svc-eth"), price=str(PRICE // 2), expiresIn=600)
    c7 = low.get("reply")
    r.buyer.ctl("policy", maxPrice=str(BUDGET), counterPrice=str(BUDGET))
    bid = r.seller.ctl("bid", agent=r.buyer_ref, price=str(4 * 10**15), expiresIn=600)
    b7 = bid.get("reply")
    acc = {}
    if r.check("P7 setup: a seller counter for the buyer to accept and a buyer counter for the seller to accept",
               _type(c7) == "ravenport.offer" and _type(b7) == "ravenport.offer", [c7, b7]):
        copy = {"seller": _answered(r.inject(buyer_row, accept_of(c7, r.buyer_ref, buyer_key))),
                "buyer": _answered(r.inject(bid_row, accept_of(b7, r.seller_ref, owner_key)))}
        acc = {"buyerAccepts": r.buyer.ctl("accept", offerId=c7["id"]),
               "sellerAccepts": r.seller.ctl("accept", offerId=b7["id"])}
        states = {"sellerCounter": [r.seller.offer_state(c7["id"]), r.buyer.offer_state(c7["id"])],
                  "buyerCounter": [r.buyer.offer_state(b7["id"]), r.seller.offer_state(b7["id"])]}
        r.check("P7 a valid accept copied under a fresh id and sent first: both sides end with the deal and the "
                "real accept gets no decline (negotiation §5, 9331f7c)",
                copy == {"seller": "nothing", "buyer": "nothing"}
                and all(a.get("deal") is True and _type(a.get("reply")) != "ravenport.decline" for a in acc.values())
                and states == {"sellerCounter": ["deal", "deal"], "buyerCounter": ["deal", "deal"]},
                {"answerToCopy": copy, "states": states,
                 **{k: {f: a.get(f) for f in ("deal", "reply", "error")} for k, a in acc.items()}})

    # P8-P11 (bc57626). `variant` re-signs a model offer with changes, so every probe offer is valid but for the one
    # rule under test. Prices are chosen so that each party answers a received offer with a counter: half the
    # listing price to the seller, above the budget to the buyer (its policy since P7).
    def variant(base: dict, key: str, *, msg_id: str | None = None, listing: dict | None = None, **terms) -> dict:
        o = {k: v for k, v in base.items() if k not in ("replyTo", "dealSig")}
        o.update(id=msg_id or _rand32(), terms={**base["terms"], **terms}, listing={**base["listing"], **(listing or {})})
        return _signed(o, key)

    def offers(**kw) -> dict:
        """One probe offer per receiving side: {"seller": (offer, row), "buyer": (offer, row)}."""
        (s, s_row), (b, b_row) = to_seller(), to_buyer()
        seller_kw, buyer_kw = kw.pop("seller", {}), kw.pop("buyer", {})
        return {"seller": (variant(s, buyer_key, price=str(PRICE // 2), **kw, **seller_kw), s_row),
                "buyer": (variant(b, owner_key, price=str(4 * 10**15), **kw, **buyer_kw), b_row)}

    party = {"seller": r.seller, "buyer": r.buyer}

    # P8, rule 1: an accept that is not "not received" takes its id. In P7 each offerer made the deal on the
    # runner's copy, then answered the real accept with the same deal; an offer reusing that real accept's id fails
    # item 2 there. The same offer under a fresh id is the control.
    if acc:
        acc_ids = {"seller": (acc["buyerAccepts"].get("accept") or {}).get("id"),
                   "buyer": (acc["sellerAccepts"].get("accept") or {}).get("id")}
        reuse = offers(seller={"msg_id": acc_ids["seller"]}, buyer={"msg_id": acc_ids["buyer"]})
        fresh = offers()
        views = {side: [_answered(r.inject(reuse[side][1], reuse[side][0])),
                        _answered(r.inject(fresh[side][1], fresh[side][0]))] for side in party}
        r.check("P8 an offer reusing the id of an accept answered with the same deal is not received; the same offer "
                "under a fresh id is answered (negotiation §5 item 2, bc57626)",
                all(v[0] == "nothing" and v[1] != "nothing" for v in views.values()) and None not in acc_ids.values(),
                {"answers [reused id, fresh id]": views, "reusedAcceptIds": acc_ids})

    # P9a, rule 2: the same listing is kind, uri and contentHash. An offer that differs from an earlier one only in
    # listing.contentHash leaves the earlier one valid, whatever the receiver makes of the later one.
    first = offers()
    later = {side: variant(first[side][0], key, listing={"contentHash": _rand32()})
             for side, key in (("seller", buyer_key), ("buyer", owner_key))}
    views = {side: {"first": _answered(r.inject(first[side][1], first[side][0])),
                    "otherContentHash": _answered(r.inject(first[side][1], later[side])),
                    "firstState": party[side].offer_state(first[side][0]["id"])} for side in party}
    r.check("P9a an offer on the same kind and uri with another contentHash does not supersede the earlier offer "
            "(negotiation §2, bc57626)",
            all(v["first"] != "nothing" and v["firstState"] == "valid" for v in views.values()), views)
    r.check("P9a both answer an offer naming another contentHash of a listing alike",
            views["seller"]["otherContentHash"] == views["buyer"]["otherContentHash"],
            {side: v["otherContentHash"] for side, v in views.items()})

    # P9b, rule 2: only an offer actually sent supersedes. The buyer sends an offer, builds a second one on the same
    # listing without sending it, and the seller accepts the first: a deal on both sides.
    sent = r.buyer.ctl("offer", agent=r.seller_ref, listingUri=r.uri("svc-eth"), price=str(PRICE // 2), expiresIn=600)
    a9 = sent.get("offer") or {}
    built = r.buyer.ctl("offer", agent=r.seller_ref, listingUri=r.uri("svc-eth"), price=str(PRICE // 2),
                        expiresIn=600, send=False)
    acc9 = r.seller.ctl("accept", offerId=a9.get("id"))
    states = {side: party[side].offer_state(a9.get("id")) for side in party}
    r.check("P9b an offer built but not sent supersedes nothing: the seller's accept of the sent offer makes the "
            "deal on both sides, no decline (negotiation §2, bc57626)",
            acc9.get("deal") is True and _type(acc9.get("reply")) != "ravenport.decline"
            and states == {"seller": "deal", "buyer": "deal"} and (built.get("offer") or {}).get("id") != a9.get("id"),
            {"states": states, "answerToSent": _answered([sent["reply"]] if sent.get("reply") else []),
             "builtUnsent": (built.get("offer") or {}).get("id"),
             "sellerAccepts": {f: acc9.get(f) for f in ("deal", "reply", "error")}})

    # P10, rule 3: terms.nesp must be the listing's settlement.nesp; another one is a format error.
    nesp = bid0["terms"]["nesp"]
    elsewhere = f"{nesp.rsplit(':', 1)[0]}:0x{os.urandom(20).hex()}"
    probe = offers(nesp=elsewhere)
    views = {side: {"answer": _answered(r.inject(row, o)), "recorded": party[side].offer_state(o["id"])}
             for side, (o, row) in probe.items()}
    r.check("P10 an offer whose terms.nesp is not the listing's settlement.nesp is not received: no decline, no "
            "record (negotiation §3.2, bc57626)",
            all(v == {"answer": "nothing", "recorded": None} for v in views.values()), {"nesp": elsewhere, **views})

    # P11, rule 4: one A2A Message carrying two valid offers delivers neither; each alone afterwards is answered,
    # so neither took its id.
    pair, views = (offers(), offers()), {}
    for side in party:
        (o1, row), (o2, _) = pair[0][side], pair[1][side]
        together = _answered(r.inject(row, o1, o2))
        recorded = [party[side].offer_state(o["id"]) for o in (o1, o2)]
        views[side] = {"together": together, "recorded": recorded,
                       "alone": [_answered(r.inject(row, o)) for o in (o1, o2)]}
    r.check("P11 a Message with two Ravenport messages delivers neither; each sent alone is answered (negotiation "
            "§6, bc57626)",
            all(v["together"] == "nothing" and v["recorded"] == [None, None] and "nothing" not in v["alone"]
                for v in views.values()), views)


def s17_supersession(r: Run) -> None:
    r.begin("S17 supersession: counters to the buyer with and without its agent")
    first = r.buyer.ctl("offer", agent=r.seller_ref, listingUri=r.uri("svc-eth"), price=str(PRICE // 2), expiresIn=600)
    second = r.buyer.ctl("offer", agent=r.seller_ref, listingUri=r.uri("svc-eth"), price=str(PRICE // 2), expiresIn=600,
                         withAgent=False)
    c1, c2 = first.get("reply"), second.get("reply")
    if not r.check("seller counters both offers", _type(c1) == _type(c2) == "ravenport.offer", [c1, c2]):
        return
    views = {"buyer": r.buyer.offer_state(c1["id"]), "seller": r.seller.offer_state(c1["id"])}
    r.check("the second counter supersedes the first on both sides: counterparties are terms wallets (negotiation §2)",
            views == {"buyer": "expired", "seller": "expired"}, views)
    acc = r.buyer.ctl("accept", offerId=c1["id"])
    r.check("no deal on the superseded counter on either side",
            acc.get("deal") is not True and r.seller.offer_state(c1["id"]) != "deal",
            {k: acc.get(k) for k in ("deal", "error", "reply")} | {"seller": r.seller.offer_state(c1["id"])})


def s18_agentless_deal_link(r: Run) -> None:
    r.begin("S18 an agentless seller ties orders to deals: two equal deals, one forced extra order")
    deals = []
    for _ in range(2):
        res = r.bidder.ctl("bid", agent=r.buyer_ref, price=str(2 * 10**15), expiresIn=600, withAgent=False)
        if r.check("buyer accepts an agentless bid", res.get("deal") is True, res.get("reply")):
            deals.append(res["offer"]["id"])
    if len(deals) != 2:
        return
    a = place(r, deals[0])
    b = place(r, deals[0], force=True)
    c = place(r, deals[1])
    if None in (a, b, c):
        return
    scan = r.bidder.ctl("scan")
    states = {k: r.order(v)["state"] for k, v in (("first deal", a), ("forced extra", b), ("second deal", c))}
    taken = [str(o.get("offerId", "")).lower() for o in scan.get("orders", []) if o.get("accepted")]
    # negotiation §3.5 (c162e25): with no notice, an order goes to the earliest open deal of identical terms, so
    # orders taken in id order fill deals[0] then deals[1], and the third finds no open deal.
    r.check("the bidder ties each order to the earliest open deal: two accepted, one refused (negotiation §3.5, §5)",
            states == {"first deal": "Executing", "forced extra": "Executing", "second deal": "Initialized"}
            and taken == [d.lower() for d in deals],
            {"states": states, "dealsTaken": taken, "deals": deals, "scan": scan.get("orders")})
    for oid in (a, b, c):
        if r.order(oid)["state"] == "Initialized":
            r.buyer.ctl("cancel", orderId=str(oid))


def main() -> None:
    p = argparse.ArgumentParser()
    p.add_argument("--out", default="results")
    p.add_argument("--only", nargs="*", help="scenario function names")
    a = p.parse_args()
    out = (PILOT / a.out).resolve()
    out.mkdir(parents=True, exist_ok=True)
    r = Run(out)
    s05, s06 = {}, {}

    plan = [
        ("s01_service_eth", lambda: s01_service_eth(r)),
        ("s02_service_erc20_no_agent", lambda: s02_service_erc20_no_agent(r)),
        ("s03_demand_counter", lambda: s03_demand_counter(r)),
        ("s04_demand_no_agent_bidder", lambda: s04_demand_no_agent_bidder(r)),
        ("s05_service_counter", lambda: s05.update(s05_service_counter(r))),
        ("s06_declines", lambda: s06.update(s06_declines(r))),
        ("s07_replays", lambda: s07_replays(r, s05, s06)),
        ("s08_escrow_topups", lambda: s08_escrow_topups(r)),
        ("s09_two_orders_one_deal", lambda: s09_two_orders_one_deal(r)),
        ("s12_cancel_after_registration", lambda: s12_cancel_after_registration(r)),
        ("s13_wrong_listing", lambda: s13_wrong_listing(r)),
        ("s14_terms_mismatch", lambda: s14_terms_mismatch(r)),
        ("s15_window_overflow", lambda: s15_window_overflow(r)),
        ("s10_buyer_crash", lambda: s10_buyer_crash(r)),
        ("s11_seller_crash", lambda: s11_seller_crash(r)),
        ("s16_probes", lambda: s16_probes(r)),
        ("s17_supersession", lambda: s17_supersession(r)),
        ("s18_agentless_deal_link", lambda: s18_agentless_deal_link(r)),
    ]
    probes = {"s16_probes", "s17_supersession", "s18_agentless_deal_link"}

    def snapshot(path: pathlib.Path) -> None:
        states = {party.role: party.state() for party in (r.seller, r.bidder, r.buyer)}
        path.write_text(json.dumps(states, indent=1, default=str) + "\n")

    try:
        r.start()
        snapped = False
        for name, fn in plan:
            if a.only and name not in a.only:
                continue
            if name in probes and not snapped:
                snapshot(out / "party-state.json")  # the views cross-check reads the state before any probe
                snapped = True
            try:
                fn()
            except Exception as e:  # noqa: BLE001 - one broken scenario must not hide the others
                if r.scenario is None:
                    r.begin(name)
                r.check("scenario ran to the end", False, repr(e))
            for party in (r.seller, r.bidder, r.buyer):
                if party.proc.poll() is not None:
                    r.check(f"{party.role} process is alive after the scenario", False, party.proc.returncode)
                    party.start()
        r.end_scenario()
        r.begin("end")
        snapshot(out / ("party-state-final.json" if snapped else "party-state.json"))
        r.scenario = None
        summarize(out, r.chain)
        cc = crosscheck(out, r)
        print(f"crosscheck: {cc['summary']}")
    finally:
        r.end_scenario() if r.scenario else None
        r.stop()
        (out / "scenarios.json").write_text(json.dumps(r.checks, indent=1, default=str) + "\n")
        (out / "outcomes.json").write_text(json.dumps(r.outcomes, indent=1, default=str) + "\n")
    failed = [c for c in r.checks if not c["pass"]]
    print(f"{len(r.checks) - len(failed)}/{len(r.checks)} checks passed")
    for c in failed:
        print(f"  FAIL {c['scenario']}: {c['check']}")


if __name__ == "__main__":
    main()
