"""Negotiation messages (spec-negotiation §3-§5): parse JSON at the boundary, then an offer book applying §2 states and §5 checks."""

import re
from dataclasses import dataclass
from enum import Enum

from .ravenport import ZERO_BYTES32, ROLE_CONTRACTOR, auth_digest, deal_digest
from .sig import is_valid_signature_now

HEX32 = re.compile(r"0x[0-9a-fA-F]{64}")
ADDRESS = re.compile(r"0x[0-9a-fA-F]{40}")
HEX_BYTES = re.compile(r"0x(?:[0-9a-fA-F]{2})*")
DECIMAL = re.compile(r"0|[1-9][0-9]*")
EIP155 = re.compile(r"eip155:(0|[1-9][0-9]*):(0x[0-9a-fA-F]{40})")
TYPES = ("ravenport.offer", "ravenport.accept", "ravenport.decline", "ravenport.placed")
CLIENT, CONTRACTOR = "client", "contractor"


class Malformed(ValueError):
    pass


def _req(obj: dict, key: str):
    if key not in obj:
        raise Malformed(f"missing {key}")
    return obj[key]


def _match(rx: re.Pattern, v, what: str) -> str:
    if not isinstance(v, str) or not rx.fullmatch(v):
        raise Malformed(f"bad {what}: {v!r}")
    return v


def _decimal(v, bits: int, what: str) -> int:
    n = int(_match(DECIMAL, v, what))
    if n >= 1 << bits:
        raise Malformed(f"{what} exceeds uint{bits}")
    return n


def _json_int(v, bits: int, what: str) -> int:
    if type(v) is not int or not 0 <= v < 1 << bits:
        raise Malformed(f"bad {what}: {v!r}")
    return v


def _hex32(v, what: str) -> str:
    return _match(HEX32, v, what).lower()


def _address(v, what: str) -> str:
    return _match(ADDRESS, v, what).lower()


def _hex_bytes(v, what: str) -> bytes:
    return bytes.fromhex(_match(HEX_BYTES, v, what)[2:])


@dataclass(frozen=True)
class AgentRef:
    registry: str  # verbatim: RavenportDeal signs the string as written
    chain_id: int
    address: str
    agent_id: int

    @property
    def key(self) -> tuple:
        return (self.chain_id, self.address, self.agent_id)


def parse_agent(v) -> AgentRef | None:
    if v is None:
        return None
    if not isinstance(v, dict):
        raise Malformed("agent must be an object or null")
    registry = _req(v, "agentRegistry")
    m = EIP155.fullmatch(registry) if isinstance(registry, str) else None
    if not m:
        raise Malformed(f"bad agentRegistry: {registry!r}")
    return AgentRef(registry, int(m[1]), m[2].lower(), _decimal(_req(v, "agentId"), 256, "agentId"))


@dataclass(frozen=True)
class Terms:
    chain_id: int
    nesp: str
    token: str
    price: int
    due_sec: int
    rev_sec: int
    dis_sec: int
    client: str
    contractor: str
    client_agent: AgentRef | None
    contractor_agent: AgentRef | None

    def agent(self, side: str) -> AgentRef | None:
        return self.client_agent if side == CLIENT else self.contractor_agent

    def wallet(self, side: str) -> str:
        return self.client if side == CLIENT else self.contractor

    def party(self, side: str) -> tuple:
        a = self.agent(side)
        return ("agent", a.key) if a else ("wallet", self.wallet(side))


@dataclass(frozen=True)
class Listing:
    kind: int
    uri: str
    content_hash: str


@dataclass(frozen=True)
class Auth:
    nonce: str
    signature: bytes


@dataclass(frozen=True)
class Message:
    type: str
    id: str
    frm: AgentRef | None
    reply_to: str | None
    listing: Listing | None = None
    terms: Terms | None = None
    task_hash: str | None = None
    expires_at: int | None = None
    deal_sig: bytes | None = None
    auth: Auth | None = None
    order_id: int | None = None
    tx_hash: str | None = None


def _parse_terms(t) -> Terms:
    if not isinstance(t, dict):
        raise Malformed("terms must be an object")
    m = EIP155.fullmatch(_req(t, "nesp")) if isinstance(t.get("nesp"), str) else None
    if not m:
        raise Malformed("bad terms.nesp")
    return Terms(
        chain_id=int(m[1]), nesp=m[2].lower(), token=_address(_req(t, "token"), "token"),
        price=_decimal(_req(t, "price"), 256, "price"),
        due_sec=_json_int(_req(t, "dueSec"), 48, "dueSec"), rev_sec=_json_int(_req(t, "revSec"), 48, "revSec"),
        dis_sec=_json_int(_req(t, "disSec"), 48, "disSec"),
        client=_address(_req(t, "client"), "client"), contractor=_address(_req(t, "contractor"), "contractor"),
        client_agent=parse_agent(_req(t, "clientAgent")), contractor_agent=parse_agent(_req(t, "contractorAgent")),
    )


