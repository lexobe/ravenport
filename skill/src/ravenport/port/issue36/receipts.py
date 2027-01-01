"""Exact receipt effects and end-of-block readback. A match is not a finality claim."""

from eth_abi import encode

from ravenport.market.listings import ZERO, address, digest, hexdata, require, uint
from ravenport.market.notes import fields as note_fields
from ravenport.port import BOUND, NOTED, A, U, listing_ref, raw

from .protocol import Snapshot, _reference, terms_hash, empty_proposal, commitment


def _topic(name):
    return digest(name.encode())


CREATED = _topic("OrderCreated(uint256,address,bytes32)")
ACCEPTED = _topic("Accepted(uint256,address,bytes32,uint256)")
BOND = _topic("BondDeposited(uint256,address,address,uint256)")
PHASE = _topic("PhaseStarted(uint256,uint8,uint256)")
CREDIT = _topic("BalanceCredited(uint256,address,address,uint256,uint8)")
POOL = _topic("PoolCredited(uint256,address,uint256,uint8,bool)")
PENDING = _topic("BurnPending(uint256,address,bool,uint256)")
DELIVERED = _topic("BurnDelivered(uint256,address,bool,uint256)")
CLOSED = _topic("Closed(uint256,uint8,uint8,address)")
REVISED = _topic("Revised(uint256,uint256,uint8,address)")
PROPOSED = _topic("Proposed(uint256,uint256,address,uint256,uint256)")
CLEARED = _topic("ProposalCleared(uint256,uint256,uint8)")
SETTLEMENT = _topic("Settlement(uint256,uint256,uint256,uint256)")
EXPOSURE = _topic("Exposure(uint256,uint8,uint256,uint256,uint8)")
ADJUST = _topic("AmountAdjusted(uint256,address,uint256,uint256)")
DEPOSIT = _topic("EscrowDeposited(uint256,address,uint256,uint256)")
WITHDRAWN = _topic("BalanceWithdrawn(address,address,uint256)")
POLICY = _topic("ForfeitPolicySet(uint256,uint8)")
ASSIGN = _topic("ContractorSet(uint256,address,address)")
EXTEND = _topic("ClockExtended(uint256,uint8,uint48,uint48)")
UPGRADE = _topic("Upgraded(address)")


def _word(x):
    return encode([A if isinstance(x, str) else U], [x])


def _quantity(value):
    if isinstance(value, str):
        value = int(value, 16 if value.startswith("0x") else 10)
    return uint(value)


def _logs(receipt, caller, target, emitters, chain=None):
    require(
        receipt
        and not receipt.get("removed")
        and receipt["status"] == "0x1"
        and address(receipt["from"]) == caller
        and address(receipt["to"]) == target,
        "Receipt failed or used the wrong route",
    )
    tx = hexdata(receipt["transactionHash"], 32)
    block = hexdata(receipt["blockHash"], 32)
    height = _quantity(receipt["blockNumber"])
    for key, expected in (("chainId", chain), ("transactionIndex", None)):
        known = {
            _quantity(entry[key])
            for entry in [receipt, *receipt["logs"]]
            if key in entry
        }
        if expected is not None:
            known.add(uint(expected))
        require(len(known) <= 1, "Conflicting " + key)
    result = []
    previous = -1
    for log in receipt["logs"]:
        idx = _quantity(log["logIndex"])
        require(
            idx > previous
            and not log.get("removed")
            and hexdata(log["transactionHash"], 32) == tx
            and hexdata(log["blockHash"], 32) == block
            and _quantity(log["blockNumber"]) == height,
            "Inconsistent receipt logs",
        )
        previous = idx
        who = address(log["address"])
        if who in emitters:
            topics = log["topics"]
            require(topics, "Missing event topic")
            result.append(
                (who, topics[0], [raw(t, 32) for t in topics[1:]], raw(log["data"]))
            )
    return result


