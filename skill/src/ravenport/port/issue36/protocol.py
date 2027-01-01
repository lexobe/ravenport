"""TEST NESP #36 only. No fallback to the legacy order layout or runtime."""

from eth_abi import decode, encode
from eth_utils import keccak

from ravenport.market.discovery import IMPL_SLOT
from ravenport.market.listings import ZERO, address, digest, hexdata, require, uint
from ravenport.port import A, U, call, raw
from ravenport.port.verify_deployment import verify_runtime

CORE = "0xbed5c6845167c6b401335751bf144ba407339516c25d42ee3046d126fe24b2ef"
BURN_SINK = "0x" + "00" * 18 + "dead"
ORDER = (
    "address address address uint8 uint48 uint48 uint256 uint48 uint48 uint48 uint48 address uint16 uint8 "
    "address uint256 uint256 uint48 uint48 uint48 uint256 uint8"
)
FIELDS = (
    "client contractor token state dueSec revSec escrow startTime readyAt disputeStart disSec recipient bps policy "
    "bondToken bondRequired bond maxDueSec maxRevSec choiceSec revision consent"
)
TERMS = "(address,address,uint48,uint48,uint48,address,uint16,address,uint256,uint48,uint48,uint8)"
REGISTRATION = "bytes32 address bool uint256"
DEADLINES = {
    1: ("startTime", "dueSec"),
    2: ("readyAt", "revSec"),
    3: ("disputeStart", "disSec"),
}
TIMEOUTS = {10: "timeoutDelivery", 11: "timeoutSettle", 12: "timeoutForfeit"}


def _reference(ref):
    return keccak(
        encode(["uint8", "bytes32", "bytes32"], [ref[0], keccak(text=ref[1]), ref[2]])
    )


def empty_proposal():
    return dict(maker=ZERO, x=0, y=0)


def terms_hash(chain, core, order_id, order, proposal=None):
    offer = empty_proposal() if proposal is None else proposal
    return digest(
        encode(
            [U, U, A, U, *ORDER.split(), A, U, U],
            [
                36,
                chain,
                core,
                order_id,
                *(order[k] for k in FIELDS.split()),
                offer["maker"],
                offer["x"],
                offer["y"],
            ],
        )
    )


def exposure_hash(chain, core, order_id, o, phase, bond_side):
    fields = (
        "client",
        "contractor",
        "token",
        "bondToken",
        "recipient",
        "bps",
        "policy",
        "consent",
    )
    terms = keccak(
        encode([A, A, A, A, A, "uint16", "uint8", "uint8"], [o[k] for k in fields])
    )
    fields = ("dueSec", "revSec", "disSec", "choiceSec", "maxDueSec", "maxRevSec")
    deadline = sum(o[k] for k in DEADLINES.get(o["state"], ()))
    times = keccak(
        encode(
            ["uint48"] * 6 + ["uint8", U], [*(o[k] for k in fields), phase, deadline]
        )
    )
    return digest(
        encode(
            [U, U, A, U, "bytes32", "bytes32", "bool", U],
            [
                36,
                chain,
                core,
                order_id,
                terms,
                times,
                bond_side,
                o["bond" if bond_side else "escrow"],
            ],
        )
    )


def commitment(p, order, buyer_registry, buyer_id, owner):
    return keccak(
        encode(
            [U, U, A, A, U, *ORDER.split(), A, U, A],
            [
                36,
                p["chainId"],
                p["proxy"],
                p["nesp"],
                p["orderId"],
                *(order[key] for key in FIELDS.split()),
                buyer_registry,
                buyer_id,
                owner,
            ],
        )
    )


def windows(p):
    due, rev, dispute = [
        uint(p[key], 48) or default
        for key, default in (("dueSec", 86400), ("revSec", 86400), ("disSec", 604800))
    ]
    cap_due, cap_rev = uint(p["maxDueSec"], 48) or due, uint(p["maxRevSec"], 48) or rev
    require(
        due <= cap_due and rev <= cap_rev, "Extension limit below the initial window"
    )
    consent = 1 | (2 if cap_due > due else 0) | (4 if cap_rev > rev else 0)
    require(
        uint(p.get("consent"), 8) == consent,
        "Explicit consent for defaults and exact extension caps required",
    )
    return dict(
        consent=consent,
        dueSec=due,
        revSec=rev,
        disSec=dispute,
        maxDueSec=cap_due,
        maxRevSec=cap_rev,
        choiceSec=rev,
    )


def initial(p):
    return dict(
        client=address(p["wallet"]),
        contractor=ZERO,
        token=hexdata(p["token"], 20),
        state=0,
        escrow=0,
        startTime=0,
        readyAt=0,
        disputeStart=0,
        recipient=address(p["recipient"]),
        bps=10,
        policy=1,
        bondToken=hexdata(p["bondToken"], 20),
        bondRequired=uint(p["bondRequired"]),
        bond=0,
        revision=1,
        **windows(p),
    )


