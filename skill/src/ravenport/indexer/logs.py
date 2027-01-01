"""Decode only the listed deployments and event layouts. Keep URI bytes lossless."""

import re
from collections import defaultdict

from eth_abi import decode
from eth_abi.exceptions import DecodingError
from eth_utils import keccak

ZERO = "0x" + "00" * 20


def hx(value):
    return "0x" + value.hex()


def binary(value, length=None):
    if not isinstance(value, str) or not re.fullmatch(r"0x(?:[0-9a-fA-F]{2})*", value):
        raise ValueError("expected hex bytes")
    raw = bytes.fromhex(value[2:])
    if length is not None and len(raw) != length:
        raise ValueError("wrong byte length")
    return raw


def address(value):
    return hx(binary(value, 20))


def number(value):
    if isinstance(value, str):
        value = int(value, 16 if value.startswith("0x") else 10)
    if type(value) is not int or value < 0:
        raise ValueError("expected unsigned integer")
    return value


def block_pins(*sources):
    """Normalize integer and JSON keys, rejecting conflicting aliases in either order."""
    pins = {}
    for source in sources:
        if not isinstance(source, dict):
            raise ValueError("invalid canonical map")
        for key, raw in source.items():
            height, block = number(key), hx(binary(raw, 32))
            if pins.setdefault(height, block) != block:
                raise ValueError(f"canonical block conflict at {height}")
    return pins


# All indexed fields precede unindexed fields for these events. Identity Transfer
# is the ERC-721 layout. NESP is the frozen #25 ABI, not the earlier settlement ABI.
EVENTS = {}


def event(source, name, indexed, layout):
    fields = [field.split(":") for field in layout.split()]
    signature = name + "(" + ",".join(kind for _, kind in fields) + ")"
    topic = hx(keccak(text=signature))
    EVENTS[topic] = source, name, indexed, fields


event("registry", "Transfer", 3, "from:address to:address agentId:uint256")
event(
    "lock",
    "CallExecuted",
    2,
    "id:bytes32 index:uint256 target:address value:uint256 data:bytes",
)
event("proxy", "Upgraded", 1, "implementation:address")
event(
    "proxy",
    "OrderRegistered",
    3,
    "orderId:uint256 nesp:address client:address listingKind:uint8 listingUri:string listingHash:bytes32",
)
event(
    "proxy",
    "AgentBound",
    3,
    "orderId:uint256 identityRegistry:address agentId:uint256 nesp:address role:uint8 agentOwner:address wallet:address",
)
event(
    "proxy", "AuthRevoked", 2, "identityRegistry:address agentId:uint256 nonce:bytes32"
)
event(
    "proxy",
    "Published",
    3,
    "identityRegistry:address agentId:uint256 contentHash:bytes32",
)
event(
    "proxy",
    "EvidenceRecorded",
    3,
    "nesp:address orderId:uint256 actor:address actionHash:bytes32 evidenceHash:bytes32",
)
event(
    "proxy",
    "EvidenceRecorded",
    3,
    "nesp:address orderId:uint256 actor:address content:string contentHash:bytes32",
)
event(
    "proxy",
    "PublicationNote",
    3,
    "identityRegistry:address agentId:uint256 profileHash:bytes32 content:string contentHash:bytes32",
)
event(
    "proxy",
    "FeePolicySet",
    3,
    "nesp:address firstOrderId:uint256 recipient:address bps:uint16",
)
event("proxy", "FeePolicyClosed", 1, "nesp:address endExclusive:uint256")
event(
    "nesp",
    "OrderCreated",
    3,
    "orderId:uint256 client:address contractor:address tokenAddr:address dueSec:uint48 revSec:uint48 disSec:uint48 feeRecipient:address feeBps:uint16",
)
event(
    "nesp",
    "ContractorSet",
    3,
    "orderId:uint256 previousContractor:address newContractor:address",
)
event("nesp", "ForfeitPolicySet", 1, "orderId:uint256 policy:uint8")
event(
    "nesp",
    "EscrowDeposited",
    2,
    "orderId:uint256 from:address amount:uint256 newEscrow:uint256 via:address",
)
event("nesp", "Accepted", 1, "orderId:uint256 escrow:uint256")
event(
    "nesp",
    "DueExtended",
    1,
    "orderId:uint256 oldDueSec:uint48 newDueSec:uint48 actor:address",
)
event(
    "nesp",
    "ReviewExtended",
    1,
    "orderId:uint256 oldRevSec:uint48 newRevSec:uint48 actor:address",
)
event("nesp", "ReadyMarked", 1, "orderId:uint256 readyAt:uint48")
event("nesp", "DisputeRaised", 2, "orderId:uint256 by:address")
event(
    "nesp",
    "AmountAdjusted",
    2,
    "orderId:uint256 actor:address previousAmount:uint256 newAmount:uint256",
)
event(
    "nesp",
    "BalanceCredited",
    2,
    "orderId:uint256 to:address tokenAddr:address amount:uint256 kind:uint8",
)
event(
    "nesp",
    "Settled",
    1,
    "orderId:uint256 amountToSeller:uint256 escrow:uint256 actor:uint8",
)
event(
    "nesp",
    "Cancelled",
    1,
    "orderId:uint256 cancelledBy:address previousState:uint8 refund:uint256 viaDecrease:bool",
)
event("nesp", "Forfeited", 1, "orderId:uint256 tokenAddr:address amount:uint256")
event("nesp", "BalanceWithdrawn", 1, "to:address tokenAddr:address amount:uint256")
event(
    "nesp",
    "DonationWithdrawn",
    1,
    "tokenAddr:address to:address amount:uint256 actor:address",
)


