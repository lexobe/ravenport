"""The buyer party: agent 0 with one demand listing, buying the seller's service.

Publishes its registration file, demand document and agent card; negotiates per
specs/spec-negotiation.md over A2A; places orders through the Ravenport proxy (SPEC §6.2); drives NESP.
Every decision goes to the decision log served at GET /control/state. Points where the spec did not
decide are listed in ambiguities.json and marked `AMB-n` here.
"""

import json
import os
import re
import threading
import time
import uuid

from eth_abi import decode, encode

import transport

from .eip712 import (AUTH, DEAL, LISTING, ZERO32, ZERO_ADDR, address_of, checksum, domain_separator,
                     ecdsa_signer, hexbytes, keccak, sign, typed_digest)
from .rpc import AUTH_TUPLE, ORDER_PLACED, ORDER_PLACED_DATA, PLACE_ORDER, Nesp, Revert, Rpc, selector, topic

NEG_EXT = "https://github.com/lexobe/ravenport/blob/main/specs/spec-negotiation.md"
REG_TYPE = "https://eips.ethereum.org/EIPS/eip-8004#registration-v1"
SERVICE, DEMAND = 0, 1
BUDGET = 3_000_000_000_000_000
NESP_STATES = ["Initialized", "Executing", "Reviewing", "Disputing", "Settled", "Forfeited", "Cancelled"]
ERC1271_MAGIC = bytes.fromhex("1626ba7e") + bytes(28)


class Reject(Exception):
    """A check failed. The message is the reason recorded in the decision log."""


def need(cond, reason: str) -> None:
    if not cond:
        raise Reject(reason)


def now() -> int:
    return int(time.time())  # AMB-1: offer expiry is judged on this machine's clock, not chain time


def rand32() -> str:
    return "0x" + os.urandom(32).hex()


# ---- parsing at the message boundary (negotiation §3.1) --------------------------------------------

_DEC = re.compile(r"0|[1-9][0-9]*")
_HEX = re.compile(r"0x(?:[0-9a-fA-F]{2})*")
_CAIP = re.compile(r"eip155:(0|[1-9][0-9]*):(0x[0-9a-fA-F]{40})")


def p_uint(v, what: str, bits: int = 256) -> int:
    need(isinstance(v, str) and _DEC.fullmatch(v) and int(v) < 2 ** bits, f"{what} is not a decimal uint{bits} string")
    return int(v)


def p_int(v, what: str, bits: int) -> int:
    need(type(v) is int and 0 <= v < 2 ** bits, f"{what} is not a JSON integer in uint{bits}")
    return v


def p_hex(v, what: str, nbytes: int | None = None) -> str:
    ok = isinstance(v, str) and _HEX.fullmatch(v) and (nbytes is None or len(v) == 2 + 2 * nbytes)
    need(ok, f"{what} is not 0x hex" + (f" of {nbytes} bytes" if nbytes else ""))
    return v.lower()  # AMB-2: hex is compared by value, any case


def p_caip(v, what: str) -> tuple[int, str]:
    m = _CAIP.fullmatch(v) if isinstance(v, str) else None
    need(m, f"{what} is not eip155:{{chainId}}:{{address}}")
    return int(m[1]), m[2].lower()


def id_value(v) -> int:
    """SPEC §2.1: agentId compares by integer value, JSON integer or decimal string."""
    if type(v) is int and v >= 0:
        return v
    return p_uint(v, "agentId")


def canon_agent(v) -> dict:
    need(isinstance(v, dict), "agent is not an object")
    chain, reg = p_caip(v.get("agentRegistry"), "agentRegistry")
    return {"agentRegistry": f"eip155:{chain}:{reg}", "agentId": str(id_value(v.get("agentId")))}


def agent_key(v) -> str:
    a = canon_agent(v)
    return a["agentRegistry"] + "#" + a["agentId"]


def p_agent(v, what: str):
    """Message form: null, or canonical agentRegistry plus decimal-string agentId (SPEC §2.1, negotiation §3.1)."""
    if v is None:
        return None
    need(isinstance(v, dict), f"{what} is not an object or null")
    reg = v.get("agentRegistry")
    need(isinstance(reg, str) and p_caip(reg, f"{what}.agentRegistry") and canon_agent(v)["agentRegistry"] == reg,
         f"{what}.agentRegistry is not in canonical form (SPEC §2.1)")  # AMB-3: non-canonical is a format error
    p_uint(v.get("agentId"), f"{what}.agentId")
    return v


def optional(m: dict, key: str):
    return m.get(key)  # AMB-4: a MAY field given as null counts as absent


def check_common(m: dict, kind: str) -> None:
    need(m.get("type") == kind, f"type is not {kind}")
    p_hex(m.get("id"), "id", 32)
    need("from" in m, "from is missing")
    p_agent(m["from"], "from")


def check_auth(a) -> None:
    need(isinstance(a, dict), "auth is not an object")
    p_hex(a.get("nonce"), "auth.nonce", 32)
    p_hex(a.get("signature"), "auth.signature")


def check_offer(m: dict) -> None:
    """Negotiation §3.1-§3.2 and §3.6 format rules for a received offer."""
    check_common(m, "ravenport.offer")
    if optional(m, "replyTo") is not None:
        p_hex(m["replyTo"], "replyTo", 32)
    L = m.get("listing")
    need(isinstance(L, dict), "listing is missing")
    need(p_int(L.get("kind"), "listing.kind", 8) in (SERVICE, DEMAND), "listing.kind is not 0 or 1")
    need(isinstance(L.get("uri"), str) and L["uri"], "listing.uri is missing")
    p_hex(L.get("contentHash"), "listing.contentHash", 32)
    t = m.get("terms")
    need(isinstance(t, dict), "terms is missing")
    chain, _ = p_caip(t.get("nesp"), "terms.nesp")
    p_hex(t.get("token"), "terms.token", 20)
    p_uint(t.get("price"), "terms.price")
    for k in ("dueSec", "revSec", "disSec"):
        p_int(t.get(k), f"terms.{k}", 48)
    p_hex(t.get("client"), "terms.client", 20)
    p_hex(t.get("contractor"), "terms.contractor", 20)
    for k in ("clientAgent", "contractorAgent"):
        need(k in t, f"terms.{k} is missing (all terms fields MUST be filled)")
        p_agent(t[k], f"terms.{k}")
    if optional(m, "taskHash") is not None:
        p_hex(m["taskHash"], "taskHash", 32)
    p_int(m.get("expiresAt"), "expiresAt", 64)
    p_hex(m.get("dealSig"), "dealSig")
    if optional(m, "auth") is not None:
        check_auth(m["auth"])
    ca, ka = t["clientAgent"], t["contractorAgent"]
    need((ka if L["kind"] == SERVICE else ca) is not None, "the listing owner's agent is not filled (negotiation §3.2)")
    need(not (ca and ka and agent_key(ca) == agent_key(ka)), "clientAgent and contractorAgent are the same agent")
    for a in (ca, ka):
        need(a is None or p_caip(a["agentRegistry"], "agentRegistry")[0] == chain,
             "an agent's registry is not on the chain of terms.nesp (negotiation §3.2)")


