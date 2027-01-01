"""TEST #36 wire declarations. Never extend the legacy event dictionary in place."""

from eth_abi import decode, encode
from eth_utils import keccak

from ..logs import EVENTS, binary, hx

CORE_HASH = "0xbed5c6845167c6b401335751bf144ba407339516c25d42ee3046d126fe24b2ef"
SINK = "0x" + "00" * 18 + "dead"
ORDER = (
    "client:address contractor:address tokenAddr:address state:uint8 dueSec:uint48 "
    "revSec:uint48 escrow:uint256 startTime:uint48 readyAt:uint48 disputeStart:uint48 "
    "disSec:uint48 feeRecipient:address feeBps:uint16 forfeitPolicy:uint8 bondToken:address "
    "bondRequired:uint256 bond:uint256 maxDueSec:uint48 maxRevSec:uint48 choiceSec:uint48 revision:uint256 consent:uint8"
)
NAMES, TYPES = zip(*(field.split(":") for field in ORDER.split()))
PRICE = ["escrowDeposited", "sellerProceeds", "buyerRefund", "fee", "priceForfeited"]
BOND = ["bondDeposited", "bondReturned", "bondForfeited", "buyerCompensation"]
CREDITS = [PRICE[1], PRICE[2], PRICE[3], BOND[1], BOND[3]]
PROXY_EVENTS = {
    k: v
    for k, v in EVENTS.items()
    if v[0] == "proxy" and all(field != "actionHash" for field, _ in v[3])
}
CORE_EVENTS = {}


def _declare(name, indexed, fields):
    layout = [item.split(":") for item in fields.split()]
    topic = hx(keccak(text=name + "(" + ",".join(t for _, t in layout) + ")"))
    CORE_EVENTS[topic] = "core", name, indexed, layout


_declare(
    "Accepted", (0, 1), "orderId:uint256 seller:address terms:bytes32 escrow:uint256"
)
_declare(
    "AmountAdjusted",
    (0,),
    "orderId:uint256 actor:address previous:uint256 current:uint256",
)
_declare(
    "BalanceCredited",
    (0, 1),
    "orderId:uint256 to:address tokenAddr:address amount:uint256 kind:uint8",
)
_declare("BalanceWithdrawn", (0,), "to:address tokenAddr:address amount:uint256")
_declare(
    "BondDeposited",
    (0, 1),
    "orderId:uint256 seller:address asset:address amount:uint256",
)
_declare(
    "BurnPending",
    (0, 1, 2),
    "orderId:uint256 asset:address fromBond:bool amount:uint256",
)
_declare(
    "BurnDelivered",
    (0, 1, 2),
    "orderId:uint256 asset:address fromBond:bool amount:uint256",
)
_declare(
    "ClockExtended", (0,), "orderId:uint256 action:uint8 previous:uint48 current:uint48"
)
_declare("Closed", (0,), "orderId:uint256 stage:uint8 action:uint8 actor:address")
_declare("ContractorSet", (0,), "orderId:uint256 previous:address current:address")
_declare(
    "DonationWithdrawn",
    (0,),
    "tokenAddr:address to:address amount:uint256 actor:address",
)
_declare(
    "EscrowDeposited",
    (0, 1),
    "orderId:uint256 payer:address amount:uint256 total:uint256",
)
_declare(
    "Exposure",
    (0,),
    "orderId:uint256 consent:uint8 escrow:uint256 bond:uint256 policy:uint8",
)
_declare("FeeValidatorUpdated", (), "previous:address current:address")
_declare("ForfeitPolicySet", (0,), "orderId:uint256 policy:uint8")
_declare("GovernanceTransferStarted", (0, 1), "previous:address nominee:address")
_declare("GovernanceTransferred", (0, 1), "previous:address current:address")
_declare("OrderCreated", (0, 1), "orderId:uint256 client:address terms:bytes32")
_declare("PauseCancelled", (), "actor:address")
_declare("PauseExecuted", (), "state:bool actor:address")
_declare("PauseScheduled", (), "state:bool eta:uint256 actor:address")
_declare("PhaseStarted", (0,), "orderId:uint256 phase:uint8 deadline:uint256")
_declare(
    "PoolCredited",
    (0, 1),
    "orderId:uint256 tokenAddr:address amount:uint256 policy:uint8 fromBond:bool",
)
_declare("ProposalCleared", (0,), "orderId:uint256 revision:uint256 action:uint8")
_declare(
    "Proposed",
    (0, 2),
    "orderId:uint256 revision:uint256 maker:address x:uint256 y:uint256",
)
_declare("Revised", (0,), "orderId:uint256 revision:uint256 action:uint8 actor:address")
_declare("Settlement", (0,), "orderId:uint256 x:uint256 y:uint256 fee:uint256")


