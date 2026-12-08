"""The negotiation messages of specs/spec-negotiation.md §3 as typed values, parsed strictly at the boundary.

`parse_message` turns a received JSON object into one of Offer, Accept, Decline, Registered or raises
FormatError; everything past it trusts these types. `wire()` gives back the JSON a party sends.
"""

import re
from dataclasses import dataclass

ZERO_ADDR = "0x" + "00" * 20
ZERO32 = "0x" + "00" * 32
TYPES = ("ravenport.offer", "ravenport.accept", "ravenport.decline", "ravenport.registered")
SERVICE, DEMAND = 0, 1

_UINT = re.compile(r"0|[1-9][0-9]*")
_HEX = re.compile(r"0x[0-9a-fA-F]*")
_CANON_REG = re.compile(r"eip155:(0|[1-9][0-9]*):(0x[0-9a-f]{40})")
_LOOSE_REG = re.compile(r"eip155:(0|[1-9][0-9]*):(0x[0-9a-fA-F]{40})")


class FormatError(ValueError):
    """The message does not follow negotiation §3; the receiver treats it as not received."""


def need(cond: bool, why: str) -> None:
    if not cond:
        raise FormatError(why)


def hexstr(v, nbytes: int | None, what: str) -> str:
    """0x hex of any case (receivers compare by value, negotiation §3.1), returned lowercase."""
    need(isinstance(v, str) and _HEX.fullmatch(v) is not None and len(v) % 2 == 0, f"{what}: not 0x hex")
    need(nbytes is None or len(v) == 2 + 2 * nbytes, f"{what}: not {nbytes} bytes")
    return v.lower()


def address(v, what: str) -> str:
    return hexstr(v, 20, what)


def uint256(v, what: str) -> int:
    need(isinstance(v, str) and _UINT.fullmatch(v) is not None, f"{what}: not a decimal integer string")
    n = int(v)
    need(n < 2**256, f"{what}: above uint256")
    return n


def jsonint(v, bits: int, what: str) -> int:
    need(isinstance(v, int) and not isinstance(v, bool), f"{what}: not a JSON integer")
    need(0 <= v < 2**bits, f"{what}: out of uint{bits} range")
    return v


def split_caip(text: str, strict: bool) -> tuple[int, str]:
    """`eip155:{chainId}:{address}` -> (chainId, lowercase address). strict demands SPEC §2.1's canonical form."""
    m = (_CANON_REG if strict else _LOOSE_REG).fullmatch(text) if isinstance(text, str) else None
    need(m is not None, f"{text!r}: not {'the canonical ' if strict else ''}eip155:{{chainId}}:{{address}}")
    return int(m.group(1)), m.group(2).lower()


@dataclass(frozen=True)
class Agent:
    chain_id: int
    registry: str  # lowercase identity registry address
    agent_id: int

    @property
    def canonical(self) -> str:
        return f"eip155:{self.chain_id}:{self.registry}"

    def wire(self) -> dict:
        return {"agentRegistry": self.canonical, "agentId": str(self.agent_id)}

    def cli(self) -> str:
        return f"{self.registry}:{self.agent_id}"

    @classmethod
    def parse(cls, v, what: str) -> "Agent | None":
        if v is None:
            return None
        need(isinstance(v, dict), f"{what}: not an object or null")
        chain_id, registry = split_caip(v.get("agentRegistry"), strict=True)
        return cls(chain_id, registry, uint256(v.get("agentId"), f"{what}.agentId"))

    @classmethod
    def from_registration(cls, entry: dict) -> "Agent":
        """A registration-file / listing-document `registrations[]` entry, compared after canonicalising (SPEC §2.1)."""
        chain_id, registry = split_caip(entry.get("agentRegistry"), strict=False)
        raw = entry.get("agentId")
        if isinstance(raw, int) and not isinstance(raw, bool):
            agent_id = raw
        else:
            agent_id = uint256(raw, "registrations[].agentId")
        return cls(chain_id, registry, agent_id)


@dataclass(frozen=True)
class ListingRef:
    kind: int
    uri: str
    content_hash: str

    def wire(self) -> dict:
        return {"kind": self.kind, "uri": self.uri, "contentHash": self.content_hash}

    @classmethod
    def parse(cls, v, what: str = "listing") -> "ListingRef":
        need(isinstance(v, dict), f"{what}: not an object")
        kind = jsonint(v.get("kind"), 8, f"{what}.kind")
        need(kind in (SERVICE, DEMAND), f"{what}.kind: not 0 or 1")
        need(isinstance(v.get("uri"), str), f"{what}.uri: not a string")
        return cls(kind, v["uri"], hexstr(v.get("contentHash"), 32, f"{what}.contentHash"))


@dataclass(frozen=True)
class Terms:
    chain_id: int
    nesp: str
    token: str
    price: int
    due: int
    rev: int
    dis: int
    client: str
    contractor: str
    client_agent: Agent | None
    contractor_agent: Agent | None

    @property
    def nesp_caip(self) -> str:
        return f"eip155:{self.chain_id}:{self.nesp}"

    def agent_of(self, role: str) -> Agent | None:
        return self.client_agent if role == "client" else self.contractor_agent

    def wallet_of(self, role: str) -> str:
        return self.client if role == "client" else self.contractor

    def wire(self) -> dict:
        return {"nesp": self.nesp_caip, "token": self.token, "price": str(self.price), "dueSec": self.due,
                "revSec": self.rev, "disSec": self.dis, "client": self.client, "contractor": self.contractor,
                "clientAgent": self.client_agent.wire() if self.client_agent else None,
                "contractorAgent": self.contractor_agent.wire() if self.contractor_agent else None}

    @classmethod
    def parse(cls, v) -> "Terms":
        need(isinstance(v, dict), "terms: not an object")
        for k in ("nesp", "token", "price", "dueSec", "revSec", "disSec", "client", "contractor", "clientAgent",
                  "contractorAgent"):
            need(k in v, f"terms.{k}: missing (every terms field MUST be filled)")
        chain_id, nesp = split_caip(v["nesp"], strict=False)
        return cls(chain_id, nesp, address(v["token"], "terms.token"), uint256(v["price"], "terms.price"),
                   jsonint(v["dueSec"], 48, "terms.dueSec"), jsonint(v["revSec"], 48, "terms.revSec"),
                   jsonint(v["disSec"], 48, "terms.disSec"), address(v["client"], "terms.client"),
                   address(v["contractor"], "terms.contractor"), Agent.parse(v["clientAgent"], "terms.clientAgent"),
                   Agent.parse(v["contractorAgent"], "terms.contractorAgent"))


