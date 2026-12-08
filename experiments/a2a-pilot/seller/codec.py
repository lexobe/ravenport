"""The data shapes of the negotiation (negotiation §3) and their strict parsers.

Everything that arrives from outside (a message, a registration file, a control body) is parsed here into
frozen dataclasses; the rest of the package trusts them. Addresses are kept as 0x-lowercase strings, ids and
hashes as 0x-lowercase 32-byte hex, uint256 values as ints.
"""

import re
from dataclasses import dataclass

from Crypto.Hash import keccak as _keccak
from eth_abi import encode

ZERO_ADDR = "0x" + "00" * 20
ZERO32 = "0x" + "00" * 32
UINT48_MAX = 2**48 - 1
UINT64_MAX = 2**64 - 1
UINT256_MAX = 2**256 - 1
KIND_SERVICE, KIND_DEMAND = 0, 1
TYPES = ("ravenport.offer", "ravenport.accept", "ravenport.decline", "ravenport.registered")
EXTENSION_URI = "https://github.com/lexobe/ravenport/blob/main/specs/spec-negotiation.md"


class FormatError(ValueError):
    """The input does not have the shape negotiation §3 (or SPEC §3/§4.1) gives it."""


def keccak(data: bytes) -> bytes:
    return _keccak.new(digest_bits=256, data=data).digest()


def hx(b: bytes) -> str:
    return "0x" + b.hex()


def unhex(s: str) -> bytes:
    return bytes.fromhex(s.removeprefix("0x"))


def checksum(addr: str) -> str:
    low = addr.lower().removeprefix("0x")
    h = keccak(low.encode()).hex()
    return "0x" + "".join(c.upper() if int(h[i], 16) >= 8 else c for i, c in enumerate(low))


_HEX = re.compile(r"0x[0-9a-fA-F]*")
_DEC = re.compile(r"0|[1-9][0-9]*")
_CAIP = re.compile(r"eip155:(0|[1-9][0-9]*):(0x[0-9a-fA-F]{40})")


def p_hex(v, nbytes: int, what: str) -> str:
    """0x hex of exactly nbytes; compared by value, so any case is read and lowercased."""
    if not isinstance(v, str) or not _HEX.fullmatch(v) or len(v) != 2 + 2 * nbytes:
        raise FormatError(f"{what}: expected 0x hex of {nbytes} bytes, got {v!r}")
    return v.lower()


def p_addr(v, what: str) -> str:
    return p_hex(v, 20, what)


def p_bytes(v, what: str) -> bytes:
    if not isinstance(v, str) or not _HEX.fullmatch(v) or len(v) % 2:
        raise FormatError(f"{what}: expected 0x hex bytes, got {v!r}")
    return unhex(v)


def p_uint_str(v, what: str, bound: int = UINT256_MAX) -> int:
    """negotiation §3.1: uint256 values are decimal strings, no leading zero, no sign."""
    if not isinstance(v, str) or not _DEC.fullmatch(v) or int(v) > bound:
        raise FormatError(f"{what}: expected a decimal integer string, got {v!r}")
    return int(v)


def p_int(v, what: str, bound: int, low: int = 0) -> int:
    """negotiation §3.1: the other integers are JSON integers."""
    if type(v) is not int or v < low or v > bound:
        raise FormatError(f"{what}: expected a JSON integer in [{low}, {bound}], got {v!r}")
    return v


def p_str(v, what: str) -> str:
    if not isinstance(v, str):
        raise FormatError(f"{what}: expected a string, got {v!r}")
    return v


@dataclass(frozen=True)
class AgentRef:
    """SPEC §2.1: (agentRegistry, agentId), agentRegistry = eip155:{chainId}:{registry}."""
    chain_id: int
    registry: str
    agent_id: int

    @property
    def registry_str(self) -> str:
        return f"eip155:{self.chain_id}:{self.registry}"

    def json(self) -> dict:
        return {"agentRegistry": self.registry_str, "agentId": str(self.agent_id)}

    def cli(self) -> str:
        return f"{self.registry}:{self.agent_id}"


def p_caip(v, what: str, canonical: bool = False) -> tuple[int, str]:
    """eip155:{chainId}:{address}. `canonical` (SPEC §2.1) also requires the address in lowercase: a message's
    agentRegistry is signed as a string, so any other spelling is a format error (negotiation §3.1)."""
    if not isinstance(v, str) or not (m := _CAIP.fullmatch(v)):
        raise FormatError(f"{what}: expected eip155:{{chainId}}:{{address}}, got {v!r}")
    if canonical and m.group(2) != m.group(2).lower():
        raise FormatError(f"{what}: not in canonical form (SPEC §2.1: lowercase address), got {v!r}")
    return int(m.group(1)), m.group(2).lower()