def decode_log(log, sources, chain):
    topics = log["topics"]
    if not isinstance(topics, list) or not topics:
        raise ValueError("missing topics")
    topic = hx(binary(topics[0], 32))
    if topic not in EVENTS:
        return None
    source, name, n, fields = EVENTS[topic]
    emitter = address(log["address"])
    if emitter not in sources[source]:
        raise ValueError("untrusted emitter")
    if len(topics) != n + 1:
        raise ValueError("topic count")
    kinds = ["bytes" if kind == "string" else kind for _, kind in fields]
    values = [
        decode([kind], binary(word, 32))[0] for kind, word in zip(kinds, topics[1:])
    ]
    data = binary(log["data"])
    values.extend(decode(kinds[n:], data, strict=True))
    args = {
        key: hx(v) if isinstance(v, bytes) else v for (key, _), v in zip(fields, values)
    }
    if "content" in args:
        # Solidity strings can contain arbitrary bytes. Do not replace invalid sequences.
        args["contentBytes"] = args["content"]
        try:
            args["content"] = binary(args["contentBytes"]).decode("utf-8")
        except UnicodeDecodeError:
            args["content"] = None
    if (
        args.get("role", 0) > 1
        or args.get("listingKind", 0) > 1
        or args.get("identityRegistry") == ZERO
    ):
        raise ValueError("invalid role, kind or registry")
    if number(log.get("chainId", chain)) != chain:
        raise ValueError("wrong chain")
    return dict(
        event=name,
        address=emitter,
        blockNumber=number(log["blockNumber"]),
        blockHash=hx(binary(log["blockHash"], 32)),
        logIndex=number(log["logIndex"]),
        transactionHash=hx(binary(log["transactionHash"], 32)),
        args=args,
        timestamp=number(log["blockTimestamp"]) if "blockTimestamp" in log else None,
    )