def _parse_listing(v) -> Listing:
    if not isinstance(v, dict):
        raise Malformed("listing must be an object")
    kind = _req(v, "kind")
    if type(kind) is not int or kind not in (0, 1):
        raise Malformed(f"bad listing.kind: {kind!r}")
    uri = _req(v, "uri")
    if not isinstance(uri, str):
        raise Malformed("listing.uri must be a string")
    return Listing(kind, uri, _hex32(_req(v, "contentHash"), "contentHash"))


def _parse_auth(v) -> Auth | None:
    if v is None:
        return None
    if not isinstance(v, dict):
        raise Malformed("auth must be an object")
    return Auth(_hex32(_req(v, "nonce"), "auth.nonce"), _hex_bytes(_req(v, "signature"), "auth.signature"))


def parse_message(obj) -> Message:
    """§3. Unknown fields are ignored (§3.1). Raises Malformed."""
    if not isinstance(obj, dict):
        raise Malformed("message must be an object")
    typ = _req(obj, "type")
    if typ not in TYPES:
        raise Malformed(f"unknown type {typ!r}")
    common = dict(type=typ, id=_hex32(_req(obj, "id"), "id"), frm=parse_agent(_req(obj, "from")))
    reply_to = obj.get("replyTo")
    if typ != "ravenport.offer" or reply_to is not None:
        reply_to = _hex32(_req(obj, "replyTo"), "replyTo")
    if typ == "ravenport.offer":
        terms, listing = _parse_terms(_req(obj, "terms")), _parse_listing(_req(obj, "listing"))
        owner = terms.contractor_agent if listing.kind == 0 else terms.client_agent
        if owner is None:
            raise Malformed("listing owner's agent missing")
        if terms.client_agent and terms.contractor_agent and terms.client_agent.key == terms.contractor_agent.key:
            raise Malformed("clientAgent equals contractorAgent")
        task_hash = obj.get("taskHash")
        return Message(**common, reply_to=reply_to, listing=listing, terms=terms,
                       task_hash=None if task_hash is None else _hex32(task_hash, "taskHash"),
                       expires_at=_json_int(_req(obj, "expiresAt"), 64, "expiresAt"),
                       deal_sig=_hex_bytes(_req(obj, "dealSig"), "dealSig"), auth=_parse_auth(obj.get("auth")))
    if typ == "ravenport.accept":
        return Message(**common, reply_to=reply_to, deal_sig=_hex_bytes(_req(obj, "dealSig"), "dealSig"),
                       auth=_parse_auth(obj.get("auth")))
    if typ == "ravenport.decline":
        return Message(**common, reply_to=reply_to)
    return Message(**common, reply_to=reply_to, order_id=_decimal(_req(obj, "orderId"), 256, "orderId"),
                   tx_hash=_hex32(_req(obj, "txHash"), "txHash"))


def deal_values(offer: Message) -> dict:
    """§4: the RavenportDeal both sides sign for one offer."""
    t, l = offer.terms, offer.listing
    ca, ka = t.client_agent, t.contractor_agent
    return {
        "offerId": offer.id, "listingKind": l.kind, "listingUri": l.uri, "listingHash": l.content_hash,
        "chainId": t.chain_id, "nesp": t.nesp, "tokenAddr": t.token, "price": t.price,
        "dueSec": t.due_sec, "revSec": t.rev_sec, "disSec": t.dis_sec, "client": t.client, "contractor": t.contractor,
        "clientAgentRegistry": ca.registry if ca else "", "clientAgentId": ca.agent_id if ca else 0,
        "contractorAgentRegistry": ka.registry if ka else "", "contractorAgentId": ka.agent_id if ka else 0,
        "taskHash": offer.task_hash or ZERO_BYTES32, "expiresAt": offer.expires_at,
    }


def seller_auth_values(offer: Message, nonce: str) -> dict:
    """§3.6: the role-1 AgentOrderAuth whose fields come from terms, listing and auth.nonce."""
    t, l, a = offer.terms, offer.listing, offer.terms.contractor_agent
    return {
        "role": ROLE_CONTRACTOR, "identityRegistry": a.address, "agentId": a.agent_id, "nesp": t.nesp,
        "client": t.client, "contractor": t.contractor, "tokenAddr": t.token, "dueSec": t.due_sec,
        "revSec": t.rev_sec, "disSec": t.dis_sec, "listingKind": l.kind, "listingUri": l.uri,
        "listingHash": l.content_hash, "nonce": nonce,
    }


def other(side: str) -> str:
    return CONTRACTOR if side == CLIENT else CLIENT


def sender_side(frm: AgentRef | None, terms: Terms) -> str:
    if frm is None:
        nulls = [s for s in (CLIENT, CONTRACTOR) if terms.agent(s) is None]
        if len(nulls) != 1:
            raise Malformed("from is null but no single side lacks an agent")
        return nulls[0]
    for s in (CLIENT, CONTRACTOR):
        if terms.agent(s) and terms.agent(s).key == frm.key:
            return s
    raise Malformed("from is neither party's agent")


