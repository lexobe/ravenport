# SPDX-License-Identifier: MIT
"""Offline V4 arithmetic and intent checks. No defaults or operational authority."""
from dataclasses import asdict, dataclass, field
from hashlib import sha256
import json
import re

from eth_utils import keccak
import rlp


def require(value):
    if not value:
        raise ValueError("Inconsistent audit evidence")


def uint(value):
    require(type(value) is int and 0 <= value < 2**256)
    return value


def canonical(value):
    return json.dumps(
        value, sort_keys=True, separators=(",", ":"), allow_nan=False
    ).encode()


def digest(value):
    return sha256(canonical(value)).hexdigest()


def word(value):
    require(
        type(value) is str and re.fullmatch("[a-f0-9]{64}", value) and int(value, 16)
    )
    return value


def address(value):
    require(
        type(value) is str and re.fullmatch("0x[a-f0-9]{40}", value) and int(value, 16)
    )
    return bytes.fromhex(value[2:])


@dataclass(frozen=True)
class Policy:
    """External review inputs. Supplying them does not authenticate an operator."""

    chain: int
    payer: str
    builder: str
    binding: str
    payer_nonce: int
    builder_nonce: int
    payer_index: int
    builder_index: int
    program_id: str
    init_digest: str
    init_size: int
    runtime_digest: str
    runtime_size: int
    min_create_gas: int
    max_create_gas: int
    transfer_cap: int
    creation_cap: int
    reserve: int
    amount_cap: int
    tip: int
    max_price: int
    valid_seconds: int
    minimum_time_left: int
    clock_skew: int
    primary: str
    secondary: str

    def check(self):
        for name, value in asdict(self).items():
            if name not in {
                "payer",
                "builder",
                "binding",
                "program_id",
                "init_digest",
                "runtime_digest",
                "primary",
                "secondary",
            }:
                uint(value)
        require(self.chain and address(self.payer) != address(self.builder))
        require(word(self.binding) == digest([self.chain, self.payer, self.builder]))
        require(self.payer_index != self.builder_index)
        require(
            all(
                word(x)
                for x in (self.program_id, self.init_digest, self.runtime_digest)
            )
        )
        require(
            self.init_size and self.runtime_size and self.reserve and self.amount_cap
        )
        require(
            0 < self.tip <= self.max_price and self.transfer_cap and self.creation_cap
        )
        require(21000 <= self.min_create_gas <= self.max_create_gas)
        require(0 < self.minimum_time_left <= self.valid_seconds)
        require(
            self.primary != self.secondary
            and all(
                re.fullmatch("[A-Za-z][A-Za-z0-9_-]*", x)
                for x in (self.primary, self.secondary)
            )
        )

    def predicted(self):
        return (
            "0x"
            + keccak(rlp.encode([address(self.builder), self.builder_nonce]))[
                -20:
            ].hex()
        )


@dataclass(frozen=True)
class Leg:
    gas: int
    limit: int
    l1: int
    operator: int
    operator_cap: int
    pool: int
    unit_cap: int
    maximum: int
    unsigned_digest: str
    unsigned_size: int


@dataclass(frozen=True)
class Quote:
    height: int
    block_hash: str
    expires: int
    base_fee: int
    price: int
    opening: int
    shortfall: int
    creation: Leg
    transfer: Leg | None


@dataclass(frozen=True)
class Review:
    policy: Policy
    quote: Quote
    action: str

    @property
    def ref(self):
        return digest(asdict(self))

    @property
    def actor(self):
        p = self.policy
        return (
            (p.payer, p.payer_nonce)
            if self.action == "transfer"
            else (p.builder, p.builder_nonce)
        )

    @property
    def leg(self):
        return self.quote.transfer if self.action == "transfer" else self.quote.creation


def unsigned_identity(p, action, price, limit, shortfall, init):
    """Compare public input bytes. Return only a digest and a byte count."""
    require(action in ("transfer", "creation"))
    require(
        type(init) is bytes
        and len(init) == p.init_size
        and sha256(init).hexdigest() == p.init_digest
    )
    funding = action == "transfer"
    fields = [
        p.chain,
        p.payer_nonce if funding else p.builder_nonce,
        p.tip,
        price,
        limit,
        address(p.builder) if funding else b"",
        shortfall if funding else 0,
        b"" if funding else init,
        [],
    ]
    wire = bytes([2]) + rlp.encode(fields)
    return sha256(wire).hexdigest(), len(wire)


