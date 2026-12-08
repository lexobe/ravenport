"""A minimal seller (agent 1) and bidder (no agent) for the buyer's self-test.

Written by the buyer's author from the same reading of the spec, so it proves round trips and on-chain
acceptance, not independent agreement. That is the pilot's job.
"""

import json
import time
import uuid

from eth_abi import decode

import transport

from .eip712 import AUTH, ZERO_ADDR, address_of, checksum, domain_separator, keccak, sign, typed_digest
from .party import (NEG_EXT, REG_TYPE, SERVICE, a2a_message, auth_values, deal_digest, listing_digest,
                    ravenport_parts, rand32)
from .rpc import Nesp, Rpc

PRICE = 1_000_000_000_000_000


class StandInSeller:
    def __init__(self, env: dict):
        me = env["parties"]["seller"]
        self.chain_id, self.base, self.port = env["chainId"], me["baseUrl"], me["port"]
        with open(env["nespAbi"]) as f:
            self.nespi = Nesp(json.load(f)["abi"])
        self.rpc = Rpc(env["rpcUrl"], self.chain_id, self.nespi)
        self.ravenport = env["contracts"]["ravenport"].lower()
        self.nesp = self.rpc.view(self.ravenport, "nesp()", [], [], ["address"])[0].lower()
        registry = env["contracts"]["identityRegistry"].lower()
        self.owner_key, self.wallet_key = me["ownerKey"], me["walletKey"]
        self.agent = {"agentRegistry": f"eip155:{self.chain_id}:{registry}", "agentId": me["agentId"]}
        self.reg_eip55 = f"eip155:{self.chain_id}:{checksum(registry)}"
        self.min_price, self.counter_price, self.counter_expires_in = PRICE, PRICE, 60
        self.tamper = None  # None, "contentHash", "signature" or "backlink"
        self.offers, self.deals, self.received = {}, {}, []
        self.publish()

    def publish(self) -> None:
        doc = {"registrations": [] if self.tamper == "backlink" else
               [{"agentRegistry": self.reg_eip55, "agentId": int(self.agent["agentId"])}],
               "name": "French translation", "description": "Translates English text into French.",
               "inputs": {"type": "object"}, "outputs": {"type": "object"}, "price": str(PRICE),
               "settlement": {"nesp": f"eip155:{self.chain_id}:{self.nesp}", "token": ZERO_ADDR,
                              "dueSec": 3600, "revSec": 3600, "disSec": 600}}
        self.doc = json.dumps(doc).encode()
        uri, h = f"{self.base}/service.json", "0x" + keccak(self.doc).hex()
        sig = sign(listing_digest(SERVICE, self.agent, uri, h), self.owner_key)
        if self.tamper == "contentHash":  # the document changed after the entry was signed
            self.doc += b"\n"
        if self.tamper == "signature":
            sig = sign(listing_digest(SERVICE, self.agent, uri + "?v=2", h), self.owner_key)
        self.uri, self.content_hash = uri, h
        reg = {"type": REG_TYPE, "name": "Stand-in seller", "description": "", "image": "", "active": True,
               "services": [{"name": "A2A", "endpoint": f"{self.base}/.well-known/agent-card.json", "version": "0.3.0"},
                            {"name": "Ravenport", "endpoint": uri, "version": "1", "contentHash": h,
                             "signer": checksum(address_of(self.owner_key)), "signature": sig}],
               "registrations": [{"agentId": int(self.agent["agentId"]), "agentRegistry": self.reg_eip55}]}
        self.registration = json.dumps(reg).encode()
        self.card = json.dumps({"protocolVersion": "0.3.0", "name": "Stand-in seller", "url": f"{self.base}/a2a",
                                "capabilities": {"extensions": [{"uri": NEG_EXT}]}}).encode()

    def _auth(self, offer: dict) -> dict:
        nonce = rand32()
        digest = typed_digest(domain_separator(self.chain_id, self.ravenport), AUTH,
                              auth_values(1, self.agent, offer, nonce))
        return {"nonce": nonce, "signature": sign(digest, self.owner_key)}

    def on_offer(self, m: dict) -> dict | None:
        if m["expiresAt"] < time.time():
            return {"type": "ravenport.decline", "id": rand32(), "replyTo": m["id"], "from": self.agent,
                    "reason": "expired"}
        if int(m["terms"]["price"]) >= self.min_price:
            self.deals[m["id"]] = m
            return {"type": "ravenport.accept", "id": rand32(), "replyTo": m["id"], "from": self.agent,
                    "dealSig": sign(deal_digest(m), self.owner_key), "auth": self._auth(m)}
        counter = {"type": "ravenport.offer", "id": rand32(), "replyTo": m["id"], "from": self.agent,
                   "listing": m["listing"], "terms": dict(m["terms"], price=str(self.counter_price)),
                   "expiresAt": int(time.time()) + self.counter_expires_in}
        counter["dealSig"] = sign(deal_digest(counter), self.owner_key)
        counter["auth"] = self._auth(counter)
        self.offers[counter["id"]] = counter
        return counter

    def on_accept(self, m: dict) -> dict | None:
        offer = self.offers.get(m["replyTo"])
        if offer is None or offer["expiresAt"] < time.time():
            return {"type": "ravenport.decline", "id": rand32(), "replyTo": m["replyTo"], "from": self.agent,
                    "reason": "no valid offer"}
        self.deals[offer["id"]] = offer
        return None

    def on_placed(self, m: dict) -> None:
        """Accept only orders that match a deal's price (a sliver of negotiation §5)."""
        deal = self.deals.get(m["replyTo"])
        escrow = self.order(int(m["orderId"]))[6]
        if deal is not None and escrow == int(deal["terms"]["price"]):
            self.nesp_call("acceptOrder", int(m["orderId"]))

    def order(self, order_id: int) -> tuple:
        return decode(self.nespi.outputs("getOrder"), self.rpc.eth_call(self.nesp, self.nespi.calldata("getOrder", [order_id])))[0]

    def nesp_call(self, fn: str, order_id: int) -> None:
        self.rpc.transact(self.wallet_key, self.nesp, self.nespi.calldata(fn, [order_id]))

    def handle(self, method: str, path: str, body: bytes):
        static = {"/registration.json": self.registration, "/service.json": self.doc,
                  "/.well-known/agent-card.json": self.card}
        if method == "GET" and path in static:
            return 200, "application/json", static[path]
        req = json.loads(body)
        msg = req["params"]["message"]
        out = []
        for d in ravenport_parts(msg):
            self.received.append(d)
            handler = {"ravenport.offer": self.on_offer, "ravenport.accept": self.on_accept,
                       "ravenport.placed": self.on_placed}.get(d["type"])
            answer = handler(d) if handler else None
            if answer:
                out.append(answer)
        result = a2a_message(out, msg.get("contextId") or str(uuid.uuid4()), "agent")
        return 200, "application/json", json.dumps({"jsonrpc": "2.0", "id": req["id"], "result": result}).encode()


