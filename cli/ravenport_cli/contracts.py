"""The interfaces the CLI calls and the values it reads from them.

Ravenport follows src/Ravenport.sol. NESP is limited to the public ABI agreed on lexobe/nesp#9: createOrder,
createAndDeposit, acceptOrder, getOrder and the events OrderCreated, EscrowDeposited, ForfeitPolicySet, Accepted.
"""

from dataclasses import dataclass

from eth_abi import encode
from eth_keys import keys

from .chain import ZERO_ADDR, Event, Fn, address, hexbytes, keccak

STATES = ("Initialized", "Executing", "Reviewing", "Disputing", "Settled", "Forfeited", "Cancelled")
INITIALIZED, EXECUTING, REVIEWING, DISPUTING, SETTLED, FORFEITED, CANCELLED = range(7)
ROLE_CLIENT, ROLE_CONTRACTOR = 0, 1
KINDS = ("service", "demand")
ZERO32 = bytes(32)

_ORDER = "(address,address,address,uint8,uint48,uint48,uint256,uint48,uint48,uint48,uint48,address,uint16,uint8)"
_CREATE = "address,address,uint48,uint48,uint48,address,uint16,uint8"
_SLOT = "(address,uint256,bytes32,bytes)"
_LISTING = "(uint8,string,bytes32)"
_BINDING = "(uint8,address,uint256,address,uint256,address,uint8,string,bytes32,bytes32)"

CREATE_ORDER = Fn(f"createOrder({_CREATE})", ["uint256"])
CREATE_AND_DEPOSIT = Fn(f"createAndDeposit({_CREATE},uint256)", ["uint256"])
ACCEPT_ORDER = Fn("acceptOrder(uint256)")
GET_ORDER = Fn("getOrder(uint256)", [_ORDER])
ORDER_CREATED = Event("OrderCreated", [
    ("orderId", "uint256", True), ("client", "address", True), ("contractor", "address", True),
    ("tokenAddr", "address", False), ("dueSec", "uint48", False), ("revSec", "uint48", False),
    ("disSec", "uint48", False), ("feeRecipient", "address", False), ("feeBps", "uint16", False)])
ACCEPTED = Event("Accepted", [("orderId", "uint256", True), ("escrow", "uint256", False)])

REGISTER_ORDER = Fn(f"registerOrder(address,uint256,{_SLOT},{_LISTING})")
BIND_CONTRACTOR = Fn(f"bindContractor(address,uint256,{_SLOT},{_LISTING})")
REGISTRATION = Fn("registration(address,uint256)", ["(bytes32,address,bool,uint256)"])
RAVENPORT_NESP = Fn("nesp()", ["address"])
BINDING_DIGEST = Fn(f"bindingDigest({_BINDING})", ["bytes32"])
ORDER_REGISTERED = Event("OrderRegistered", [
    ("orderId", "uint256", True), ("nesp", "address", True), ("client", "address", True),
    ("listingKind", "uint8", False), ("listingUri", "string", False), ("listingHash", "bytes32", False)])
AGENT_BOUND = Event("AgentBound", [
    ("orderId", "uint256", True), ("identityRegistry", "address", True), ("agentId", "uint256", True),
    ("nesp", "address", False), ("role", "uint8", False), ("agentOwner", "address", False),
    ("wallet", "address", False)])
RAVENPORT_ERRORS = {keccak(f"{n}()".encode())[:4]: n for n in (
    "ErrBadListingKind", "ErrUnsupportedNesp", "ErrNotClient", "ErrNotContractor", "ErrNotInitialized",
    "ErrFeeNotZero", "ErrAlreadyRegistered", "ErrNotRegistered", "ErrListingMismatch", "ErrAlreadyBound",
    "ErrListingOwnerMissing", "ErrNoAgent", "ErrSameAgent", "ErrBadAuth", "ErrNonceUsed", "ErrNotAgentOwner")}

APPROVE = Fn("approve(address,uint256)", ["bool"])
ALLOWANCE = Fn("allowance(address,address)", ["uint256"])
OWNER_OF = Fn("ownerOf(uint256)", ["address"])


@dataclass(frozen=True)
class OrderKey:
    chain_id: int
    nesp: str
    order_id: int

    def __str__(self) -> str:
        return f"chain {self.chain_id}, NESP {self.nesp}, order {self.order_id}"