def require(ok, reason):
    if not ok:
        raise ValueError(reason)


def unpack(types, data):
    values = decode(types, data)
    require(encode(types, values) == data, "noncanonical ABI result")
    return values


def digest(chain, core, oid, order, offer=None):
    # Both tuples are static. Include stored offers even after their window expires.
    return hx(
        keccak(
            encode(
                [
                    "uint256",
                    "uint256",
                    "address",
                    "uint256",
                    *TYPES,
                    "address",
                    "uint256",
                    "uint256",
                ],
                [
                    36,
                    chain,
                    core,
                    oid,
                    *(order[n] for n in NAMES),
                    *(offer or ("0x" + "00" * 20, 0, 0)),
                ],
            )
        )
    )


def indexed_positions(spec):
    return tuple(range(spec)) if isinstance(spec, int) else spec


def event(log, core, timestamp):
    topics = log["topics"]
    source = CORE_EVENTS if log["address"] == core else PROXY_EVENTS
    require(topics, "missing topic")
    if topics[0] not in source:
        # Proxy initialization and ownership events do not determine the order ledger.
        require(
            source is PROXY_EVENTS
            and topics[0]
            in {
                hx(keccak(text=s))
                for s in (
                    "OwnershipTransferred(address,address)",
                    "Initialized(uint64)",
                    "EIP712DomainChanged()",
                )
            },
            "event outside TEST ABI",
        )
        return None
    _, name, n, layout = source[topics[0]]
    indices = indexed_positions(n)
    require(len(topics) == len(indices) + 1, "wrong topic count")
    names, types = zip(*layout)
    kinds = ["bytes" if typ == "string" else typ for typ in types]
    values = {
        i: unpack([kinds[i]], binary(topic, 32))[0]
        for i, topic in zip(indices, topics[1:], strict=True)
    }
    rest = [i for i in range(len(kinds)) if i not in indices]
    values.update(
        zip(rest, unpack([kinds[i] for i in rest], binary(log["data"])), strict=True)
    )
    args = {
        key: hx(values[i]) if isinstance(values[i], bytes) else values[i]
        for i, key in enumerate(names)
    }
    return {
        **{k: v for k, v in log.items() if k not in ("topics", "data")},
        "timestamp": timestamp,
        "event": name,
        "args": args,
    }


def exposure_digests(chain, core, oid, order, phase):
    """Current price and bond commitments. The original due deadline applies even in late choice."""
    terms = keccak(
        encode(
            ["address"] * 5 + ["uint16", "uint8", "uint8"],
            [
                order[key]
                for key in (
                    "client",
                    "contractor",
                    "tokenAddr",
                    "bondToken",
                    "feeRecipient",
                    "feeBps",
                    "forfeitPolicy",
                    "consent",
                )
            ],
        )
    )
    deadline = {
        1: order["startTime"] + order["dueSec"],
        2: order["readyAt"] + order["revSec"],
        3: order["disputeStart"] + order["disSec"],
    }.get(order["state"], 0)
    times = keccak(
        encode(
            ["uint48"] * 6 + ["uint8", "uint256"],
            [
                order["dueSec"],
                order["revSec"],
                order["disSec"],
                order["choiceSec"],
                order["maxDueSec"],
                order["maxRevSec"],
                phase,
                deadline,
            ],
        )
    )
    wire = [
        "uint256",
        "uint256",
        "address",
        "uint256",
        "bytes32",
        "bytes32",
        "bool",
        "uint256",
    ]
    return {
        name: hx(
            keccak(
                encode(wire, [36, chain, core, oid, terms, times, side, order[amount]])
            )
        )
        for name, side, amount in (("price", False, "escrow"), ("bond", True, "bond"))
    }