def created(receipt, nesp, buyer, *, chain_id=None):
    core, wallet = address(nesp), address(buyer)
    events = _logs(receipt, wallet, core, {core}, chain_id)
    ids = [
        int.from_bytes(topics[0], "big")
        for _, topic, topics, data in events
        if topic == CREATED
        and len(topics) == 2
        and topics[1] == _word(wallet)
        and len(data) == 32
    ]
    require(
        len(ids) == 1 and ids[0] > 0 and sum(x[1] == CREATED for x in events) == 1,
        "Missing or ambiguous order ID",
    )
    return ids[0]


def _bound(p, role, owner):
    return (
        p["proxy"],
        BOUND,
        [_word(p["orderId"]), _word(p["registry"]), _word(p["agentId"])],
        encode([A, "uint8", A, A], [p["nesp"], role, owner, p["wallet"]]),
    )


def _note(p):
    return (
        p["proxy"],
        NOTED,
        [_word(p["nesp"]), _word(p["orderId"]), _word(p["wallet"])],
        encode(["string", "bytes32"], note_fields(p["note"])),
    )


def accepted(receipt, intent):
    """Check seller self-call and the ordered binding, exact bond, clock and acceptance."""
    p, w = intent, address(intent["wallet"])
    require(p["action"] == "accept" and p["atomic"] is True, "Missing atomic plan")
    core, proxy = p["nesp"], p["proxy"]
    events = _logs(receipt, w, w, {core, proxy}, p["chainId"])
    o, i = p["order"], p["orderId"]
    price, bond, asset = o["escrow"], o["bondRequired"], o["bondToken"]
    require(
        o["state"] == 0
        and o["contractor"] == w
        and price == p["expectedE"]
        and p["termsHash"] == terms_hash(p["chainId"], core, i, o),
        "Inconsistent acceptance intent",
    )
    expected = [_bound(p, 1, p["sellerOwner"])]
    if bond:
        expected.append(
            (core, BOND, [_word(i), _word(w)], encode([A, U], [asset, bond]))
        )
    require(
        commitment(p, o, p["buyerRegistry"], p["buyerId"], p["sellerOwner"])
        == raw(p["commitment"], 32),
        "Wrong outer commitment",
    )
    expected.append(
        (core, REVISED, [_word(i)], encode([U, "uint8", A], [o["revision"] + 1, 3, w]))
    )
    phase_at = len(expected)
    require(len(events) > phase_at and len(events[phase_at][3]) == 64, "No phase start")
    deadline = int.from_bytes(events[phase_at][3][32:], "big")
    require(deadline >= o["dueSec"], "Invalid delivery deadline")
    expected += [
        (core, PHASE, [_word(i)], encode(["uint8", U], [1, deadline])),
        (
            core,
            EXPOSURE,
            [_word(i)],
            encode(["uint8", U, U, "uint8"], [o["consent"], price, bond, o["policy"]]),
        ),
        (core, ACCEPTED, [_word(i), _word(w)], raw(p["termsHash"], 32) + _word(price)),
    ]
    if "note" in p:
        expected.append(_note(p))
    require(
        events == expected,
        "Binding, seller deposit, phase, acceptance or note mismatch",
    )
    return receipt["transactionHash"]


def _after(r, receipt, p):
    start, end = p["block"], receipt["blockNumber"]
    require(int(start, 16) < int(end, 16), "Receipt predates intent")
    anchor = r("eth_getBlockByNumber", start, False)
    require(
        anchor["number"] == start and anchor["hash"] == p["blockHash"],
        "Preview no longer canonical",
    )
    s = Snapshot(r, p, end)
    header = r("eth_getBlockByNumber", end, False)
    require(
        int(anchor["timestamp"], 16) == p["observedAt"] <= s.now, "Block time mismatch"
    )
    if int(start, 16) + 1 == int(end, 16):
        require(header.get("parentHash") == p["blockHash"], "Broken receipt ancestry")
    if "transactions" in header:
        txs = header["transactions"]
        idx = _quantity(receipt["transactionIndex"])
        require(
            idx < len(txs)
            and txs[idx] == receipt["transactionHash"]
            and txs.count(receipt["transactionHash"]) == 1,
            "Incorrect transaction placement",
        )
    require(s.hash == receipt["blockHash"], "Receipt no longer canonical")
    if p["action"] in ("accept", "register", "recordEvidence"):
        s.market()
        addresses = [s.proxy]
        if p["action"] in ("accept", "register"):
            s.validator()
            reg = s.registry()
            addresses.append(reg)
        for addr in addresses:
            changes = r(
                "eth_getLogs",
                dict(
                    address=addr,
                    fromBlock=hex(int(start, 16) + 1),
                    toBlock=end,
                    topics=[UPGRADE],
                ),
            )
            require(
                changes == [],
                "Upgrade during execution interval or incomplete log query",
            )
    return s


