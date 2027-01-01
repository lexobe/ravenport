"""Replay a single explicitly selected TEST order, including combined calls."""

from collections import deque

from eth_abi import encode
from eth_utils import keccak

from ..logs import ZERO, binary, hx
from .abi import PRICE, BOND, CREDITS, SINK, digest, exposure_digests, require

ACTIONS = {
    0: "depositEscrow",
    1: "setContractor",
    2: "setBurn",
    3: "acceptOrder",
    4: "extendDue",
    5: "extendReview",
    6: "markReady",
    7: "raiseDispute",
    8: "increasePrice",
    9: "returnPrice",
    11: "cancelOrder",
    12: "settle",
    14: "timeoutSettle",
    15: "timeoutForfeit",
    16: "releaseBond",
    18: "timeoutDelivery",
    20: "increaseBond",
    21: "propose",
    22: "acceptProposal",
    23: "withdrawProposal",
    24: "lateRefund",
}
LIMIT = 2**256 - 1


def permissions(o, phase, offer, paused):
    """Eligible action classes for matching terms and feasible deltas. No wallet or gas assumptions."""
    buyer, seller, anyone = [], [], []
    e, q = o["escrow"], o["bond"]
    if phase == 0:
        buyer += [1, 11]
        if not paused and e < LIMIT:
            anyone.append(0)
        if o["contractor"] != ZERO:
            seller.append(11)
            if not paused or not o["bondRequired"]:
                seller.append(3)
    elif phase in (1, 2, 3):
        buyer += [12, 21]
        seller += [21]
        if phase == 1:
            seller.append(6)
            if o["dueSec"] < o["maxDueSec"]:
                buyer.append(4)
        if phase == 2:
            buyer.append(7)
        if phase <= 2 and o["revSec"] < o["maxRevSec"]:
            seller.append(5)
        if not paused and e < LIMIT:
            buyer.append(8)
        if not paused and q < LIMIT:
            seller.append(20)
        if e:
            seller.append(9)
        if q:
            buyer.append(16)
        if offer:
            maker, other = (
                (buyer, seller) if offer[0] == o["client"] else (seller, buyer)
            )
            maker.append(23)
            other.append(22)
    elif phase == 9:
        buyer += [12, 24]
    elif phase in (10, 11, 12):
        anyone.append({10: 18, 11: 14, 12: 15}[phase])
    # The order stays open during late choice and due-but-unexecuted exits.
    if o["forfeitPolicy"] == 1 and phase in (0, 1, 2, 3, 9, 10, 11, 12):
        buyer.append(2)
        if phase != 0:
            seller.append(2)
    return {"buyer": buyer, "seller": seller, "anyone": anyone}


def clock(o, now):
    state = o["state"]
    deadline = {
        1: o["startTime"] + o["dueSec"],
        2: o["readyAt"] + o["revSec"],
        3: o["disputeStart"] + o["disSec"],
    }.get(state)
    if deadline is None or now < deadline:
        return state, deadline
    if state == 1:
        expiry = deadline + o["choiceSec"]
        return (9 if now < expiry else 10), expiry
    return {2: 11, 3: 12}[state], deadline


def original(final, events):
    # The initial constructor hash does not contain a combined call's deposit.
    o = dict(
        final,
        state=0,
        escrow=0,
        bond=0,
        startTime=0,
        readyAt=0,
        disputeStart=0,
        revision=1,
        forfeitPolicy=1,
    )
    for e in reversed(events):
        a = e["args"]
        if e["event"] == "ClockExtended":
            o["dueSec" if a["action"] == 4 else "revSec"] = a["previous"]
        if e["event"] == "ContractorSet":
            o["contractor"] = a["previous"]
    require(
        o["choiceSec"] == o["revSec"]
        and 0 < o["dueSec"] <= o["maxDueSec"]
        and 0 < o["revSec"] <= o["maxRevSec"]
        and o["disSec"] > 0,
        "initial clock mismatch",
    )
    consent = (
        1
        | (2 if o["dueSec"] < o["maxDueSec"] else 0)
        | (4 if o["revSec"] < o["maxRevSec"] else 0)
    )
    require(
        o["client"] != ZERO
        and o["client"] != o["contractor"]
        and o["consent"] == consent,
        "initial terms",
    )
    return o


def _binding(o, a, role):
    wallet = o["contractor" if role else "client"]
    require(
        a["role"] == role
        and a["wallet"] == wallet
        and ZERO not in (a["agentOwner"], a["identityRegistry"], wallet),
        "invalid binding",
    )
    return a["identityRegistry"], a["agentId"]


def _registration(a):
    require(a["listingKind"] in (0, 1), "listing kind")
    return hx(
        keccak(
            encode(
                ["uint8", "bytes32", "bytes32"],
                [
                    a["listingKind"],
                    keccak(binary(a["listingUri"])),
                    binary(a["listingHash"], 32),
                ],
            )
        )
    )