def owner_role(listing: ListingRef) -> str:
    """The side whose agent the listing belongs to: a service is the contractor's, a demand the client's."""
    return "contractor" if listing.kind == SERVICE else "client"


@dataclass(frozen=True)
class Offer:
    id: str
    sender: Agent | None
    reply_to: str | None
    listing: ListingRef
    terms: Terms
    task_hash: str | None
    expires_at: int
    deal_sig: str

    def wire(self) -> dict:
        out = {"type": "ravenport.offer", "id": self.id, "from": self.sender.wire() if self.sender else None}
        if self.reply_to is not None:
            out["replyTo"] = self.reply_to
        out.update({"listing": self.listing.wire(), "terms": self.terms.wire()})
        if self.task_hash is not None:
            out["taskHash"] = self.task_hash
        out.update({"expiresAt": self.expires_at, "dealSig": self.deal_sig})
        return out


@dataclass(frozen=True)
class Accept:
    id: str
    sender: Agent | None
    reply_to: str
    deal_sig: str

    def wire(self) -> dict:
        return {"type": "ravenport.accept", "id": self.id, "from": self.sender.wire() if self.sender else None,
                "replyTo": self.reply_to, "dealSig": self.deal_sig}


@dataclass(frozen=True)
class Decline:
    id: str
    sender: Agent | None
    reply_to: str
    sig: str
    reason: str | None = None

    def wire(self) -> dict:
        out = {"type": "ravenport.decline", "id": self.id, "from": self.sender.wire() if self.sender else None,
               "replyTo": self.reply_to, "sig": self.sig}
        if self.reason is not None:
            out["reason"] = self.reason
        return out


@dataclass(frozen=True)
class Registered:
    id: str
    sender: Agent | None
    reply_to: str
    order_id: int
    tx_hash: str

    def wire(self) -> dict:
        return {"type": "ravenport.registered", "id": self.id, "from": self.sender.wire() if self.sender else None,
                "replyTo": self.reply_to, "orderId": str(self.order_id), "txHash": self.tx_hash}


Message = Offer | Accept | Decline | Registered


def message_id(obj) -> str | None:
    """The id of a received object, when it has a well-formed one, for the duplicate check of negotiation §5."""
    try:
        return hexstr(obj.get("id"), 32, "id") if isinstance(obj, dict) else None
    except FormatError:
        return None


def parse_message(obj, rules: bool = True) -> Message:
    """Negotiation §3 format check. Unknown fields are ignored; with `rules`, the cross-field rules of §3.2 too."""
    need(isinstance(obj, dict), "message: not an object")
    kind = obj.get("type")
    need(kind in TYPES, f"type {kind!r}: not a Ravenport message type")
    mid = hexstr(obj.get("id"), 32, "id")
    need("from" in obj, "from: missing")
    sender = Agent.parse(obj["from"], "from")
    reply_to = None if obj.get("replyTo") is None and kind == "ravenport.offer" else hexstr(obj.get("replyTo"), 32, "replyTo")
    if kind == "ravenport.offer":
        listing, terms = ListingRef.parse(obj.get("listing")), Terms.parse(obj.get("terms"))
        task_hash = None if obj.get("taskHash") is None else hexstr(obj["taskHash"], 32, "taskHash")
        offer = Offer(mid, sender, reply_to, listing, terms, task_hash, jsonint(obj.get("expiresAt"), 64, "expiresAt"),
                      hexstr(obj.get("dealSig"), None, "dealSig"))
        if rules:
            check_offer_rules(offer)
        return offer
    if kind == "ravenport.accept":
        return Accept(mid, sender, reply_to, hexstr(obj.get("dealSig"), None, "dealSig"))
    if kind == "ravenport.decline":
        reason = obj.get("reason")
        need(reason is None or isinstance(reason, str), "reason: not a string")
        return Decline(mid, sender, reply_to, hexstr(obj.get("sig"), None, "sig"), reason)
    return Registered(mid, sender, reply_to, uint256(obj.get("orderId"), "orderId"), hexstr(obj.get("txHash"), 32, "txHash"))


def check_offer_rules(o: Offer) -> None:
    """Negotiation §3.2: windows above 0, the listing owner's agent filled, two different agents on the NESP chain."""
    t = o.terms
    need(min(t.due, t.rev, t.dis) > 0, "terms: dueSec, revSec and disSec MUST be greater than 0")
    need(t.agent_of(owner_role(o.listing)) is not None,
         f"terms.{owner_role(o.listing)}Agent: MUST be filled for a {'service' if o.listing.kind == SERVICE else 'demand'} listing")
    need(t.client_agent is None or t.client_agent != t.contractor_agent, "terms: clientAgent equals contractorAgent")
    for a in (t.client_agent, t.contractor_agent):
        need(a is None or a.chain_id == t.chain_id, "terms: an agent's registry is not on the chain of terms.nesp")