def phase_at(order, now):
    state = order["state"]
    require(state in (0, 1, 2, 3, 4, 5, 6, 8), "Unknown NESP 36 state")
    if state not in DEADLINES:
        return state, None
    deadline = sum(order[k] for k in DEADLINES[state])
    if now < deadline:
        return state, deadline
    if state == 1:
        choice_end = deadline + order["choiceSec"]
        return (9, choice_end) if now < choice_end else (10, choice_end)
    return {2: 11, 3: 12}[state], deadline


def candidates(o, wallet, phase, proposal, paused):
    """Economic and clock eligibility, subject to exact input checks."""
    buyer = wallet == o["client"]
    seller = wallet == o["contractor"] != ZERO
    # Policy changes use the stored stage, including effective timeout phases.
    switch = (
        o["policy"] == 1 and o["state"] <= 3 and (buyer or (seller and o["state"] > 0))
    )
    actions = ["setBurn"] if switch else []
    if phase in TIMEOUTS:
        return actions + [TIMEOUTS[phase]]
    if phase == 9:
        return actions + (["pay", "lateRefund"] if buyer else [])
    if phase == 0:
        return actions + (["cancel"] if buyer or seller else [])
    if phase not in (1, 2, 3) or not (buyer or seller):
        return []
    actions.append("propose")
    if proposal["maker"] != ZERO:
        actions.append(
            "withdrawProposal" if proposal["maker"] == wallet else "acceptProposal"
        )
    if buyer:
        actions.append("pay")
        if o["bond"]:
            actions.append("releaseBond")
        if not paused:
            actions.append("increasePrice")
        if phase == 1 and o["dueSec"] < o["maxDueSec"]:
            actions.append("extendDue")
        if phase == 2:
            actions.append("raiseDispute")
    if seller:
        if o["escrow"]:
            actions.append("returnPrice")
        if not paused:
            actions.append("increaseBond")
        if phase == 1:
            actions.append("markReady")
        if phase in (1, 2) and o["revSec"] < o["maxRevSec"]:
            actions.append("extendReview")
    return actions