def canonical_events(payload, proxies, diagnostics):
    start, end = number(payload["fromBlock"]), number(payload["toBlock"])
    chain = number(payload["chainId"])
    sources = {
        "registry": set(map(address, payload["registries"])),
        "proxy": set(proxies),
        "nesp": set(map(address, payload["nesps"])),
        "lock": {p["timelock"] for p in proxies.values()},
    }
    canonical = block_pins(payload.get("canonical", {}))
    trusted = set().union(*sources.values())
    damaged = False
    blocks = defaultdict(set)
    positions, conflicts = {}, set()
    for raw in payload["logs"]:
        try:
            if raw.get("removed") is True:
                continue
            height = number(raw["blockNumber"])
            if not start <= height <= end:
                continue
            block = hx(binary(raw["blockHash"], 32))
            if block != canonical.get(height, block):
                continue
            decoded = decode_log(raw, sources, chain)
            if decoded is None:
                continue
            blocks[height].add(block)
            key = height, decoded["logIndex"]
            if positions.setdefault(key, decoded) != decoded:
                conflicts.add(key)
        except (
            DecodingError,
            ValueError,
            TypeError,
            KeyError,
            OverflowError,
            AttributeError,
        ) as exc:
            diagnostics.append(f"invalid log: {exc}")
            # A corrupt topic can hide a change of contractor, owner, implementation or route.
            # Do not use an undecodable order id to narrow the damage.
            try:
                if address(raw["address"]) in trusted:
                    damaged = True
            except (TypeError, KeyError, ValueError):
                damaged = True
    for height, hashes in sorted(blocks.items()):
        if len(hashes) > 1:
            raise ValueError(f"ambiguous fork at {height}, provide canonical hash")
    for key in sorted(conflicts):
        raise ValueError(f"conflicting logs at {key}")
    return [positions[k] for k in sorted(positions)], damaged


def annotate(events, proxies, diagnostics):
    """First match each timelock execution, then annotate from Upgraded itself."""
    upgrades = {}
    pending = defaultdict(list)
    initial = set()
    for i, e in enumerate(events):
        tx = e["blockHash"], e["transactionHash"]
        emitter, args = e["address"], e["args"]
        if e["event"] == "Upgraded":
            p = proxies[emitter]
            if (
                emitter not in initial
                and e["blockNumber"] == p["fromBlock"]
                and p.get("deploymentTx", tx[1]).lower() == tx[1]
            ):
                initial.add(emitter)
                upgrades[i] = args["implementation"]
            else:
                pending[tx, p["timelock"]].append(i)
        elif e["event"] == "CallExecuted":
            window = pending.pop((tx, emitter), ())
            data = binary(args["data"])
            if (
                len(data) < 36
                or data[:4] != bytes.fromhex("4f1ef286")
                or any(data[4:16])
            ):
                continue
            implementation = hx(data[16:36])
            for j in window:
                if (
                    events[j]["address"] == args["target"]
                    and events[j]["args"]["implementation"] == implementation
                ):
                    upgrades[j] = implementation
                    break

    active = {}
    for i, e in enumerate(events):
        a = e["address"]
        if a not in proxies:
            continue
        p = proxies[a]
        if i in upgrades:
            active[a] = upgrades[i]
        e["implementation"] = active.get(a)
        if e["event"] == "Upgraded":
            e["matched"] = i in upgrades
        if (
            not p["fromBlock"] <= e["blockNumber"] <= p["toBlock"]
            or active.get(a) not in p["implementations"]
            or e["args"].get("nesp") is not None
            and e["args"]["nesp"] not in p["nesps"]
        ):
            e["excluded"] = "outside trusted route"
            diagnostics.append(f"untrusted route at {e['blockNumber']}/{e['logIndex']}")
        elif e["event"] in ("EvidenceRecorded", "PublicationNote"):
            has_notes = active[a] in p.get("noteImplementations", ())
            if has_notes != ("content" in e["args"]):
                e["excluded"] = "wrong note ABI for implementation"
                diagnostics.append(
                    f"wrong note ABI at {e['blockNumber']}/{e['logIndex']}"
                )