def confirm_acceptance(r, receipt, prepared):
    p = prepared
    accepted(receipt, p)
    s = _after(r, receipt, p)
    i, o = p["orderId"], p["order"]
    s.delegate()
    require(
        s.registration(i)
        == (raw(p["listingDigest"], 32), p["buyerRegistry"], True, p["buyerId"]),
        "Seller binding or buyer registration changed",
    )
    owner = s.view(p["registry"], "ownerOf", [U], [p["agentId"]])[0]
    require(owner == p["sellerOwner"], "Seller identity owner changed")
    if o["bondToken"] != ZERO and o["bondRequired"]:
        require(s.allowance(o["bondToken"]) == 0, "Bond allowance not consumed")
    order, phase, deadline = s.order(i)
    require(
        order
        == dict(
            o,
            state=1,
            startTime=s.now,
            bond=o["bondRequired"],
            revision=o["revision"] + 1,
        )
        and phase == 1
        and s.offer == empty_proposal(),
        "Accepted order, clock or actual bond differs",
    )
    rows = _logs(receipt, s.wallet, s.wallet, {s.core}, s.chain)
    require(
        any(
            event == PHASE and data == encode(["uint8", U], [1, deadline])
            for _, event, _, data in rows
        ),
        "Delivery deadline mismatch",
    )
    s.check()
    return s.now


def _burn_event(core, order_id, asset, from_bond, amount, burn):
    leg = burn["bond" if from_bond else "price"]
    require(leg["asset"] == asset and leg["fromBond"] is from_bond, "Wrong burn leg")
    observed = leg["pending"], leg["sent"]
    require(
        amount > 0 and observed in ((amount, 0), (0, amount)), "Incorrect burn amount"
    )
    topic = PENDING if leg["pending"] else DELIVERED
    return (
        core,
        topic,
        [_word(order_id), _word(asset), _word(int(from_bond))],
        _word(amount),
    )