@dataclass(frozen=True)
class Order:
    client: str
    contractor: str
    token: str
    state: int
    due_sec: int
    rev_sec: int
    escrow: int
    start_time: int
    ready_at: int
    dispute_start: int
    dis_sec: int
    fee_recipient: str
    fee_bps: int
    forfeit_policy: int

    @classmethod
    def decode(cls, t: tuple) -> "Order":
        return cls(*(v.lower() if isinstance(v, str) else v for v in t))

    @property
    def exists(self) -> bool:
        return self.client != ZERO_ADDR


@dataclass(frozen=True)
class Listing:
    kind: int
    uri: str
    content_hash: bytes

    def digest(self) -> bytes:
        return keccak(encode(["uint8", "bytes32", "bytes32"], [self.kind, keccak(self.uri.encode()), self.content_hash]))

    def abi(self) -> tuple:
        return (self.kind, self.uri, self.content_hash)

    def __str__(self) -> str:
        return f"{KINDS[self.kind]} {self.uri!r} 0x{self.content_hash.hex()}"


@dataclass(frozen=True)
class Agent:
    registry: str
    agent_id: int

    @classmethod
    def parse(cls, text: str) -> "Agent":
        """REGISTRY:ID, the form every command takes."""
        registry, _, agent_id = text.partition(":")
        return cls(address(registry), int(agent_id, 0))

    def __str__(self) -> str:
        return f"{self.registry}:{self.agent_id}"


@dataclass(frozen=True)
class Registration:
    listing_digest: bytes
    client_registry: str
    contractor_bound: bool
    client_agent_id: int

    @classmethod
    def decode(cls, t: tuple) -> "Registration":
        return cls(t[0], t[1].lower(), t[2], t[3])

    @property
    def registered(self) -> bool:
        return self.listing_digest != ZERO32

    @property
    def client_agent(self) -> Agent | None:
        return Agent(self.client_registry, self.client_agent_id) if self.client_registry != ZERO_ADDR else None


@dataclass(frozen=True)
class Slot:
    """Ravenport's AgentSlot. An empty signature means the calling wallet owns the agent."""
    agent: Agent
    nonce: bytes = ZERO32
    signature: bytes = b""

    def abi(self) -> tuple:
        return (self.agent.registry, self.agent.agent_id, self.nonce, self.signature)


NO_SLOT = (ZERO_ADDR, 0, ZERO32, b"")
_BINDING_TYPEHASH = keccak(
    b"AgentBinding(uint8 role,address identityRegistry,uint256 agentId,address nesp,uint256 orderId,address wallet,"
    b"uint8 listingKind,string listingUri,bytes32 listingHash,bytes32 nonce)")
_DOMAIN_TYPEHASH = keccak(b"EIP712Domain(string name,string version,uint256 chainId,address verifyingContract)")


def binding_digest(ravenport: str, role: int, agent: Agent, key: OrderKey, wallet: str, listing: Listing,
                   nonce: bytes) -> bytes:
    """The EIP-712 digest of AgentBinding under domain ("Ravenport", "2", chainId, proxy)."""
    domain = keccak(encode(["bytes32", "bytes32", "bytes32", "uint256", "address"], [
        _DOMAIN_TYPEHASH, keccak(b"Ravenport"), keccak(b"2"), key.chain_id, ravenport]))
    struct = keccak(encode(
        ["bytes32", "uint8", "address", "uint256", "address", "uint256", "address", "uint8", "bytes32", "bytes32",
         "bytes32"],
        [_BINDING_TYPEHASH, role, agent.registry, agent.agent_id, key.nesp, key.order_id, wallet, listing.kind,
         keccak(listing.uri.encode()), listing.content_hash, nonce]))
    return keccak(b"\x19\x01" + domain + struct)


def binding_tuple(role: int, agent: Agent, key: OrderKey, wallet: str, listing: Listing, nonce: bytes) -> tuple:
    return (role, agent.registry, agent.agent_id, key.nesp, key.order_id, wallet, *listing.abi(), nonce)


def sign_digest(digest: bytes, key: str) -> bytes:
    """65-byte r||s||v with v in {27, 28}; eth_keys returns the low-s form."""
    sig = keys.PrivateKey(hexbytes(key)).sign_msg_hash(digest)
    return sig.r.to_bytes(32, "big") + sig.s.to_bytes(32, "big") + bytes([sig.v + 27])