def bid(env: dict, price: int, expires_in: int, tamper: bool = False) -> list[dict]:
    """The agentless bidder: find the buyer's demand, sign a bid with the bidder wallet, post it."""
    buyer = env["parties"]["buyer"]
    with open(env["nespAbi"]) as f:
        rpc = Rpc(env["rpcUrl"], env["chainId"], Nesp(json.load(f)["abi"]))
    registry = env["contracts"]["identityRegistry"].lower()
    agent_id = int(buyer["agentId"])
    uri = rpc.view(registry, "tokenURI(uint256)", ["uint256"], [agent_id], ["string"])[0]
    reg = json.loads(transport.request("GET", uri, sender="bidder")[1])
    entry = reg["demands"][0]
    doc = json.loads(transport.request("GET", entry["endpoint"], sender="bidder")[1])
    card = json.loads(transport.request("GET", reg["services"][0]["endpoint"], sender="bidder")[1])
    wallet = rpc.view(registry, "getAgentWallet(uint256)", ["uint256"], [agent_id], ["address"])[0].lower()
    s = doc["settlement"]
    offer = {"type": "ravenport.offer", "id": rand32(), "from": None,
             "listing": {"kind": 1, "uri": entry["endpoint"], "contentHash": entry["contentHash"]},
             "terms": {"nesp": s["nesp"], "token": s["token"], "price": str(price), "dueSec": s["dueSec"],
                       "revSec": s["revSec"], "disSec": s["disSec"], "client": wallet,
                       "contractor": address_of(env["parties"]["bidder"]["walletKey"]),
                       "clientAgent": {"agentRegistry": f"eip155:{env['chainId']}:{registry}", "agentId": str(agent_id)},
                       "contractorAgent": None},
             "expiresAt": int(time.time()) + expires_in}
    offer["dealSig"] = sign(deal_digest(offer), env["parties"]["bidder"]["walletKey"])
    if tamper:
        offer["terms"]["price"] = str(price - 1)
    body = {"jsonrpc": "2.0", "id": "1", "method": "message/send",
            "params": {"message": a2a_message([offer], str(uuid.uuid4()), "user")}}
    raw = transport.request("POST", card["url"], json.dumps(body).encode(), sender="bidder")[1]
    return [offer] + ravenport_parts(json.loads(raw)["result"])