def check_accept(m: dict) -> None:
    check_common(m, "ravenport.accept")
    p_hex(m.get("replyTo"), "replyTo", 32)
    p_hex(m.get("dealSig"), "dealSig")
    if optional(m, "auth") is not None:
        check_auth(m["auth"])


def deal_digest(m: dict) -> bytes:
    """Negotiation §4: the RavenportDeal both sides sign for offer m."""
    t, L = m["terms"], m["listing"]
    chain, nesp = p_caip(t["nesp"], "terms.nesp")
    ca, ka = t["clientAgent"], t["contractorAgent"]
    return typed_digest(domain_separator(), DEAL, {
        "offerId": m["id"], "listingKind": L["kind"], "listingUri": L["uri"], "listingHash": L["contentHash"],
        "chainId": chain, "nesp": nesp, "tokenAddr": t["token"].lower(), "price": int(t["price"]),
        "dueSec": t["dueSec"], "revSec": t["revSec"], "disSec": t["disSec"],
        "client": t["client"].lower(), "contractor": t["contractor"].lower(),
        "clientAgentRegistry": ca["agentRegistry"] if ca else "", "clientAgentId": int(ca["agentId"]) if ca else 0,
        "contractorAgentRegistry": ka["agentRegistry"] if ka else "",
        "contractorAgentId": int(ka["agentId"]) if ka else 0,
        "taskHash": optional(m, "taskHash") or ZERO32, "expiresAt": m["expiresAt"],
    })


def auth_values(role: int, agent: dict, m: dict, nonce: str) -> dict:
    """SPEC §2.2 / negotiation §3.6: AgentOrderAuth fields from terms, listing and nonce."""
    t, L = m["terms"], m["listing"]
    _, reg = p_caip(agent["agentRegistry"], "agentRegistry")
    _, nesp = p_caip(t["nesp"], "terms.nesp")
    return {"role": role, "identityRegistry": reg, "agentId": int(agent["agentId"]), "nesp": nesp,
            "client": t["client"].lower(), "contractor": t["contractor"].lower(), "tokenAddr": t["token"].lower(),
            "dueSec": t["dueSec"], "revSec": t["revSec"], "disSec": t["disSec"], "listingKind": L["kind"],
            "listingUri": L["uri"], "listingHash": L["contentHash"], "nonce": nonce}


def listing_digest(kind: int, agent: dict, uri: str, content_hash: str) -> bytes:
    return typed_digest(domain_separator(), LISTING, {
        "kind": kind, "agentRegistry": agent["agentRegistry"], "agentId": int(agent["agentId"]), "uri": uri,
        "contentHash": content_hash})


def backlinks(doc: dict, agent: dict) -> bool:
    """SPEC §4.1/§7.3: the document's registrations contain the agent, compared per SPEC §2.1."""
    for r in doc.get("registrations") or [] if isinstance(doc, dict) else []:
        try:
            if agent_key(r) == agent_key(agent):
                return True
        except Reject:
            continue
    return False


def parse_settlement(s) -> dict:
    need(isinstance(s, dict), "settlement is not an object")
    chain, nesp = p_caip(s.get("nesp"), "settlement.nesp")
    out = {"chainId": chain, "nesp": nesp, "token": p_hex(s.get("token"), "settlement.token", 20)}
    for k in ("dueSec", "revSec", "disSec"):  # AMB-5: the spec gives no JSON type; accept integer or string
        v = s.get(k)
        out[k] = v if type(v) is int and 0 <= v < 2 ** 48 else p_uint(v, f"settlement.{k}", 48)
    return out


def a2a_message(datas: list[dict], context_id: str, role: str) -> dict:
    # AMB-6: A2A 0.3.0 DataPart carries kind "data"; mediaType is added too, as negotiation §6 names it
    msg = {"kind": "message", "messageId": str(uuid.uuid4()), "role": role, "contextId": context_id,
           "parts": [{"kind": "data", "mediaType": "application/json", "data": d} for d in datas]}
    if datas:
        msg["extensions"] = [NEG_EXT]
    return msg


def ravenport_parts(msg) -> list[dict]:
    parts = msg.get("parts") if isinstance(msg, dict) else None
    out = []
    for p in parts if isinstance(parts, list) else []:
        if isinstance(p, dict) and (p.get("kind") == "data" or p.get("mediaType") == "application/json") \
                and isinstance(p.get("data"), dict) and str(p["data"].get("type", "")).startswith("ravenport."):
            out.append(p["data"])
    return out


def check(name: str, ok: bool, reason: str) -> dict:
    return {"check": name, "ok": bool(ok), "reason": reason}


# ---- the party ---------------------------------------------------------------------------------------