class State(Enum):
    VALID = "valid"
    CLOSED = "closed"
    DECLINED = "declined"
    SUPERSEDED = "superseded"
    EXPIRED = "expired"


@dataclass
class Entry:
    offer: Message
    side: str
    state: State


class OfferBook:
    """One negotiation log as either party sees it. `receive` returns (effective, reason); reasons are diagnostic only."""

    def __init__(self, chain):
        self.chain = chain
        self.entries: dict[str, Entry] = {}
        self.ids: set[str] = set()

    def state(self, offer_id: str, now: int) -> State:
        e = self.entries[offer_id]
        return State.EXPIRED if e.state is State.VALID and now >= e.offer.expires_at else e.state

    def _signer(self, terms: Terms, side: str) -> str | None:
        a = terms.agent(side)
        return self.chain.owner_of(a.chain_id, a.address, a.agent_id) if a else terms.wallet(side)

    def _deal_sig_ok(self, offer: Message, side: str, sig: bytes) -> bool:
        signer = self._signer(offer.terms, side)
        return signer is not None and is_valid_signature_now(
            self.chain, offer.terms.chain_id, signer, deal_digest(deal_values(offer)), sig)

    def _auth_ok(self, offer: Message, auth: Auth) -> bool:
        t, a = offer.terms, offer.terms.contractor_agent
        if a.chain_id != t.chain_id:
            return False
        owner = self.chain.owner_of(a.chain_id, a.address, a.agent_id)
        digest = auth_digest(t.chain_id, self.chain.proxy, seller_auth_values(offer, auth.nonce))
        return (owner is not None and is_valid_signature_now(self.chain, t.chain_id, owner, digest, auth.signature)
                and not self.chain.is_used(t.chain_id, a.address, a.agent_id, auth.nonce))

    @staticmethod
    def _auth_presence(terms: Terms, side: str, auth: Auth | None) -> str | None:
        needs = side == CONTRACTOR and terms.contractor_agent is not None
        if needs and auth is None:
            return "authMissing"
        if not needs and auth is not None:
            return "authForbidden"
        return None

    def receive(self, obj: dict, now: int) -> tuple[bool, str]:
        try:
            msg = parse_message(obj)
        except Malformed:
            return False, "malformed"
        if msg.id in self.ids:
            return False, "duplicateId"
        reason = self._apply(msg, now)
        if reason is None:
            self.ids.add(msg.id)
        return reason is None, reason or "ok"

    def _apply(self, msg: Message, now: int) -> str | None:
        if msg.type == "ravenport.offer":
            return self._offer(msg, now)
        entry = self.entries.get(msg.reply_to)
        if entry is None:
            return "unknownOffer"
        offer, responder = entry.offer, other(entry.side)
        expected_from = offer.terms.agent(responder if msg.type != "ravenport.placed" else CLIENT)
        if (msg.frm.key if msg.frm else None) != (expected_from.key if expected_from else None):
            return "wrongSender"
        if msg.type == "ravenport.placed":
            return None if self.state(msg.reply_to, now) is State.CLOSED else "offerNotClosed"
        if msg.type == "ravenport.decline":
            if self.state(msg.reply_to, now) is not State.VALID:
                return "offerNotValid"
            entry.state = State.DECLINED
            return None
        if bad := self._auth_presence(offer.terms, responder, msg.auth):
            return bad
        if not self._deal_sig_ok(offer, responder, msg.deal_sig):
            return "badDealSig"
        if self.state(msg.reply_to, now) is not State.VALID:
            return "offerNotValid"
        if msg.auth and not self._auth_ok(offer, msg.auth):
            return "badAuth"
        entry.state = State.CLOSED
        return None

    def _offer(self, msg: Message, now: int) -> str | None:
        t = msg.terms
        if (t.chain_id, t.nesp) != (self.chain.chain_id, self.chain.nesp.lower()):
            return "wrongNesp"
        try:
            side = sender_side(msg.frm, t)
        except Malformed:
            return "wrongSender"
        if bad := self._auth_presence(t, side, msg.auth):
            return bad
        if not self._deal_sig_ok(msg, side, msg.deal_sig):
            return "badDealSig"
        if now >= msg.expires_at:
            return "offerNotValid"
        if msg.auth and not self._auth_ok(msg, msg.auth):
            return "badAuth"
        key = (t.party(side), t.party(other(side)), msg.listing)
        for e in self.entries.values():
            if e.state is State.VALID and (e.offer.terms.party(e.side), e.offer.terms.party(other(e.side)), e.offer.listing) == key:
                e.state = State.SUPERSEDED
        self.entries[msg.id] = Entry(msg, side, State.VALID)
        return None
