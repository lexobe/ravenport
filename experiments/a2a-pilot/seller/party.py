"""The seller or bidder process: published documents, the A2A endpoint and the control ops of control-api.md."""

import json
import queue
import threading
import traceback

from . import a2a
from .chain import Chain
from .codec import AgentRef, FormatError, p_agent_loose, p_hex, p_uint_str, parse_message
from .eip712 import REPLY_TO_ACCEPT, REPLY_TO_OFFER, address_of, deal_digest, decline_digest
from .negotiation import Me, Negotiation, Policy
from .orders import Orders
from .publish import A2A_PATH, seller_listings, site
from .store import Store

JSON = "application/json"


class Party:
    def __init__(self, env: dict, role: str):
        p = env["parties"][role]
        self.env, self.role = env, role
        self.chain = Chain(env["rpcUrl"], env["chainId"], env["nespArtifact"])
        registry = env["contracts"]["identityRegistry"].lower()
        agent = AgentRef(env["chainId"], registry, int(p["agentId"])) if p.get("agentId") is not None else None
        self.me = Me(role, address_of(p["walletKey"]), p["walletKey"], agent, p.get("ownerKey"))
        self.store = Store(p["stateDir"])
        listings = seller_listings(env, agent) if role == "seller" and agent else []
        self.files = site(p["baseUrl"], agent, p["ownerKey"], f"pilot {role}", listings) if agent else {}
        self.policy = Policy()
        supported = self.chain.supported_nesp(env["contracts"]["ravenport"].lower())
        self.neg = Negotiation(self.store, self.chain, self.me, {x.ref.uri: x for x in listings}, self.policy, supported)
        self.orders = Orders(self.neg, env, p["stateDir"])
        self._crash_lock = threading.Lock()
        self.queue: queue.Queue[str] = queue.Queue()
        threading.Thread(target=self._worker, daemon=True).start()

    # ---------- policy crash: consumed by the next order that reaches a chain step ----------

    def take_crash(self) -> str | None:
        with self._crash_lock:
            crash, self.policy.crash = self.policy.crash, None
            return crash

    def _worker(self) -> None:
        while True:
            key = self.queue.get()
            self.orders.advance(key, self.take_crash)

    # ---------- HTTP ----------

    def handle(self, method: str, path: str, body: bytes) -> tuple[int, str, bytes]:
        path = path.split("?")[0]
        if method == "GET" and path in self.files:
            return 200, JSON, self.files[path]
        if method == "POST" and path == A2A_PATH and self.me.agent is not None:
            return 200, JSON, self.a2a(body)
        if path.startswith("/control/"):
            return 200, JSON, self.control(path.removeprefix("/control/"), body)
        return 404, JSON, b'{"error": "not found"}'

    def a2a(self, body: bytes) -> bytes:
        try:
            rid, msg = a2a.parse_request(body)
        except ValueError as e:
            return a2a.error(e.args[2], e.args[1], e.args[0])
        context_id = msg.get("contextId") if isinstance(msg.get("contextId"), str) else None
        replies, keys, notes = self.neg.on_request(a2a.data_parts(msg), context_id)
        for key in keys:
            self.queue.put(key)
        return a2a.response(rid, replies, context_id, "; ".join(notes) or None)

    def control(self, op: str, body: bytes) -> bytes:
        try:
            args = json.loads(body) if body else {}
            if not isinstance(args, dict):
                raise ValueError("body must be a JSON object")
            fn = getattr(self, "op_" + op, None)
            if fn is None:
                raise ValueError(f"unknown op {op!r}")
            out = {"ok": True, **fn(args)}
        except (ValueError, FormatError, KeyError) as e:
            out = {"ok": False, "error": f"{e.__class__.__name__}: {e}"}
        except Exception as e:
            out = {"ok": False, "error": f"{e!r}", "trace": traceback.format_exc()[-1500:]}
        return json.dumps(out).encode()

    # ---------- control ops ----------

    def op_state(self, _a: dict) -> dict:
        with self.store.lock:
            offers = [{"id": rid, "sentByMe": r["sentByMe"], "state": self.neg.offer_state(r),
                       "listingUri": r["msg"]["listing"]["uri"], "price": r["msg"]["terms"]["price"],
                       "replyTo": r["msg"].get("replyTo"), "expiresAt": r["msg"]["expiresAt"],
                       "acceptId": r.get("acceptId"), "orderKey": r.get("orderKey")}
                      for rid, r in self.store.msgs.items() if r["type"] == "ravenport.offer"]
            orders = [{"orderId": r["orderId"], "offerId": r.get("offerId"), "status": r["status"],
                       "reasons": r["reasons"], "chainId": r["chainId"], "nesp": r["nesp"]}
                      for r in self.store.orders.values()]
            return {"role": self.role, "wallet": self.me.wallet,
                    "agent": self.me.agent.json() if self.me.agent else None,
                    "offers": offers, "orders": orders, "log": list(self.store.data["log"])}

    def op_digest(self, a: dict) -> dict:
        if "offer" in a:
            o = {"type": "ravenport.offer", "from": None, "dealSig": "0x", **a["offer"]}
            return {"digest": "0x" + deal_digest(parse_message(o, zero_windows_ok=True)).hex()}
        if "decline" in a:
            reply_type = a.get("replyType")
            if reply_type not in (REPLY_TO_OFFER, REPLY_TO_ACCEPT) or type(reply_type) is not int:
                raise ValueError("replyType is 0 (the decline is of an offer) or 1 (of an accept)")
            reply_to = p_hex(a["decline"].get("replyTo"), 32, "replyTo")
            return {"digest": "0x" + decline_digest(reply_to, reply_type).hex()}
        raise ValueError("give offer or decline")

    def op_resume(self, _a: dict) -> dict:
        return {"done": self.orders.resume()}

    def op_accept(self, a: dict) -> dict:
        return self.neg.accept(p_hex(a.get("offerId"), 32, "offerId"), bool(a.get("force", False)))

    def op_decline(self, a: dict) -> dict:
        return self.neg.decline(p_hex(a.get("offerId"), 32, "offerId"), a.get("reason"))

    def op_policy(self, a: dict) -> dict:
        on_low = a.get("onLow", "counter")
        if on_low not in ("counter", "decline"):
            raise ValueError("onLow is counter or decline")
        with self._crash_lock:
            self.policy.min_price = None if a.get("minPrice") is None else p_uint_str(str(a["minPrice"]), "minPrice")
            self.policy.on_low = on_low
            self.policy.counter_expires_in = int(a.get("counterExpiresIn", 60))
            self.policy.crash = a.get("crash")
        return {"policy": vars(self.policy)}

    def op_bid(self, a: dict) -> dict:
        agent = p_agent_loose(a.get("agent"), "agent")  # a control body, not a signed message: any spelling
        with_agent = bool(a.get("withAgent", True)) and self.me.agent is not None
        return self.neg.bid(agent, p_uint_str(str(a.get("price")), "price"), int(a.get("expiresIn", 60)), with_agent)

    def op_check(self, a: dict) -> dict:
        return self.orders.check(p_uint_str(str(a.get("orderId")), "orderId"), self.take_crash)

    def op_scan(self, _a: dict) -> dict:
        return {"orders": self.orders.scan(self.take_crash)}