def ceilings(p, q, kind, funded):
    """V4 single-layer rounding, clipped by policy and available funded cash."""
    require(kind in {"transfer", "creation"} and (not funded or kind == "creation"))
    leg = q.transfer if kind == "transfer" else q.creation
    require(type(leg) is Leg)
    for name, value in asdict(leg).items():
        if name != "unsigned_digest":
            uint(value)
    word(leg.unsigned_digest)
    require(
        leg.gas == 21000
        if kind == "transfer"
        else p.min_create_gas <= leg.gas <= p.max_create_gas
    )
    require(
        leg.limit == (6 * leg.gas + 4) // 5
        and leg.operator <= leg.operator_cap
        and leg.l1 > 0
    )
    expected = leg.gas * (q.base_fee + p.tip) + leg.l1 + leg.operator
    cap = p.transfer_cap if kind == "transfer" else p.creation_cap
    pool = min((3 * expected + 1) // 2, cap)
    if funded:
        pool = min(pool, q.opening + q.shortfall - p.reserve)
    require(leg.pool == pool > 0)
    surcharge = 2 * leg.l1 + leg.operator_cap
    require(leg.unit_cap == (pool - surcharge) // leg.limit)
    require(leg.maximum == leg.limit * q.price + surcharge <= pool)


def review(plan, init):
    """Validate a supplied comparison. Never select accounts or manufacture a grant."""
    require(
        type(plan) is Review
        and type(plan.policy) is Policy
        and type(plan.quote) is Quote
    )
    p, q = plan.policy, plan.quote
    p.check()
    require(plan.action in ("transfer", "creation"))
    require(uint(q.height) and word(q.block_hash) and uint(q.expires))
    require(
        uint(q.base_fee) + p.tip
        <= uint(q.price)
        <= min(p.max_price, 2 * q.base_fee + p.tip)
    )
    require(0 < uint(q.shortfall) <= p.amount_cap)
    total = uint(q.opening) + q.shortfall
    funded = plan.action == "creation"
    ceilings(p, q, "creation", funded)
    if funded:
        # The original transfer is checked separately. No second transfer is implied.
        require(q.transfer is None and total >= q.creation.pool + p.reserve)
    else:
        ceilings(p, q, "transfer", False)
        require(total == q.creation.pool + p.reserve)
    for name, leg in (("creation", q.creation), ("transfer", q.transfer)):
        if leg is not None:
            require(
                unsigned_identity(p, name, q.price, leg.limit, q.shortfall, init)
                == (leg.unsigned_digest, leg.unsigned_size)
            )
    return {"ref": plan.ref, "state": "REVIEW_ONLY", "authority": False, "retry": False}


def predecessor(creation, funding, observation):
    """Compare evidence of the original finalized top-up, never a second payment."""
    require(creation.action == "creation" and funding.action == "transfer")
    require(creation.policy == funding.policy and observation["ref"] == funding.ref)
    q = creation.quote
    require(
        q.opening == funding.quote.opening and q.shortfall == funding.quote.shortfall
    )
    require(
        observation["state"] == "confirmed" and observation["finality"] == "finalized"
    )
    require(
        word(observation["tx"])
        and funding.quote.height < uint(observation["height"]) <= q.height
    )
    require(uint(observation["target_after"]) == q.opening + q.shortfall)


@dataclass
class Journal:
    """In-memory comparison of the request, intent and payer-slot constraints."""

    requests: set = field(default_factory=set)
    slots: set = field(default_factory=set)
    references: dict = field(default_factory=dict)

    def reserve(self, plan):
        p = plan.policy
        key = (p.chain, plan.action)
        slot = (p.chain, *plan.actor)
        require(
            key not in self.requests
            and slot not in self.slots
            and plan.ref not in self.references
        )
        self.requests.add(key)
        self.slots.add(slot)
        self.references[plan.ref] = None

    def remember(self, ref, tx):
        require(
            self.references[ref] is None and word(tx) not in self.references.values()
        )
        self.references[ref] = tx

    def status(self, ref):
        return {
            "hash": self.references.get(ref),
            "state": "unknown",
            "retry": False,
            "authority": False,
        }


def sign(*args, **kwargs):
    raise PermissionError("Source review only")


def submit(*args, **kwargs):
    raise PermissionError("Source review only")