def _effects(p, timestamp, burn=None):
    """Expected state and ordered core effects on the same observed phase."""
    o, w, i, action = p["order"], p["wallet"], p["orderId"], p["action"]
    n = dict(o)
    e, q = o["escrow"], o["bond"]
    core, buyer, seller = p["nesp"], o["client"], o["contractor"]
    price_token, bond_token = o["token"], o["bondToken"]
    result = []

    def log(topic, types, values, who=None):
        topics = [_word(i)] if who is None else [_word(i), _word(who)]
        result.append((core, topic, topics, encode(types.split(), values)))

    def credit(to, asset, value, kind):
        if value:
            log(CREDIT, "address uint256 uint8", [asset, value, kind], to)

    def forfeit(asset, value, from_bond):
        if o["policy"] == 1:
            if value:
                log(POOL, "uint256 uint8 bool", [value, 1, from_bond], asset)
        else:
            require(o["policy"] == 2 and burn is not None, "Burn readback required")
            if value:
                result.append(_burn_event(core, i, asset, from_bond, value, burn))
            else:
                leg = burn["bond" if from_bond else "price"]
                require(
                    not leg["pending"] and not leg["sent"],
                    "Unexpected burn of zero leg",
                )

    codes = dict(
        fund=0,
        assign=1,
        setBurn=2,
        extendDue=4,
        extendReview=5,
        markReady=6,
        raiseDispute=7,
        increasePrice=8,
        returnPrice=9,
        cancel=11,
        pay=12,
        timeoutSettle=14,
        timeoutForfeit=15,
        releaseBond=16,
        timeoutDelivery=18,
        increaseBond=20,
        propose=21,
        acceptProposal=22,
        withdrawProposal=23,
        lateRefund=24,
    )
    require(action in codes, "Unsupported receipt")
    code = codes[action]
    if action in ("increasePrice", "fund"):
        n["escrow"] = e + p["increment"]
        log(DEPOSIT, "uint256 uint256", [p["increment"], n["escrow"]], w)
    if action == "increaseBond":
        n["bond"] = q + p["increment"]
        log(BOND, "address uint256", [bond_token, p["increment"]], w)
    if action == "returnPrice":
        n["escrow"] = e - p["amount"]
    if action in ("increasePrice", "returnPrice"):
        log(ADJUST, "address uint256 uint256", [w, e, n["escrow"]])
    if p["proposal"]["maker"] != ZERO or not p["commitmentVerified"]:
        log(CLEARED, "uint256 uint8", [o["revision"], code])
    n["revision"] += 1
    log(REVISED, "uint256 uint8 address", [n["revision"], code, w])
    if action == "propose":
        log(PROPOSED, "uint256 uint256 uint256", [n["revision"], p["x"], p["y"]], w)
    elif action == "assign":
        n["contractor"] = p["newContractor"]
        log(ASSIGN, "address address", [o["contractor"], n["contractor"]])
    elif action == "setBurn":
        require(o["policy"] == 1 and p["newPolicy"] == 2, "Invalid direction")
        n["policy"] = 2
        log(POLICY, "uint8", [n["policy"]])
    elif action in ("extendDue", "extendReview"):
        field = "dueSec" if code == 4 else "revSec"
        n[field] = p["seconds"]
        log(EXTEND, "uint8 uint48 uint48", [code, o[field], n[field]])
    elif action in ("markReady", "raiseDispute"):
        clock, duration, stage = (
            ("readyAt", "revSec", 2) if code == 6 else ("disputeStart", "disSec", 3)
        )
        n.update(state=stage, **{clock: timestamp})
        log(PHASE, "uint8 uint256", [stage, timestamp + o[duration]])
    elif action in ("increasePrice", "increaseBond"):
        log(
            EXPOSURE,
            "uint8 uint256 uint256 uint8",
            [o["consent"], n["escrow"], n["bond"], o["policy"]],
        )
    elif action == "returnPrice":
        credit(buyer, price_token, p["amount"], 1)
    elif action == "releaseBond":
        n["bond"] = q - p["amount"]
        credit(seller, bond_token, p["amount"], 3)

    stage = None
    if action in ("pay", "timeoutSettle", "acceptProposal"):
        stage = 4
        x, y = (p["proposal"]["x"], p["proposal"]["y"]) if code == 22 else (e, 0)
        fee = x * (o["bps"] if o["recipient"] != ZERO else 0) // 10000
        credit(buyer, bond_token, y, 4)
        log(SETTLEMENT, "uint256 uint256 uint256", [x, y, fee])
        credit(buyer, price_token, e - x, 1)
        credit(seller, price_token, x - fee, 0)
        credit(o["recipient"], price_token, fee, 2)
        credit(seller, bond_token, q - y, 3)
    elif action == "timeoutForfeit":
        stage = 5
    elif action in ("timeoutDelivery", "lateRefund", "cancel"):
        stage = 6 if action == "cancel" else 8
        credit(buyer, price_token, e, 1)
    if stage is not None:
        n.update(state=stage, escrow=0, bond=0)
        log(CLOSED, "uint8 uint8 address", [stage, code, w])
        if stage == 5:
            forfeit(price_token, e, False)
        if stage in (5, 8):
            forfeit(bond_token, q, True)
    return n, result