def p_agent(v, what: str) -> AgentRef | None:
    """A message agent: null, or {agentRegistry, agentId (decimal string)}."""
    if v is None:
        return None
    if not isinstance(v, dict):
        raise FormatError(f"{what}: expected an object or null")
    chain_id, registry = p_caip(v.get("agentRegistry"), f"{what}.agentRegistry", canonical=True)
    return AgentRef(chain_id, registry, p_uint_str(v.get("agentId"), f"{what}.agentId"))


def p_agent_loose(v, what: str) -> AgentRef:
    """A registrations[] entry of a registration file or listing document: 8004 writes the registry address
    checksummed and agentId as a JSON integer; SPEC §2.1 compares them in canonical form and by value."""
    if not isinstance(v, dict):
        raise FormatError(f"{what}: expected an object")
    chain_id, registry = p_caip(v.get("agentRegistry"), f"{what}.agentRegistry")
    raw = v.get("agentId")
    agent_id = raw if type(raw) is int and raw >= 0 else p_uint_str(raw, f"{what}.agentId")
    return AgentRef(chain_id, registry, agent_id)


@dataclass(frozen=True)
class NespRef:
    chain_id: int
    address: str

    def __str__(self) -> str:
        return f"eip155:{self.chain_id}:{self.address}"


@dataclass(frozen=True)
class ListingRef:
    """Contract spec §3 ListingRef; the message field `listing`."""
    kind: int
    uri: str
    content_hash: str

    def digest(self) -> str:
        """contract spec §3: keccak256(abi.encode(kind, keccak256(bytes(uri)), contentHash))."""
        return hx(keccak(encode(["uint8", "bytes32", "bytes32"],
                                [self.kind, keccak(self.uri.encode()), unhex(self.content_hash)])))

    def json(self) -> dict:
        return {"kind": self.kind, "uri": self.uri, "contentHash": self.content_hash}


def p_listing(v, what: str = "listing") -> ListingRef:
    if not isinstance(v, dict):
        raise FormatError(f"{what}: expected an object")
    kind = p_int(v.get("kind"), f"{what}.kind", 1)
    return ListingRef(kind, p_str(v.get("uri"), f"{what}.uri"), p_hex(v.get("contentHash"), 32, f"{what}.contentHash"))


@dataclass(frozen=True)
class Terms:
    nesp: NespRef
    token: str
    price: int
    due: int
    rev: int
    dis: int
    client: str
    contractor: str
    client_agent: AgentRef | None
    contractor_agent: AgentRef | None

    def json(self) -> dict:
        return {"nesp": str(self.nesp), "token": self.token, "price": str(self.price), "dueSec": self.due,
                "revSec": self.rev, "disSec": self.dis, "client": self.client, "contractor": self.contractor,
                "clientAgent": self.client_agent.json() if self.client_agent else None,
                "contractorAgent": self.contractor_agent.json() if self.contractor_agent else None}


def p_terms(v, listing_kind: int, zero_windows_ok: bool = False) -> Terms:
    """negotiation §3.2. Windows MUST be greater than 0; `zero_windows_ok` only serves the digest control op,
    since §4 defines a digest for any offer object."""
    if not isinstance(v, dict):
        raise FormatError("terms: expected an object")
    for k in ("nesp", "token", "price", "dueSec", "revSec", "disSec", "client", "contractor", "clientAgent",
              "contractorAgent"):
        if k not in v:
            raise FormatError(f"terms.{k}: missing (negotiation §3.2: every terms field MUST be filled)")
    chain_id, nesp = p_caip(v["nesp"], "terms.nesp")
    min_window = 0 if zero_windows_ok else 1
    t = Terms(NespRef(chain_id, nesp), p_addr(v["token"], "terms.token"), p_uint_str(v["price"], "terms.price"),
              p_int(v["dueSec"], "terms.dueSec", UINT48_MAX, min_window), p_int(v["revSec"], "terms.revSec", UINT48_MAX, min_window),
              p_int(v["disSec"], "terms.disSec", UINT48_MAX, min_window), p_addr(v["client"], "terms.client"),
              p_addr(v["contractor"], "terms.contractor"), p_agent(v["clientAgent"], "terms.clientAgent"),
              p_agent(v["contractorAgent"], "terms.contractorAgent"))
    owner_agent = t.contractor_agent if listing_kind == KIND_SERVICE else t.client_agent
    if owner_agent is None:
        raise FormatError("terms: the listing owner's agent MUST be filled (negotiation §3.2)")
    if t.client_agent and t.contractor_agent and t.client_agent == t.contractor_agent:
        raise FormatError("terms: clientAgent and contractorAgent MUST NOT be the same (negotiation §3.2)")
    for a in (t.client_agent, t.contractor_agent):
        if a and a.chain_id != chain_id:
            raise FormatError("terms: an agent's registry MUST be on the chain of terms.nesp (negotiation §3.2)")
    return t