class Snapshot:
    """Use one block throughout and reject a changed header on readback."""

    def __init__(self, r, p, tag="latest", *, public=False):
        require(uint(p.get("version", 36)) == 36, "Wrong requested version")
        self.r, self.p = r, p
        self.chain = uint(p["chainId"])
        require(
            self.chain > 0 and int(r("eth_chainId"), 16) == self.chain, "Wrong chain"
        )
        self.core, self.proxy = address(p["nesp"]), address(p["proxy"])
        self.wallet = None if public else address(p["wallet"])
        require(self.core != self.proxy, "Core equals proxy")
        require(self.chain in (31337, 84532, 8453), "Unsupported network")
        block = r("eth_getBlockByNumber", tag, False)
        self.tag, self.hash = block["number"], hexdata(block["hash"], 32)
        require(tag == "latest" or tag == self.tag, "Wrong receipt height")
        self.now = int(block["timestamp"], 16)
        self.pin(self.core, CORE)
        require(
            self.view(self.core, "VERSION", returns=U)[0] == 36, "Wrong core version"
        )
        require(
            self.view(self.core, "BURN_SINK")[0] == BURN_SINK,
            "Unexpected burn destination",
        )

    def check(self):
        b = self.r("eth_getBlockByNumber", self.tag, False)
        require(
            b["hash"] == self.hash
            and b["number"] == self.tag
            and int(b["timestamp"], 16) == self.now,
            "Block changed, repeat the checks",
        )

    def pin(self, target, expected):
        code = raw(self.r("eth_getCode", address(target), self.tag))
        require(
            code and digest(code) == hexdata(expected, 32), "Unexpected runtime code"
        )

    def view(self, target, method, types=(), args=(), returns=A):
        result = raw(self.r("eth_call", call(target, method, types, args), self.tag))
        layout = returns.split()
        require(len(result) == 32 * len(layout), "Unexpected fixed-size response")
        return decode(layout, result)

    def market(self):
        p = self.p
        require(
            uint(p["fromBlock"]) <= int(self.tag, 16), "Route starts in a later block"
        )
        require(
            address(p["implementation"]) not in (self.proxy, self.core),
            "Invalid implementation",
        )
        verify_runtime(self.r, p, self.tag, ("proxy", "implementation"))
        require(
            self.view(self.proxy, "nesp")[0] == self.core, "Market has switched core"
        )

    def registry(self):
        p = self.p
        registry = address(p["registry"])
        self.pin(registry, p["registryHash"])
        slot = raw(self.r("eth_getStorageAt", registry, IMPL_SLOT, self.tag), 32)
        impl = decode([A], slot)[0]
        if impl != ZERO:
            require(
                impl == address(p["registryImplementation"]),
                "Unknown identity implementation",
            )
            self.pin(impl, p["registryImplementationHash"])
        else:
            require(
                not p.get("registryImplementation")
                and not p.get("registryImplementationHash"),
                "Identity implementation disappeared",
            )
        return registry

    def delegate(self):
        p = self.p
        delegate = address(p["delegate"])
        self.pin(delegate, p["delegateHash"])
        marker = raw(self.r("eth_getCode", self.wallet, self.tag))
        require(marker == b"\xef\x01\x00" + raw(delegate), "Wrong seller delegation")

    def fee(self, order_id, order=None):
        p = self.p
        recipient, bps, first = self.view(
            self.proxy,
            "feePolicy",
            [A, U],
            [self.core, order_id],
            "address uint16 uint256",
        )
        require(
            recipient == address(p["recipient"])
            and 10 == bps == uint(p["bps"], 16)
            and bps <= uint(p["maxBps"], 16) < 10000
            and first > 0,
            "Unauthorized fee or recipient",
        )
        if order_id:
            require(
                first <= order_id
                and (order["recipient"], order["bps"]) == (recipient, bps),
                "Order outside the agreed fee tier",
            )
        return recipient, bps, first

    def validator(self):
        validator = address(self.p["validator"])
        self.pin(validator, self.p["validatorHash"])
        require(
            self.view(self.core, "feeValidator")[0] == validator,
            "Unexpected fee validator",
        )

    def order(self, i):
        require(uint(i) > 0, "Invalid order ID")
        values = self.view(self.core, "getOrder", [U], [i], ORDER)
        order = dict(zip(FIELDS.split(), values, strict=True))
        require(order["client"] != ZERO, "No such order")
        require(
            order["revision"] > 0 and order["consent"] in (1, 3, 5, 7),
            "Invalid revision or consent",
        )
        require(order["policy"] in (1, 2), "Unknown forfeiture policy")
        phase, deadline = phase_at(order, self.now)
        require(
            self.view(self.core, "phaseOf", [U], [i], "uint8")[0] == phase,
            "Clock mismatch",
        )
        self.observed_hash = (
            "0x" + self.view(self.core, "termsHash", [U], [i], "bytes32")[0].hex()
        )
        maker, x, y = self.view(
            self.core, "getProposal", [U], [i], "address uint256 uint256"
        )
        self.offer = dict(maker=maker, x=x, y=y)
        require(
            (maker == ZERO and x == y == 0)
            or (
                phase in (1, 2, 3)
                and maker in (order["client"], order["contractor"])
                and maker != ZERO
                and x <= order["escrow"]
                and y <= order["bond"]
            ),
            "Invalid proposal",
        )
        # getProposal masks expired offers, while termsHash commits to the stored offer.
        self.hash_verified = (
            terms_hash(self.chain, self.core, i, order, self.offer)
            == self.observed_hash
        )
        require(
            self.hash_verified or phase in (9, 10, 11, 12), "Order snapshot mismatch"
        )
        return order, phase, deadline

    def burn(self, i, order):
        """Read both independent liabilities. The same asset can occur twice."""
        result = dict(sink=BURN_SINK)
        for key, asset, side in (
            ("price", order["token"], False),
            ("bond", order["bondToken"], True),
        ):
            pending, sent = [
                self.view(self.core, fn, [U, A, "bool"], [i, asset, side], U)[0]
                for fn in ("pendingBurn", "sentBurn")
            ]
            eligible = order["policy"] == 2 and (
                order["state"] == 5 or (side and order["state"] == 8)
            )
            require(not (pending and sent), "Burn leg both pending and delivered")
            require(eligible or not (pending or sent), "Unexpected burn balance")
            result[key] = dict(asset=asset, fromBond=side, pending=pending, sent=sent)
        return result

    def registration(self, i):
        return self.view(
            self.proxy, "registration", [A, U], [self.core, i], REGISTRATION
        )

    def allowance(self, token):
        return self.view(token, "allowance", [A, A], [self.wallet, self.core], U)[0]

    def funds(self, token, amount, *, exact=False):
        if not amount:
            return 0
        if token == ZERO:
            require(
                int(self.r("eth_getBalance", self.wallet, self.tag), 16) >= amount,
                "Insufficient native balance",
            )
            return amount
        balance = self.view(token, "balanceOf", [A], [self.wallet], U)[0]
        allowed = self.allowance(token)
        require(
            balance >= amount and (allowed == amount if exact else allowed >= amount),
            "Insufficient balance or incompatible token allowance",
        )
        return 0