def confirm_effect(r, receipt, prepared):
    """Return observed order ID or True. Acceptances use the stronger dedicated checks."""
    p = prepared
    require(p["version"] == 36, "Wrong preview version")
    action = p["action"]
    if action == "accept":
        confirm_acceptance(r, receipt, p)
        return p["orderId"]
    s = _after(r, receipt, p)
    (tx,) = p["calls"]
    core, w = s.core, s.wallet
    events = _logs(receipt, w, tx["to"], {core, s.proxy}, s.chain)
    i = p.get("orderId")
    if action == "create":
        i = created(receipt, core, w, chain_id=s.chain)
        initial = p["initial"]
        terms = raw(terms_hash(s.chain, core, i, initial))
        expected = [
            (core, CREATED, [_word(i), _word(w)], terms),
            (core, POLICY, [_word(i)], _word(1)),
        ]
        if p["gross"]:
            expected.append(
                (core, DEPOSIT, [_word(i), _word(w)], _word(p["gross"]) * 2)
            )
            expected.append(
                (core, REVISED, [_word(i)], encode([U, "uint8", A], [2, 0, w]))
            )
        require(
            events == expected
            and s.order(i)[0]
            == dict(initial, escrow=p["gross"], revision=1 + bool(p["gross"])),
            "Initial terms or actual escrow mismatch",
        )
    elif action in ("approve", "approveBond", "clearApproval"):
        require(
            not events and s.allowance(p["asset"]) == p["allowance"],
            "Allowance mismatch",
        )
    elif action == "withdraw":
        expected = [
            (
                core,
                WITHDRAWN,
                [_word(w)],
                encode([A, U], [p["asset"], p["withdrawable"]]),
            )
        ]
        require(
            events == expected
            and s.view(core, "withdrawableOf", [A, A], [p["asset"], w], U)[0] == 0,
            "Withdrawal not reconciled",
        )
    elif action == "recordEvidence":
        require(events == [_note(p)], "Note mismatch")
    elif action == "register":
        owner = s.view(p["registry"], "ownerOf", [U], [p["agentId"]])[0]
        reg = (raw(p["listingDigest"], 32), p["registry"], False, p["agentId"])
        ref = listing_ref(p)
        registered = (
            s.proxy,
            _topic("OrderRegistered(uint256,address,address,uint8,string,bytes32)"),
            [_word(i), _word(core), _word(w)],
            encode(["uint8", "string", "bytes32"], ref),
        )
        require(
            _reference(ref) == reg[0]
            and s.registration(i) == reg
            and events == [registered, _bound(p, 0, owner)],
            "Registration mismatch",
        )
    elif action == "revoke":
        require(
            s.view(
                s.proxy,
                "usedNonce",
                [A, U, "bytes32"],
                [p["registry"], p["agentId"], raw(p["nonce"], 32)],
                "bool",
            )[0],
            "Nonce not spent",
        )
    elif action == "retryBurn":
        order = s.order(i)[0]
        require(
            order == p["order"] and s.observed_hash == p["termsHash"],
            "Retry changed terms",
        )
        burn = s.burn(i, order)
        side = p["fromBond"]
        current, sibling = ("bond", "price") if side else ("price", "bond")
        amount = p["expectedPending"]
        require(
            p["burn"][current]["pending"] == amount
            and burn[sibling] == p["burn"][sibling],
            "Burn balance changed outside the requested leg",
        )
        expected = _burn_event(core, i, p["asset"], side, amount, burn)
        require(events == [expected], "Retry event and burn balance disagree")
    else:
        observed = s.order(i)[0]
        burn = s.burn(i, observed) if observed["state"] in (5, 8) else None
        new, expected = _effects(p, s.now, burn)
        offer = (
            dict(maker=w, x=p["x"], y=p["y"])
            if action == "propose"
            else empty_proposal()
        )
        require(
            events == expected and observed == new and s.offer == offer,
            "Order outcome, proposal or accounting mismatch",
        )
        require(
            s.observed_hash == terms_hash(s.chain, core, i, new, offer),
            "Post-state commitment mismatch",
        )
        if action in ("increasePrice", "increaseBond") and p["asset"] != ZERO:
            require(s.allowance(p["asset"]) == 0, "Unconsumed top-up allowance")
    s.check()
    return i if i is not None else True