@dataclass(frozen=True)
class Offer:
    id: str
    reply_to: str | None
    sender: AgentRef | None
    listing: ListingRef
    terms: Terms
    task_hash: str | None
    expires_at: int
    deal_sig: bytes

    def json(self) -> dict:
        out = {"type": "ravenport.offer", "id": self.id, "from": self.sender.json() if self.sender else None,
               "listing": self.listing.json(), "terms": self.terms.json(), "expiresAt": self.expires_at,
               "dealSig": hx(self.deal_sig)}
        if self.reply_to:
            out["replyTo"] = self.reply_to
        if self.task_hash:
            out["taskHash"] = self.task_hash
        return out


@dataclass(frozen=True)
class Accept:
    id: str
    reply_to: str
    sender: AgentRef | None
    deal_sig: bytes

    def json(self) -> dict:
        return {"type": "ravenport.accept", "id": self.id, "replyTo": self.reply_to,
                "from": self.sender.json() if self.sender else None, "dealSig": hx(self.deal_sig)}


@dataclass(frozen=True)
class Decline:
    id: str
    reply_to: str
    sender: AgentRef | None
    sig: bytes
    reason: str | None

    def json(self) -> dict:
        out = {"type": "ravenport.decline", "id": self.id, "replyTo": self.reply_to,
               "from": self.sender.json() if self.sender else None, "sig": hx(self.sig)}
        if self.reason:
            out["reason"] = self.reason
        return out


@dataclass(frozen=True)
class Registered:
    id: str
    reply_to: str
    sender: AgentRef | None
    order_id: int
    tx_hash: str

    def json(self) -> dict:
        return {"type": "ravenport.registered", "id": self.id, "replyTo": self.reply_to,
                "from": self.sender.json() if self.sender else None, "orderId": str(self.order_id),
                "txHash": self.tx_hash}


Message = Offer | Accept | Decline | Registered


def message_id(v) -> str | None:
    """The `id` of a raw message if it is well formed, else None (an id-less message cannot be answered)."""
    try:
        return p_hex(v.get("id"), 32, "id") if isinstance(v, dict) else None
    except FormatError:
        return None


def parse_message(v, zero_windows_ok: bool = False) -> Message:
    """negotiation §3: one message object. Unknown fields are ignored (§3.1)."""
    if not isinstance(v, dict):
        raise FormatError("message: expected an object")
    kind = v.get("type")
    if kind not in TYPES:
        raise FormatError(f"type: unknown {kind!r}")
    mid = p_hex(v.get("id"), 32, "id")
    if "from" not in v:
        raise FormatError("from: missing")
    sender = p_agent(v["from"], "from")
    if kind == "ravenport.offer":
        reply_to = None if v.get("replyTo") is None else p_hex(v["replyTo"], 32, "replyTo")
        listing = p_listing(v.get("listing"))
        task = None if v.get("taskHash") is None else p_hex(v["taskHash"], 32, "taskHash")
        return Offer(mid, reply_to, sender, listing, p_terms(v.get("terms"), listing.kind, zero_windows_ok), task,
                     p_int(v.get("expiresAt"), "expiresAt", UINT64_MAX), p_bytes(v.get("dealSig"), "dealSig"))
    reply_to = p_hex(v.get("replyTo"), 32, "replyTo")
    if kind == "ravenport.accept":
        return Accept(mid, reply_to, sender, p_bytes(v.get("dealSig"), "dealSig"))
    if kind == "ravenport.decline":
        reason = v.get("reason")
        return Decline(mid, reply_to, sender, p_bytes(v.get("sig"), "sig"), reason if isinstance(reason, str) else None)
    return Registered(mid, reply_to, sender, p_uint_str(v.get("orderId"), "orderId"), p_hex(v.get("txHash"), 32, "txHash"))