class Buyer:
    def __init__(self, env: dict, role: str = "buyer"):
        me = env["parties"][role]
        self.role, self.chain_id = role, env["chainId"]
        with open(env["nespAbi"]) as f:
            self.nespi = Nesp(json.load(f)["abi"])
        self.rpc = Rpc(env["rpcUrl"], self.chain_id, self.nespi)
        self.ravenport = env["contracts"]["ravenport"].lower()
        self.registry = env["contracts"]["identityRegistry"].lower()
        self.nesp = self.rpc.view(self.ravenport, "nesp()", [], [], ["address"])[0].lower()
        self.owner_key, self.wallet_key = me["ownerKey"], me["walletKey"]
        self.owner, self.wallet = address_of(self.owner_key), address_of(self.wallet_key)
        self.agent_id, self.base, self.port = int(me["agentId"]), me["baseUrl"], me["port"]
        self.agent = {"agentRegistry": f"eip155:{self.chain_id}:{self.registry}", "agentId": str(self.agent_id)}
        self.max_price = BUDGET
        self.lock = threading.RLock()
        self.offers: dict[str, dict] = {}   # offer id -> record (sent and received)
        self.deals: dict[str, dict] = {}    # offer id -> deal
        self.orders: dict[str, dict] = {}   # NESP order id -> order record
        self.log: list[dict] = []
        self._publish()

    # -- what this party publishes (SPEC §3, §4.1) --

    def _publish(self) -> None:
        reg_eip55 = f"eip155:{self.chain_id}:{checksum(self.registry)}"  # control-api: EIP-55 in registrations[]
        self.settlement = {"nesp": f"eip155:{self.chain_id}:{self.nesp}", "token": ZERO_ADDR,
                           "dueSec": 3600, "revSec": 3600, "disSec": 600}
        demand = {
            "registrations": [{"agentRegistry": reg_eip55, "agentId": self.agent_id}],
            "name": "Translate a product page into French",
            "description": "Wanted: a French translation of an English product page of about 800 words.",
            "inputs": {"type": "object", "properties": {"text": {"type": "string"}}, "required": ["text"]},
            "outputs": {"type": "object", "properties": {"translation": {"type": "string"}}},
            "price": str(BUDGET),
            "settlement": self.settlement,
            "expiresAt": now() + 86400,
        }
        self.demand_bytes = json.dumps(demand, indent=2).encode()
        self.demand_uri = f"{self.base}/demand.json"
        self.demand_hash = "0x" + keccak(self.demand_bytes).hex()
        entry_sig = sign(listing_digest(DEMAND, self.agent, self.demand_uri, self.demand_hash), self.owner_key)
        registration = {
            "type": REG_TYPE, "name": "Pilot buyer", "description": "Buys translations through Ravenport.",
            "image": "",
            "services": [{"name": "A2A", "endpoint": f"{self.base}/.well-known/agent-card.json", "version": "0.3.0"}],
            "demands": [{"name": "Ravenport", "endpoint": self.demand_uri, "version": "1",  # AMB-7
                         "contentHash": self.demand_hash, "signer": checksum(self.owner), "signature": entry_sig}],
            "active": True,
            "registrations": [{"agentId": self.agent_id, "agentRegistry": reg_eip55}],
        }
        self.registration_bytes = json.dumps(registration, indent=2).encode()
        card = {
            "protocolVersion": "0.3.0", "name": "Pilot buyer", "description": "Ravenport buyer agent",
            "url": f"{self.base}/a2a", "preferredTransport": "JSONRPC", "version": "1",
            "capabilities": {"extensions": [{"uri": NEG_EXT, "description": "Ravenport negotiation messages"}]},
            "defaultInputModes": ["application/json"], "defaultOutputModes": ["application/json"], "skills": [],
        }
        self.card_bytes = json.dumps(card, indent=2).encode()

    # -- chain reads --

    def owner_of(self, agent: dict) -> str:
        chain, reg = p_caip(agent["agentRegistry"], "agentRegistry")
        need(chain == self.chain_id, f"the agent's registry is on chain {chain}; this party reads chain {self.chain_id}")
        try:
            return self.rpc.view(reg, "ownerOf(uint256)", ["uint256"], [id_value(agent["agentId"])], ["address"])[0].lower()
        except Exception as e:
            raise Reject(f"ownerOf({agent['agentId']}) failed: {e}")

    def sig_ok(self, signer: str, digest: bytes, signature: str) -> bool:
        """SPEC §2.3: ERC-1271 only when the signer has code, strict ECDSA otherwise."""
        if self.rpc.code(signer):
            data = selector("isValidSignature(bytes32,bytes)") + encode(["bytes32", "bytes"], [digest, hexbytes(signature)])
            try:
                return self.rpc.eth_call(signer, data)[:32] == ERC1271_MAGIC
            except Revert:
                return False
        return ecdsa_signer(digest, signature) == signer.lower()

    def auth_digest(self, role: int, agent: dict, m: dict, nonce: str) -> bytes:
        """My EIP-712 digest of the AgentOrderAuth, required to equal the proxy's authDigest (negotiation §8)."""
        values = auth_values(role, agent, m, nonce)
        mine = typed_digest(domain_separator(self.chain_id, self.ravenport), AUTH, values)
        arg = tuple(hexbytes(values[n]) if t == "bytes32" else values[n] for t, n in AUTH[1])
        chain = self.rpc.view(self.ravenport, "authDigest(" + AUTH_TUPLE + ")", [AUTH_TUPLE], [arg], ["bytes32"])[0]
        need(mine == chain, f"my AgentOrderAuth digest {mine.hex()} differs from authDigest {chain.hex()}")
        return mine

    def used_nonce(self, agent: dict, nonce: str) -> bool:
        _, reg = p_caip(agent["agentRegistry"], "agentRegistry")
        return self.rpc.view(self.ravenport, "usedNonce(address,uint256,bytes32)", ["address", "uint256", "bytes32"],
                             [reg, int(agent["agentId"]), hexbytes(nonce)], ["bool"])[0]

    def order_state(self, order_id: int) -> dict:
        raw = self.rpc.eth_call(self.nesp, self.nespi.calldata("getOrder", [order_id]))
        o = decode(self.nespi.outputs("getOrder"), raw)[0]
        return {"state": NESP_STATES[o[3]], "escrow": str(o[6]), "dueSec": o[4], "revSec": o[5], "disSec": o[10]}

    # -- discovery and listing checks --

    def fetch(self, url: str) -> bytes:
        need(isinstance(url, str) and url.startswith(("http://", "https://")), f"cannot fetch {url!r}: not http(s)")
        status, raw = transport.request("GET", url, sender=self.role)
        need(status == 200, f"GET {url} returned {status}")
        return raw

    def registration(self, agent: dict) -> dict:
        """The agent's 8004 registration file, read raw from its agentURI (SPEC §3)."""
        _, reg = p_caip(agent["agentRegistry"], "agentRegistry")
        try:
            uri = self.rpc.view(reg, "tokenURI(uint256)", ["uint256"], [int(agent["agentId"])], ["string"])[0]
            regfile = json.loads(self.fetch(uri))
        except (Revert, ValueError) as e:
            raise Reject(f"cannot read the registration file: {e}")
        # AMB-8: only `type` is checked; `active` and the file's own `registrations` are not
        need(isinstance(regfile, dict) and regfile.get("type") == REG_TYPE, "registration file is not registration-v1")
        return regfile

    def endpoint_of(self, agent: dict) -> str | None:
        try:
            return self._a2a_endpoint(self.registration(canon_agent(agent)))
        except Reject:
            return None

    def discover(self, agent: dict, kind: int) -> dict:
        """Find and verify the agent's listing of this kind (SPEC §3 上架判定, §4.1)."""
        agent = canon_agent(agent)
        owner = self.owner_of(agent)
        _, reg = p_caip(agent["agentRegistry"], "agentRegistry")
        regfile = self.registration(agent)
        field = "services" if kind == SERVICE else "demands"
        entries = [e for e in regfile.get(field) or [] if isinstance(e, dict) and e.get("name") == "Ravenport"]
        need(entries, f"no Ravenport entry in {field}")
        errors = []
        for e in entries:  # with several listings, the first one that verifies is used
            try:
                listing = self._verify_entry(kind, agent, owner, e)
                break
            except Reject as r:
                errors.append(f"{e.get('endpoint')}: {r}")
        else:
            raise Reject("no Ravenport entry verifies: " + "; ".join(errors))
        listing["endpoint"] = self._a2a_endpoint(regfile)
        wallet = self.rpc.view(reg, "getAgentWallet(uint256)", ["uint256"], [int(agent["agentId"])], ["address"])[0]
        listing["wallet"] = wallet.lower()
        return listing

    def _verify_entry(self, kind: int, agent: dict, owner: str, e: dict) -> dict:
        for k in ("endpoint", "contentHash", "signer", "signature"):
            need(isinstance(e.get(k), str), f"entry lacks {k} (SPEC §3)")
        content_hash = p_hex(e["contentHash"], "entry contentHash", 32)
        need(p_hex(e["signer"], "entry signer", 20) == owner,
             f"entry signer {e['signer']} is not the agent's current owner {owner} (SPEC §3)")
        need(self.sig_ok(owner, listing_digest(kind, agent, e["endpoint"], content_hash), e["signature"]),
             "entry signature is not the owner's RavenportListing signature (SPEC §3)")
        raw = self.fetch(e["endpoint"])
        need("0x" + keccak(raw).hex() == content_hash, "document bytes do not hash to the entry's contentHash (SPEC §4.1)")
        try:
            doc = json.loads(raw)
        except ValueError:
            raise Reject("listing document is not JSON")
        need(backlinks(doc, agent), "document registrations do not point back to the agent (SPEC §3, §4.1)")
        for k in ("name", "description", "inputs", "outputs", "price", "settlement"):  # AMB-9
            need(k in doc, f"document lacks {k} (SPEC §4.1)")
        s = parse_settlement(doc["settlement"])
        need((s["chainId"], s["nesp"]) == (self.chain_id, self.nesp),
             "settlement.nesp is not the NESP the Ravenport proxy binds (negotiation §3.2)")
        return {"agent": agent, "owner": owner, "kind": kind, "uri": e["endpoint"], "contentHash": content_hash,
                "doc": doc, "settlement": s, "price": p_uint(doc["price"], "price")}

    def _a2a_endpoint(self, regfile: dict) -> str | None:
        for e in regfile.get("services") or []:
            if isinstance(e, dict) and e.get("name") == "A2A":
                try:
                    url = json.loads(self.fetch(e.get("endpoint"))).get("url")
                except (Reject, ValueError, AttributeError):
                    continue
                if isinstance(url, str):
                    return url
        return None

    def listing_doc_checks(self, listing: dict, owner_agent: dict | None) -> list[dict]:
        """SPEC §6.3 before placeOrder: the document hashes to contentHash and belongs to the expected agent.

        AMB-22: the document is fetched again; the registration entry is not re-verified.
        """
        try:
            raw = self.fetch(listing["uri"])
        except Reject as r:
            return [check("listing document", False, str(r))]
        h = "0x" + keccak(raw).hex()
        out = [check("listing hash", h == listing["contentHash"].lower(),
                     "document bytes hash to listing.contentHash" if h == listing["contentHash"].lower()
                     else f"document hashes to {h}, not {listing['contentHash']}")]
        try:
            doc = json.loads(raw)
        except ValueError:
            doc = None
        ok = owner_agent is not None and backlinks(doc, owner_agent)
        out.append(check("listing owner", ok, "document registrations contain the listing owner's agent" if ok
                         else "document registrations do not contain the listing owner's agent (SPEC §7.3)"))
        return out

    # -- records --

    def _log(self, event: str, m, decision: str, reason: str = "") -> None:
        m = m if isinstance(m, dict) else {}
        with self.lock:
            self.log.append({"t": round(time.time(), 3), "event": event, "type": m.get("type"), "id": m.get("id"),
                             "replyTo": m.get("replyTo"), "decision": decision, "reason": reason})

    def offer_state(self, rec: dict) -> str:
        if rec["state"] == "valid" and now() > rec["msg"]["expiresAt"]:  # AMB-1: "过了 expiresAt" is now > expiresAt
            return "expired"
        return rec["state"]

    def _add_offer(self, m: dict, direction: str, endpoint: str | None, ctx: str, delivered: bool) -> dict:
        t, L = m["terms"], m["listing"]
        party = agent_key(t["contractorAgent"]) if t["contractorAgent"] else t["contractor"].lower()
        rec = {"id": m["id"].lower(), "dir": direction, "msg": m, "state": "valid", "delivered": delivered,
               "endpoint": endpoint, "ctx": ctx, "at": time.time(), "key": (direction, L["kind"], L["uri"], party)}
        self.offers[rec["id"]] = rec
        if delivered:
            # negotiation §2: a newer offer from the same sender, on the same listing, to the same counterparty
            # replaces the sender's earlier offers not yet accepted. AMB-10: "same listing" = kind + uri.
            for other in self.offers.values():
                if other is not rec and other["key"] == rec["key"] and other["delivered"] \
                        and self.offer_state(other) == "valid":
                    other["state"], other["supersededBy"] = "superseded", rec["id"]
        return rec

    def _make_deal(self, rec: dict, their_sig: str, my_sig: str, seller_auth, via: str) -> None:
        rec["state"] = "dealt"
        self.deals[rec["id"]] = {"offerId": rec["id"], "offer": rec["msg"], "myDealSig": my_sig,
                                 "theirDealSig": their_sig, "sellerAuth": seller_auth, "via": via, "at": time.time()}

    def _my_key(self, m: dict) -> str:
        """Negotiation §4: with an agent the side signs with the agent's owner key, without one with its wallet."""
        return self.owner_key if m["terms"]["clientAgent"] else self.wallet_key

    # -- receiving (negotiation §5) --

    def _receive(self, d: dict, endpoint: str | None, ctx: str, pushed: bool):
        """Act on one Ravenport message. Returns the message to answer with, or None."""
        t = d.get("type")
        if t == "ravenport.offer":
            return self._on_offer(d, endpoint, ctx, pushed)
        if t == "ravenport.accept":
            self._on_accept(d)
        elif t == "ravenport.decline":
            self._on_decline(d)
        else:
            self._log("recv", d, "ignored", f"a buyer does not act on {t}")
        return None

    def _check_seller_sigs(self, offer: dict, carrier: dict) -> None:
        """Negotiation §5 items 2 and 4 for the seller side: dealSig, then auth when the seller has an agent.

        AMB-21: `from` is not compared with terms; the signatures decide who sent the message.
        """
        t = offer["terms"]
        ka = t["contractorAgent"]
        signer = self.owner_of(ka) if ka else t["contractor"].lower()  # AMB-24: by terms, owner as of now
        need(self.sig_ok(signer, deal_digest(offer), carrier["dealSig"]),
             f"dealSig is not {signer}'s signature on the offer's RavenportDeal (negotiation §4)")
        if ka is None:
            return  # an auth on an agentless seller's message is ignored
        auth = optional(carrier, "auth")
        need(auth is not None, "the seller has an agent but the message carries no auth (negotiation §3.6)")
        need(self.sig_ok(signer, self.auth_digest(1, ka, offer, auth["nonce"]), auth["signature"]),
             f"auth is not {signer}'s signature on the role-1 AgentOrderAuth (SPEC §2.2)")
        need(not self.used_nonce(ka, auth["nonce"]), "auth nonce is already used or revoked on chain")  # AMB-11

    def _on_offer(self, m: dict, endpoint: str | None, ctx: str, pushed: bool):
        try:
            check_offer(m)
            t = m["terms"]
            need(p_caip(t["nesp"], "terms.nesp") == (self.chain_id, self.nesp),
                 "terms.nesp is not the NESP the Ravenport proxy binds (negotiation §3.2)")
            need(t["client"].lower() == self.wallet, "terms.client is not this buyer's wallet")  # AMB-23
            need(t["clientAgent"] is None or agent_key(t["clientAgent"]) == agent_key(self.agent),
                 "terms.clientAgent is not this buyer's agent")
            need(m["id"].lower() not in self.offers, "an offer with this id is already known")
            need(now() <= m["expiresAt"], "the offer had expired when it arrived (negotiation §2)")
            self._check_seller_sigs(m, m)
        except Reject as r:
            self._log("recv", m, "treated as not received", str(r))
            ok_id = isinstance(m.get("id"), str) and _HEX.fullmatch(m["id"]) and len(m["id"]) == 66
            return self._decline_msg(m, f"treated as not received: {r}") if pushed and ok_id else None  # AMB-12
        rec = self._add_offer(m, "received", endpoint, ctx, True)
        reply_to = optional(m, "replyTo")
        rec["counterTo"] = reply_to.lower() if reply_to else None
        if m["listing"]["kind"] == DEMAND:
            return self._decide_bid(rec)
        self._log("recv", m, "stored", "valid offer on a service" +
                  (f", countering {reply_to}" if reply_to else "") + "; waits for a control accept")  # AMB-13
        return None

    def _decide_bid(self, rec: dict):
        """Policy for bids on this buyer's demand: accept at or below maxPrice when the bid matches the demand."""
        m = rec["msg"]
        t, L = m["terms"], m["listing"]
        s = self.settlement
        try:
            need(L["uri"] == self.demand_uri and L["contentHash"].lower() == self.demand_hash,
                 "the bid does not name this buyer's current demand listing")
            need(t["token"].lower() == s["token"] and (t["dueSec"], t["revSec"], t["disSec"]) ==
                 (s["dueSec"], s["revSec"], s["disSec"]), "token or time windows differ from the demand's settlement")  # AMB-14
            need(int(t["price"]) <= self.max_price, f"price {t['price']} is above maxPrice {self.max_price}")
        except Reject as r:
            rec["state"] = "declined"
            self._log("recv", m, "declined", str(r))
            return self._decline_msg(m, str(r))
        accept = {"type": "ravenport.accept", "id": rand32(), "replyTo": rec["id"], "from": t["clientAgent"],
                  "dealSig": sign(deal_digest(m), self._my_key(m))}
        self._make_deal(rec, m["dealSig"], accept["dealSig"], optional(m, "auth"), "this buyer accepted the bid")
        self._log("recv", m, "accepted", f"bid at {t['price']} <= maxPrice {self.max_price}; deal made")  # AMB-15
        return accept

    def _decline_msg(self, m: dict, reason: str) -> dict:
        return {"type": "ravenport.decline", "id": rand32(), "replyTo": m["id"].lower(), "from": self.agent,
                "reason": reason}

    def _on_accept(self, m: dict) -> None:
        try:
            check_accept(m)
            rec = self.offers.get(m["replyTo"].lower())
            need(rec is not None and rec["dir"] == "sent", "replyTo names no offer this buyer made")
            state = self.offer_state(rec)
            need(state == "valid", f"the offer is {state}; only a valid offer can be accepted (negotiation §2)")
            self._check_seller_sigs(rec["msg"], m)
        except Reject as r:
            self._log("recv", m, "treated as not received", str(r))
            return
        self._make_deal(rec, m["dealSig"], rec["msg"]["dealSig"], optional(m, "auth"), "the seller accepted")
        self._log("recv", m, "deal", f"valid accept of offer {rec['id']}")

    def _on_decline(self, m: dict) -> None:
        rec = self.offers.get(str(m.get("replyTo", "")).lower())
        if rec is None or rec["dir"] != "sent" or self.offer_state(rec) != "valid":
            self._log("recv", m, "ignored", "decline names no valid offer this buyer made")
            return
        rec["state"] = "declined"  # AMB-16: declines are unsigned; one from the offer's channel is believed
        self._log("recv", m, "offer declined", str(m.get("reason", "")))

    # -- transport --

    def _post(self, endpoint: str, d: dict, ctx: str) -> list[dict]:
        body = {"jsonrpc": "2.0", "id": str(uuid.uuid4()), "method": "message/send",
                "params": {"message": a2a_message([d], ctx, "user")}}
        self._log("send", d, "sent", f"to {endpoint}")
        status, raw = transport.request("POST", endpoint, json.dumps(body).encode(), sender=self.role)
        try:
            parts = ravenport_parts(json.loads(raw)["result"])
        except (ValueError, KeyError, TypeError):
            self._log("recv", {}, "no usable reply", f"HTTP {status}: {raw[:200]!r}")
            return []
        if not parts:
            self._log("recv", {}, "reply without a Ravenport message", f"answer to {d['type']} {d['id']}")
        return parts

    def _endpoint_for(self, rec: dict | None, m: dict) -> str | None:
        if rec and rec["endpoint"]:
            return rec["endpoint"]
        ka = m["terms"]["contractorAgent"]
        return self.endpoint_of(ka) if ka else None  # an agentless seller has no endpoint to push to

    # -- control operations (control-api.md) --

    def c_policy(self, b: dict) -> dict:
        self.max_price = p_uint(b.get("maxPrice"), "maxPrice")
        self._log("control", {}, "policy", f"maxPrice = {self.max_price}")
        return {}

    def c_offer(self, b: dict) -> dict:
        price = p_uint(b.get("price"), "price")
        need(type(b.get("expiresIn")) is int, "expiresIn is not an integer")
        listing = self.discover(b.get("agent"), SERVICE)
        s = listing["settlement"]
        need(listing["wallet"] != ZERO_ADDR, "the seller's agent has no agentWallet (negotiation §3.2: ask in words)")
        terms = {"nesp": f"eip155:{self.chain_id}:{self.nesp}", "token": s["token"], "price": str(price),
                 "dueSec": s["dueSec"], "revSec": s["revSec"], "disSec": s["disSec"],  # AMB-17: windows from the listing
                 "client": self.wallet, "contractor": listing["wallet"],
                 "clientAgent": self.agent, "contractorAgent": listing["agent"]}
        offer = {"type": "ravenport.offer", "id": rand32(), "from": self.agent,
                 "listing": {"kind": SERVICE, "uri": listing["uri"], "contentHash": listing["contentHash"]},
                 "terms": terms, "expiresAt": now() + b["expiresIn"]}
        offer["dealSig"] = sign(deal_digest(offer), self._my_key(offer))
        send = b.get("send", True)
        with self.lock:
            prior = [r for r in self.offers.values() if r["key"][1:] == (SERVICE, listing["uri"], agent_key(listing["agent"]))]
            ctx = prior[-1]["ctx"] if prior else str(uuid.uuid4())
            self._add_offer(offer, "sent", listing["endpoint"], ctx, bool(send))
        self._log("control", offer, "offer built" + (" and sent" if send else " (not sent)"),
                  f"price {price}, expiresIn {b['expiresIn']}, listing {listing['uri']}")
        if not send:
            envelope = {"jsonrpc": "2.0", "id": str(uuid.uuid4()), "method": "message/send",
                        "params": {"message": a2a_message([offer], ctx, "user")}}
            return {"offer": offer, "envelope": envelope, "endpoint": listing["endpoint"]}
        need(listing["endpoint"], "the seller's registration file has no A2A endpoint")
        parts = self._post(listing["endpoint"], offer, ctx)
        with self.lock:
            for p in parts:
                self._receive(p, listing["endpoint"], ctx, pushed=False)
        return {"offer": offer, "reply": parts[0] if parts else None}

    def c_accept(self, b: dict) -> dict:
        oid = p_hex(b.get("offerId"), "offerId", 32)
        force = bool(b.get("force", False))
        with self.lock:
            rec = self.offers.get(oid)
            need(rec is not None and rec["dir"] == "received", "no received offer with that id")
            state = self.offer_state(rec)
        need(state == "valid" or force, f"the offer is {state}; not accepting (pass force to send anyway)")
        m = rec["msg"]
        accept = {"type": "ravenport.accept", "id": rand32(), "replyTo": oid, "from": m["terms"]["clientAgent"],
                  "dealSig": sign(deal_digest(m), self._my_key(m))}
        endpoint = self._endpoint_for(rec, m)
        if endpoint is None:
            need(state == "valid", "the offer is not valid and its sender has no endpoint")
            parts = []
        else:
            parts = self._post(endpoint, accept, rec["ctx"])
        with self.lock:
            refused = [p for p in parts if p.get("type") == "ravenport.decline"
                       and str(p.get("replyTo", "")).lower() in (oid, accept["id"])]  # AMB-18
            if state != "valid":
                self._log("control", accept, "accept sent with force; no deal", f"this buyer judged the offer {state}")
            elif refused:
                rec["state"] = "declined"
                self._log("recv", refused[0], "no deal", f"the offerer refused the accept: {refused[0].get('reason', '')}")
            elif self.offer_state(rec) == "valid":
                self._make_deal(rec, m["dealSig"], accept["dealSig"], optional(m, "auth"), "this buyer accepted")
                self._log("control", accept, "deal", "accepted a valid offer; the answer did not refuse it")  # AMB-19
            else:
                self._log("control", accept, "no deal", f"the offer became {self.offer_state(rec)} during the round trip")
            for p in parts:
                if p not in refused:
                    self._receive(p, endpoint, rec["ctx"], pushed=False)
        return {"accept": accept, "reply": parts[0] if parts else None}

    def c_decline(self, b: dict) -> dict:
        oid = p_hex(b.get("offerId"), "offerId", 32)
        with self.lock:
            rec = self.offers.get(oid)
            need(rec is not None and rec["dir"] == "received", "no received offer with that id")
            if self.offer_state(rec) == "valid":
                rec["state"] = "declined"
        decline = {"type": "ravenport.decline", "id": rand32(), "replyTo": oid, "from": rec["msg"]["terms"]["clientAgent"]}
        if b.get("reason"):
            decline["reason"] = str(b["reason"])
        endpoint = self._endpoint_for(rec, rec["msg"])
        parts = self._post(endpoint, decline, rec["ctx"]) if endpoint else []
        self._log("control", decline, "declined", decline.get("reason", "") + ("" if endpoint else " (no endpoint)"))
        return {"decline": decline, "reply": parts[0] if parts else None}

    def c_place(self, b: dict) -> dict:
        oid = p_hex(b.get("offerId"), "offerId", 32)
        force = bool(b.get("force", False))
        with self.lock:
            deal, rec = self.deals.get(oid), self.offers.get(oid)
            earlier = [o["orderId"] for o in self.orders.values() if o.get("offerId") == oid]
        need(not earlier or force, f"order {earlier} was already placed for this deal; one order per deal")  # AMB-25
        if deal:
            m, seller_auth = deal["offer"], deal["sellerAuth"]
            checks = [check("deal", True, f"deal on this offer ({deal['via']})")]
        else:
            need(rec is not None, "unknown offer id")
            need(force, "no deal on this offer (negotiation §2); pass force to place anyway")
            m, seller_auth = rec["msg"], optional(rec["msg"], "auth")
            checks = [check("deal", False, "no deal on this offer; placing because force is set")]
        t, L = m["terms"], m["listing"]
        amount = p_uint(b["amount"], "amount") if b.get("amount") is not None else int(t["price"])
        with_client = bool(b.get("withClientAgent", t["clientAgent"] is not None))
        owner_agent = t["contractorAgent"] if L["kind"] == SERVICE else t["clientAgent"]
        checks += self.listing_doc_checks(L, owner_agent)
        nesp_ok = p_caip(t["nesp"], "terms.nesp") == (self.chain_id, self.nesp)
        checks.append(check("nesp", nesp_ok, "terms.nesp is the proxy's current NESP" if nesp_ok
                            else "terms.nesp is not the proxy's current NESP; the seller's auth would fail"))
        blocking = [c for c in checks if not c["ok"] and c["check"] != "deal"]
        if blocking and not force:
            self._log("control", {"type": "place", "id": oid}, "not placed", "; ".join(c["reason"] for c in blocking))
            return {"ok": False, "error": "pre-placement checks failed", "checks": checks}
        # AMB-20: an amount other than the price (0 included) is placed as asked; the buyer may deposit later
        checks.append(check("amount", amount == int(t["price"]), f"amount {amount}, deal price {t['price']}"))
        need(t["token"].lower() == ZERO_ADDR, "only ETH orders are supported by this pilot buyer")
        empty = (ZERO_ADDR, 0, bytes(32), b"")
        client_slot = empty
        if with_client:
            nonce = rand32()
            digest = self.auth_digest(0, self.agent, m, nonce)
            client_slot = (self.registry, self.agent_id, hexbytes(nonce), hexbytes(sign(digest, self.owner_key)))
        seller_slot = empty
        ka = t["contractorAgent"]
        if ka is not None and seller_auth is not None:
            seller_slot = (p_caip(ka["agentRegistry"], "")[1], int(ka["agentId"]), hexbytes(seller_auth["nonce"]),
                           hexbytes(seller_auth["signature"]))
        args =[(t["contractor"].lower(), t["token"].lower(), t["dueSec"], t["revSec"], t["disSec"]),
                client_slot, seller_slot, (L["kind"], L["uri"], hexbytes(L["contentHash"])), amount]
        types = ["(address,address,uint48,uint48,uint48)", "(address,uint256,bytes32,bytes)",
                 "(address,uint256,bytes32,bytes)", "(uint8,string,bytes32)", "uint256"]
        receipt = self.rpc.transact(self.wallet_key, self.ravenport, selector(PLACE_ORDER) + encode(types, args), amount)
        order_id, event, created_for = None, None, False
        for lg in receipt["logs"]:
            if lg["address"].lower() == self.ravenport and lg["topics"][0] == topic(ORDER_PLACED):
                order_id = int(lg["topics"][1], 16)
                v = decode(ORDER_PLACED_DATA, hexbytes(lg["data"]))
                event = dict(zip(["nesp", "client", "contractor", "clientRegistry", "contractorRegistry", "clientOwner",
                                  "contractorOwner", "listingKind", "listingUri", "listingHash"],
                                 [x.lower() if isinstance(x, str) and x.startswith("0x") else x for x in v]))
                event["listingHash"] = "0x" + event["listingHash"].hex()
                event["clientAgentId"], event["contractorAgentId"] = int(lg["topics"][2], 16), int(lg["topics"][3], 16)
        for lg in receipt["logs"]:
            if lg["address"].lower() == self.nesp and lg["topics"][0] == self.nespi.topic("OrderCreatedFor") \
                    and order_id is not None and int(lg["topics"][1], 16) == order_id \
                    and int(lg["topics"][2], 16) == int(self.ravenport, 16):
                created_for = True
        need(order_id is not None, "placeOrder succeeded but emitted no OrderPlaced")
        tx = receipt["transactionHash"]
        order = {"orderId": str(order_id), "offerId": oid, "txHash": tx, "amount": str(amount), "force": force,
                 "withClientAgent": with_client, "checks": checks, "orderPlaced": event,
                 "orderCreatedFor": created_for, "placed": None, "actions": []}
        with self.lock:
            self.orders[str(order_id)] = order
        self._log("control", {"type": "place", "id": oid}, f"placed order {order_id}",
                  "; ".join(f"{c['check']}: {c['reason']}" for c in checks))
        endpoint = self._endpoint_for(rec, m)
        reply, parts = None, []
        if endpoint:
            placed = {"type": "ravenport.placed", "id": rand32(), "replyTo": oid, "from": t["clientAgent"],
                      "orderId": str(order_id), "txHash": tx}
            parts = self._post(endpoint, placed, (rec or {}).get("ctx") or str(uuid.uuid4()))
            reply = parts[0] if parts else None
            with self.lock:
                for p in parts:
                    self._receive(p, endpoint, "", pushed=False)
        order["placed"] = {"sent": bool(endpoint), "reply": reply}
        return {"orderId": str(order_id), "txHash": tx, "placed": bool(endpoint), "reply": reply}

    def _nesp_op(self, fn: str, b: dict) -> dict:
        order_id = p_uint(b.get("orderId"), "orderId")
        receipt = self.rpc.transact(self.wallet_key, self.nesp, self.nespi.calldata(fn, [order_id]))
        state = self.order_state(order_id)
        with self.lock:
            order = self.orders.setdefault(str(order_id), {"orderId": str(order_id), "actions": []})
            order["actions"].append({"op": fn, "txHash": receipt["transactionHash"], "after": state["state"]})
        self._log("control", {"type": fn, "id": str(order_id)}, fn, f"order {order_id} is now {state['state']}")
        return {"txHash": receipt["transactionHash"], "state": state["state"]}

    def c_withdraw(self, b: dict) -> dict:
        token = p_hex(b.get("token", ZERO_ADDR), "token", 20)
        amount = self.rpc.eth_call(self.nesp, self.nespi.calldata("withdrawableOf", [token, self.wallet]))
        amount = decode(["uint256"], amount)[0]
        if amount == 0:  # NESP reverts a zero withdrawal with ErrZeroAmount
            self._log("control", {"type": "withdraw"}, "nothing to withdraw", token)
            return {"amount": "0", "txHash": None}
        receipt = self.rpc.transact(self.wallet_key, self.nesp, self.nespi.calldata("withdraw", [token]))
        self._log("control", {"type": "withdraw"}, "withdrew", f"{amount} of {token}")
        return {"amount": str(amount), "txHash": receipt["transactionHash"]}

    def state(self) -> dict:
        with self.lock:
            offers = [{k: v for k, v in r.items() if k != "key"} | {"state": self.offer_state(r)}
                      for r in self.offers.values()]
            orders = [dict(o) for o in self.orders.values()]
            out = {"role": self.role, "agent": self.agent, "owner": self.owner, "wallet": self.wallet,
                   "nesp": self.nesp, "ravenport": self.ravenport,
                   "demand": {"uri": self.demand_uri, "contentHash": self.demand_hash},
                   "policy": {"maxPrice": str(self.max_price)}, "offers": offers,
                   "deals": list(self.deals.values()), "orders": orders, "log": list(self.log)}
        for o in orders:
            try:
                o["nesp"] = self.order_state(int(o["orderId"]))
            except Exception as e:
                o["nesp"] = {"error": str(e)}
        return out

    # -- HTTP --

    def handle(self, method: str, path: str, body: bytes):
        static = {"/registration.json": self.registration_bytes, "/demand.json": self.demand_bytes,
                  "/.well-known/agent-card.json": self.card_bytes}
        if method == "GET" and path in static:
            return 200, "application/json", static[path]
        if method == "GET" and path == "/control/state":
            return self._json(200, {"ok": True} | self.state())
        if method == "POST" and path == "/a2a":
            return self._a2a(body)
        ops = {"policy": self.c_policy, "offer": self.c_offer, "accept": self.c_accept, "decline": self.c_decline,
               "place": self.c_place, "withdraw": self.c_withdraw,
               "approve": lambda b: self._nesp_op("approveReceipt", b),
               "dispute": lambda b: self._nesp_op("raiseDispute", b),
               "forfeit": lambda b: self._nesp_op("timeoutForfeit", b)}
        op = path.removeprefix("/control/")
        if method == "POST" and op in ops:
            try:
                b = json.loads(body or b"{}")
                need(isinstance(b, dict), "body is not a JSON object")
                out = ops[op](b)
                return self._json(200, out if out.get("ok") is False else {"ok": True} | out)
            except Reject as r:
                return self._json(200, {"ok": False, "error": str(r)})
            except Revert as e:
                return self._json(200, {"ok": False, "error": f"reverted: {e}"})
            except Exception as e:
                return self._json(200, {"ok": False, "error": repr(e)})
        return self._json(404, {"ok": False, "error": f"no route {method} {path}"})

    def _a2a(self, body: bytes):
        try:
            req = json.loads(body)
            rid = req.get("id")
            need(req.get("method") == "message/send", "method is not message/send")
            msg = req["params"]["message"]
        except (Reject, ValueError, KeyError, TypeError, AttributeError) as e:
            return self._json(200, {"jsonrpc": "2.0", "id": None, "error": {"code": -32600, "message": str(e)}})
        ctx = msg.get("contextId") or str(uuid.uuid4())
        out = []
        with self.lock:
            parts = ravenport_parts(msg)
            if not parts:
                self._log("recv", {}, "ignored", "A2A message without a Ravenport DataPart")
            for d in parts:
                answer = self._receive(d, None, ctx, pushed=True)
                if answer:
                    out.append(answer)
                    self._log("send", answer, "answered", "in the JSON-RPC result")
        return self._json(200, {"jsonrpc": "2.0", "id": rid, "result": a2a_message(out, ctx, "agent")})

    @staticmethod
    def _json(status: int, obj) -> tuple:
        return status, "application/json", json.dumps(obj, default=str).encode()