def replay(scope, oid, observed, events, now, *, paused=False):
    """Reconstruct hashes, clocks and both funds independently of getOrder's mutable balances."""
    core, chain = scope["core"], scope["chainId"]
    final = observed["order"]
    require(
        final["feeRecipient"] == scope["recipient"] and 0 < final["feeBps"] < 10000,
        "outside TEST fee policy",
    )
    require(
        observed["policy"][:2] == (scope["recipient"], final["feeBps"])
        and 0 < observed["policy"][2] <= oid,
        "proxy fee policy mismatch",
    )
    o = original(final, events)
    require(events, "missing history")
    last = 0
    for item in events:
        require(
            type(item["timestamp"]) is int and last <= item["timestamp"] <= now,
            "event clock",
        )
        last = item["timestamp"]
    queue = deque(events)
    legs = [
        dict(
            chainId=chain,
            core=core,
            orderId=oid,
            asset=asset,
            fromBond=bool(i),
            forfeited=0,
            donated=0,
            pendingBurn=0,
            sentBurn=0,
            attempts=[],
        )
        for i, asset in enumerate((final["tokenAddr"], final["bondToken"]))
    ]
    switches = []
    price = dict.fromkeys(PRICE, 0)
    bond = dict.fromkeys(BOND, 0)
    listing = seller_tx = acceptance = closure = None
    buyer = seller = bound_wallet = None
    offer = settlement = None

    def peek():
        return queue[0]["event"] if queue else None

    def take(name, **expected):
        require(
            peek() == name and queue[0]["transactionHash"] == tx,
            f"missing {name} in transaction",
        )
        args = queue.popleft()["args"]
        require(args["orderId"] == oid, "wrong event order")
        require(all(args[k] == v for k, v in expected.items()), f"{name} mismatch")
        return args

    def credit(kind, amount):
        if amount:
            who = (
                o["contractor"],
                o["client"],
                o["feeRecipient"],
                o["contractor"],
                o["client"],
            )[kind]
            take(
                "BalanceCredited",
                to=who,
                kind=kind,
                amount=amount,
                tokenAddr=o["bondToken" if kind >= 3 else "tokenAddr"],
            )
            (bond if kind >= 3 else price)[CREDITS[kind]] += amount

    def position():
        item = queue[0]
        return {
            k: item[k]
            for k in (
                "event",
                "blockNumber",
                "blockHash",
                "transactionIndex",
                "transactionHash",
                "logIndex",
                "timestamp",
            )
        }

    def burn(is_bond, amount, retry):
        leg = legs[int(is_bond)]
        name = peek()
        require(
            name in ("BurnPending", "BurnDelivered") and o["forfeitPolicy"] == 2,
            "burn outside policy",
        )
        require(
            amount > 0
            and leg["pendingBurn"] == (amount if retry else 0)
            and leg["sentBurn"] == 0
            and leg["forfeited"] == amount,
            "no matching burn obligation",
        )
        leg["attempts"].append(dict(position(), amount=amount, retry=retry))
        take(name, fromBond=is_bond, amount=amount, asset=leg["asset"])
        if name == "BurnPending":
            leg["pendingBurn"] = amount
        else:
            leg.update(pendingBurn=0, sentBurn=amount)

    def pool(is_bond, amount):
        if amount:
            leg = legs[int(is_bond)]
            leg["forfeited"] = amount
            if o["forfeitPolicy"] == 2:
                burn(is_bond, amount, False)
            else:
                require(peek() == "PoolCredited", "donation missing")
                leg["attempts"].append(dict(position(), amount=amount, retry=False))
                take(
                    "PoolCredited",
                    fromBond=is_bond,
                    amount=amount,
                    policy=1,
                    tokenAddr=leg["asset"],
                )
                leg["donated"] = amount
            if is_bond:
                bond["bondForfeited"] += amount
            else:
                price["priceForfeited"] += amount

    require(queue, "missing history")
    tx = queue[0]["transactionHash"]
    take("OrderCreated", client=o["client"], terms=digest(chain, core, oid, o))
    take("ForfeitPolicySet", policy=1)
    while queue:
        name = peek()
        tx = queue[0]["transactionHash"]
        ts = queue[0]["timestamp"]
        phase, deadline = clock(o, ts)
        e, q = o["escrow"], o["bond"]
        if name in ("BurnPending", "BurnDelivered"):
            require(
                closure is not None and o["state"] in (5, 8), "retry before closure"
            )
            is_bond = queue[0]["args"]["fromBond"]
            burn(is_bond, legs[int(is_bond)]["pendingBurn"], True)
        elif name == "OrderRegistered":
            require(
                phase == 0 and listing is None, "registration outside initial stage"
            )
            listing = take(name, client=o["client"], nesp=core)
            if peek() == "AgentBound" and queue[0]["args"]["role"] == 0:
                buyer = _binding(o, take("AgentBound", nesp=core), 0)
            require(listing["listingKind"] == 0 or buyer, "missing demand owner")
        elif name == "AgentBound":
            require(
                phase == 0 and listing and seller is None, "unexpected seller binding"
            )
            seller = _binding(o, take(name, nesp=core), 1)
            require(seller != buyer, "same identity")
            seller_tx = tx
            bound_wallet = o["contractor"]
        elif name == "EvidenceRecorded":
            require(
                listing
                and take(name, nesp=core)["actor"] in (o["client"], o["contractor"]),
                "unrelated evidence",
            )
        else:
            # Each successful order mutation has exactly one Revised. Funding and
            # offer invalidation precede it, resulting credits and clocks follow it.
            deposit = (
                take(name) if name in ("EscrowDeposited", "BondDeposited") else None
            )
            adjusted = (
                take("AmountAdjusted", previous=e)
                if peek() == "AmountAdjusted"
                else None
            )
            cleared = take("ProposalCleared", revision=o["revision"]) if offer else None
            rev = take("Revised", revision=o["revision"] + 1)
            action, actor = rev["action"], rev["actor"]
            require(actor != ZERO, "zero actor")
            role = (
                "buyer"
                if actor == o["client"]
                else "seller" if actor == o["contractor"] else "other"
            )
            # read() separately validates the pause state at each event, including before creation.
            allowed = permissions(o, phase, offer, False)
            require(
                action in allowed["anyone"] or action in allowed.get(role, []),
                "action outside rights",
            )
            require(
                cleared is None or cleared["action"] == action, "wrong invalidation"
            )
            needs_bond = action == 20 or (action == 3 and o["bondRequired"] > 0)
            needs_price = action in (0, 8)
            require(
                (name == "BondDeposited") == needs_bond
                and (name == "EscrowDeposited") == needs_price
                and (adjusted is not None) == (action in (8, 9)),
                "transition prefix",
            )
            commitment = (
                digest(chain, core, oid, o, offer) if action in (2, 3) else None
            )
            previous_offer, offer = offer, None
            o["revision"] = rev["revision"]
            if needs_price:
                delta = deposit["amount"]
                require(
                    deposit["payer"] == actor
                    and delta > 0
                    and deposit["total"] == e + delta <= LIMIT,
                    "price deposit",
                )
                price["escrowDeposited"] += delta
                o["escrow"] += delta
            if needs_bond:
                delta = deposit["amount"]
                require(
                    deposit["seller"] == actor
                    and deposit["asset"] == o["bondToken"]
                    and delta > 0
                    and q + delta <= LIMIT
                    and (action != 3 or delta == o["bondRequired"]),
                    "bond deposit",
                )
                bond["bondDeposited"] += delta
                o["bond"] += delta
            if adjusted:
                require(adjusted["actor"] == actor, "wrong adjustment actor")
                if action == 8:
                    require(adjusted["current"] == o["escrow"], "increase mismatch")
                else:
                    require(adjusted["current"] < e, "invalid price return")
                    o["escrow"] = adjusted["current"]
                    credit(1, e - o["escrow"])
            if action == 16:
                require(peek() == "BalanceCredited", "missing release")
                amount = queue[0]["args"]["amount"]
                require(0 < amount <= q, "invalid release")
                credit(3, amount)
                o["bond"] -= amount
            if action == 1:
                who = take("ContractorSet", previous=o["contractor"])["current"]
                require(who != o["client"], "self assignment")
                o["contractor"] = who
            if action == 2:
                require(o["forfeitPolicy"] == 1, "repeat policy change")
                require(peek() == "ForfeitPolicySet", "missing policy")
                updated = dict(o, forfeitPolicy=2)
                switches.append(
                    dict(
                        position(),
                        actor=actor,
                        revision=o["revision"],
                        invalidated=previous_offer is not None,
                        phase=phase,
                        previousPolicy=1,
                        newPolicy=2,
                        beforeTermsHash=commitment,
                        afterTermsHash=digest(chain, core, oid, updated),
                        beforeExposure=exposure_digests(chain, core, oid, o, phase),
                        afterExposure=exposure_digests(
                            chain, core, oid, updated, phase
                        ),
                    )
                )
                take("ForfeitPolicySet", policy=2)
                o["forfeitPolicy"] = 2
            if action in (3, 6, 7):
                state, key, duration = {
                    3: (1, "startTime", "dueSec"),
                    6: (2, "readyAt", "revSec"),
                    7: (3, "disputeStart", "disSec"),
                }[action]
                require(ts < 2**48, "clock overflow")
                o["state"], o[key] = state, ts
                take("PhaseStarted", phase=state, deadline=ts + o[duration])
            if action in (3, 8, 20):
                take(
                    "Exposure",
                    consent=o["consent"],
                    escrow=o["escrow"],
                    bond=o["bond"],
                    policy=o["forfeitPolicy"],
                )
            if action == 3:
                require(
                    bound_wallet is None or bound_wallet == actor,
                    "seller changed after binding",
                )
                take("Accepted", seller=actor, terms=commitment, escrow=e)
                acceptance = tx
            if action in (4, 5):
                key, cap = (
                    ("dueSec", "maxDueSec") if action == 4 else ("revSec", "maxRevSec")
                )
                new = take("ClockExtended", action=action, previous=o[key])["current"]
                require(o[key] < new <= o[cap], "extension bounds")
                o[key] = new
            if action == 21:
                a = take("Proposed", revision=o["revision"], maker=actor)
                require(a["x"] <= e and a["y"] <= q, "proposal bounds")
                offer = (actor, a["x"], a["y"])
            if action in (11, 12, 14, 15, 18, 22, 24):
                if action in (12, 14, 22):
                    x, y = previous_offer[1:] if action == 22 else (e, 0)
                    fee = x * o["feeBps"] // 10000
                    credit(4, y)
                    settlement = take("Settlement", x=x, y=y, fee=fee)
                    credit(1, e - x)
                    credit(0, x - fee)
                    credit(2, fee)
                    credit(3, q - y)
                    stage = 4
                elif action == 15:
                    stage = 5
                else:
                    credit(1, e)
                    stage = 6 if action == 11 else 8
                closure = take("Closed", stage=stage, action=action, actor=actor)
                if stage == 5:
                    pool(False, e)
                if stage in (5, 8):
                    pool(True, q)
                o.update(state=stage, escrow=0, bond=0)

    require(o == final, "event replay and getOrder differ")
    phase, deadline = clock(o, now)
    live = offer if phase in (1, 2, 3) else None
    require(
        phase == observed["phase"]
        and observed["termsHash"] == digest(chain, core, oid, o, offer),
        "phase or final commitment mismatch",
    )
    require(observed["proposal"] == (live or (ZERO, 0, 0)), "proposal view mismatch")
    exposure = exposure_digests(chain, core, oid, o, phase)
    require(observed.get("exposureHashes") == exposure, "exposure mismatch")
    rights = permissions(o, phase, live, paused)
    reg = observed["registration"]
    require(
        listing
        and reg
        == (
            _registration(listing),
            buyer[0] if buyer else ZERO,
            seller is not None,
            buyer[1] if buyer else 0,
        ),
        "registration mismatch",
    )
    require(
        price["escrowDeposited"] == sum(price[k] for k in PRICE[1:]) + o["escrow"],
        "price imbalance",
    )
    require(
        bond["bondDeposited"] == sum(bond[k] for k in BOND[1:]) + o["bond"],
        "bond imbalance",
    )
    require(
        type(observed.get("burnBalances")) in (tuple, list), "missing burn observations"
    )
    for leg, balances in zip(legs, observed["burnBalances"], strict=True):
        require(
            type(balances) in (list, tuple)
            and len(balances) == 2
            and all(type(n) is int and 0 <= n <= LIMIT for n in balances)
            and list(balances) == [leg["pendingBurn"], leg["sentBurn"]],
            "burn balance mismatch",
        )
        require(leg["forfeited"] == leg["donated"] + sum(balances), "burn imbalance")
        leg.update(
            retryPending=leg["pendingBurn"] > 0,
            burnSink=SINK,
            source="bond" if leg["fromBond"] else "price",
        )
    available = {
        role: [ACTIONS[i] for i in actions] for role, actions in rights.items()
    }
    if any(leg["retryPending"] for leg in legs):
        available["anyone"].append("retryBurn")
    return dict(
        orderId=oid,
        burnLegs=legs,
        policyChanges=switches,
        order=o,
        termsHash=observed["termsHash"],
        exposureHashes=exposure,
        forfeitDestination="Burn" if o["forfeitPolicy"] == 2 else "Donate",
        phase=phase,
        deadline=deadline,
        canCollect=False,
        close=closure,
        atomic=bool(acceptance and acceptance == seller_tx),
        acceptedTransaction=acceptance,
        sellerBindingTransaction=seller_tx,
        proposal=dict(zip(("maker", "x", "y"), live)) if live else None,
        permissions=available,
        settlement=settlement,
        paidSale=bool(settlement and settlement["x"]),
        price=dict(
            price,
            asset=o["tokenAddr"],
            escrow=o["escrow"],
            settledGross=price["sellerProceeds"] + price["fee"],
        ),
        bond=dict(
            bond, asset=o["bondToken"], required=o["bondRequired"], held=o["bond"]
        ),
        listing=listing,
        buyerIdentity=buyer,
        sellerIdentity=seller,
    )
