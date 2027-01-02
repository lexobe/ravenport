"""Unsigned single-action preparation for the frozen bilateral route."""

from eth_abi import decode, encode

from ravenport.market.listings import ZERO, address, hexdata, require, uint
from ravenport.market.notes import check_route
from ravenport.market.notes import fields as note_fields
from ravenport.port import (
    BOUND,
    REF,
    SLOT,
    A,
    U,
    binding_request,
    call,
    listing_ref,
    quote,
    raw,
)

from .listing import _verify
from .protocol import (
    BURN_SINK,
    TERMS,
    TIMEOUTS,
    Snapshot,
    _reference,
    candidates,
    commitment,
    initial,
    exposure_hash,
    windows,
)


def _buyer_bound(s, i, registry, agent_id, client):
    from ravenport.history import window

    with window(s.r, s.tag, s.hash) as covered:
        rows = covered(
            "eth_getLogs",
            dict(
                address=s.proxy,
                fromBlock=hex(s.p["fromBlock"]),
                toBlock=s.tag,
                topics=[BOUND, "0x" + i.to_bytes(32, "big").hex()],
            ),
        )
    found = set()
    for row in rows:
        topics = row["topics"]
        require(
            not row.get("removed")
            and address(row["address"]) == s.proxy
            and len(topics) == 4
            and topics[0] == BOUND
            and raw(topics[1], 32) == i.to_bytes(32, "big"),
            "Wrong binding log",
        )
        data = raw(row["data"], 128)
        core, role, owner, wallet = decode([A, "uint8", A, A], data)
        if core == s.core:
            require(
                owner != ZERO
                and role == 0
                and wallet == client
                and raw(topics[2], 32) == encode([A], [registry])
                and raw(topics[3], 32) == encode([U], [agent_id]),
                "Binding conflicts with buyer history",
            )
            found.add((row["blockHash"], row["logIndex"], data))
    require(len(found) == 1, "Incomplete or ambiguous buyer binding history")


def _approve(s, info, token, amount):
    require(token != ZERO and amount < 2**256 - 1, "Expected finite ERC-20 approval")
    old = s.allowance(token)
    require(not old or not amount, "Clear the old allowance first")
    info.update(asset=token, allowance=amount, previousAllowance=old)
    return call(token, "approve", [A, U], [s.core, amount])


def _slot(p, registry, agent):
    return (
        registry,
        agent,
        raw(p.get("nonce", "0x" + "00" * 32), 32),
        raw(p.get("signature", "0x")),
    )


def _auth(s, info, role, registry, agent):
    owner = address(s.view(registry, "ownerOf", [U], [agent])[0])
    require(owner != s.wallet, "Owner can submit directly")
    nonce = raw(s.p["nonce"], 32)
    require(
        not s.view(
            s.proxy, "usedNonce", [A, U, "bytes32"], [registry, agent, nonce], "bool"
        )[0],
        "Binding nonce already used",
    )
    info.update(owner=owner, typedData=binding_request(s.p, role))


def _market_order(s, info, o):
    p, i, w, core, action = s.p, info["orderId"], s.wallet, s.core, info["action"]
    require(o["state"] == 0, "Order no longer open")
    s.market()
    s.validator()
    _, _, first = s.fee(i, o)
    info.update(firstOrderId=first)
    digest, buyer, bound, bid = s.registration(i)
    ref = listing_ref(p)
    expected = _reference(ref)
    require(not bound, "Existing seller binding, no rebinding")
    if action in ("register", "authorizeBuyer"):
        require(
            digest == bytes(32) and w == o["client"],
            "Only the buyer can register an unbound order",
        )
        reg, aid = s.registry(), uint(p["agentId"])
        if action == "authorizeBuyer":
            return _auth(s, info, 0, reg, aid)
        if "buyerRegistry" in p or "buyerId" in p:
            require(
                (reg, aid) == (address(p["buyerRegistry"]), uint(p["buyerId"])),
                "Wrong buyer ID",
            )
        info.update(
            registry=reg,
            agentId=aid,
            listingDigest="0x" + expected.hex(),
            listingKind=ref[0],
            listingUri=ref[1],
            listingHash="0x" + ref[2].hex(),
        )
        return call(
            s.proxy,
            "registerOrder",
            [A, U, SLOT, REF],
            [core, i, _slot(p, reg, aid), ref],
        )
    require(
        digest == expected
        and (buyer, bid) == (address(p["buyerRegistry"]), uint(p["buyerId"])),
        "Wrong listing or buyer registration",
    )
    require(
        not any(o[k] for k in ("bond", "startTime", "readyAt", "disputeStart")),
        "Unaccepted order has active state",
    )
    terms = dict(
        token=hexdata(p["token"], 20),
        policy=uint(p["policy"], 8),
        bondToken=hexdata(p["bondToken"], 20),
        bondRequired=uint(p["bondRequired"]),
        **windows(p),
    )
    for field, value in terms.items():
        require(o[field] == value, "Order terms changed: " + field)
    if action == "assign" or "escrow" in p:
        require(uint(p["escrow"]) == o["escrow"], "Assignment amount changed")
    if action == "assign":
        who = hexdata(p["contractor"], 20)
        require(w == o["client"] and who != w, "Invalid assignment")
        info.update(
            newContractor=who,
            warning="An assigned seller can accept or cancel at the core.",
        )
        return call(core, "setContractor", [U, A], [i, who])
    require(
        o["client"] == address(p["client"])
        and o["contractor"] == w == address(p.get("contractor", w)),
        "Unexpected buyer or seller",
    )
    require(
        o["escrow"] == uint(p["expectedE"]) >= uint(p["agreedPrice"])
        and info["net"] >= uint(p["minNet"]),
        "Price or seller net no longer approved",
    )
    if o["escrow"] > p["agreedPrice"]:
        info["warning"] = "Excess escrow may settle in full. Refunds go to the buyer."
    registry, agent = s.registry(), uint(p["agentId"])
    require(
        (registry, agent) != (buyer, bid), "Seller and buyer identities must differ"
    )
    _buyer_bound(s, i, buyer, bid, o["client"])
    if action == "authorizeSeller":
        return _auth(s, info, 1, registry, agent)
    owner = address(s.view(registry, "ownerOf", [U], [agent])[0])
    require(owner == address(p["sellerOwner"]), "Seller owner changed")
    q, asset = o["bondRequired"], o["bondToken"]
    require(not q or not info["paused"], "New seller deposits are paused")
    if action == "approveBond":
        require(q > 0, "No bond approval required")
        return _approve(s, info, asset, q)
    require(action == "accept", "Unknown market action")
    s.delegate()
    value = s.funds(asset, q, exact=True)
    if owner == w:
        require(
            not raw(p.get("signature", "0x"))
            and not any(raw(p.get("nonce", "0x" + "00" * 32), 32)),
            "Direct owner requires the empty authorization",
        )
    if owner != w:
        require(
            "nonce" in p and raw(p["signature"]), "Missing seller owner authorization"
        )
    approved = commitment(p, o, buyer, bid, owner)
    info.update(
        atomic=True,
        sellerOwner=owner,
        registry=registry,
        agentId=agent,
        buyerRegistry=buyer,
        buyerId=bid,
        listingDigest="0x" + digest.hex(),
        expectedE=o["escrow"],
        agreedPrice=p["agreedPrice"],
        commitment="0x" + approved.hex(),
    )
    types, args = [U, "bytes32", SLOT, REF], [
        i,
        approved,
        _slot(p, registry, agent),
        ref,
    ]
    if "note" in info:
        return call(
            w,
            "bindAndAcceptWithNote",
            types + ["string", "bytes32"],
            args + note_fields(info["note"]),
            value,
        )
    return call(w, "bindAndAccept", types, args, value)


def plan(r, p, *, profile_bytes=None, listing_bytes=None):
    """Read one pinned block. Return zero or one unsigned call, with no execution or fallback."""
    action = p["action"]
    s = Snapshot(r, p)
    core, w = s.core, s.wallet
    info = dict(
        action=action,
        chainId=s.chain,
        proxy=s.proxy,
        nesp=core,
        wallet=w,
        block=s.tag,
        blockHash=s.hash,
        observedAt=s.now,
        calls=[],
        broadcast=False,
        version=36,
        authorized=False,
    )
    info["listingCheck"] = {"status": "unchecked"}
    if profile_bytes is not None or listing_bytes is not None:
        require(
            action
            in (
                "create",
                "approve",
                "register",
                "authorizeBuyer",
                "assign",
                "approveBond",
                "authorizeSeller",
                "accept",
            ),
            "No current listing check for this action",
        )
        order_id = None if action in ("create", "approve") else uint(p["orderId"])
        info["listingCheck"] = _verify(s, profile_bytes, listing_bytes, order_id)
    if "note" in p:
        require(
            action in ("accept", "recordEvidence"), "This action does not take a note"
        )
        check_route(s.chain, s.proxy, p)
        note_fields(p["note"])
        info["note"] = dict(p["note"])
    if action in ("accept", "register", "recordEvidence"):
        for key in (
            "implementation",
            "fromBlock",
            "runtimeKeccak256",
            "registryHash",
            "registryImplementation",
            "registryImplementationHash",
            "validator",
            "validatorHash",
            "delegate",
            "delegateHash",
        ):
            if key in p:
                info[key] = p[key]

    def finish(tx=None):
        if tx is not None:
            result = r("eth_call", dict(tx, **{"from": w}), s.tag)
            if action == "retryBurn":
                # A preflight result is not evidence of delivery.
                word = raw(result, 32)
                require(int.from_bytes(word, "big") in (0, 1), "Invalid retry response")
                info["simulatedDelivery"] = word[-1] == 1
            if action == "setBurn":
                require(result == "0x", "Unexpected burn selection response")
            if action == "accept":
                require(
                    result == info["commitment"], "No atomic acceptance confirmation"
                )
            if action in ("approve", "approveBond", "clearApproval"):
                require(
                    result in ("0x", "0x" + "00" * 31 + "01"), "Token rejected approval"
                )
            info["calls"] = [tx]
        s.check()
        return info

    if action == "revoke":
        s.market()
        reg, aid, nonce = s.registry(), uint(p["agentId"]), raw(p["nonce"], 32)
        info.update(registry=reg, agentId=aid, nonce=p["nonce"])
        return finish(call(s.proxy, "revokeAuth", [A, U, "bytes32"], [reg, aid, nonce]))
    if action == "withdraw":
        asset = hexdata(p["token"], 20)
        amount = s.view(core, "withdrawableOf", [A, A], [asset, w], U)[0]
        require(amount > 0, "No withdrawal credit")
        if "expectedCredit" in p:
            require(amount == uint(p["expectedCredit"]), "Credit changed")
        info.update(asset=asset, withdrawable=amount)
        return finish(call(core, "withdraw", [A], [asset]))
    if action == "clearApproval":
        return finish(_approve(s, info, address(p["token"]), 0))
    info["paused"] = s.view(core, "paused", returns="bool")[0]
    if action in ("approve", "create"):
        if action == "approve" and not uint(p["amount"]):
            return finish(_approve(s, info, address(p["token"]), 0))
        require(
            uint(p.get("policy", 1), 8) == 1
            and "expectedTermsHash" not in p
            and "expectedRevision" not in p,
            "A new order starts on Donate without a previous order commitment",
        )
        s.market()
        s.validator()
        recipient, bps, first = s.fee(0)
        require(not info["paused"], "Funding paused")
        amount = uint(p["amount"])
        token = hexdata(p["token"], 20)
        if action == "approve":
            return finish(_approve(s, info, token, amount))
        o = initial(p)
        args = (
            token,
            ZERO,
            o["dueSec"],
            o["revSec"],
            o["disSec"],
            recipient,
            bps,
            o["bondToken"],
            o["bondRequired"],
            o["maxDueSec"],
            o["maxRevSec"],
            o["consent"],
        )
        info["exposure"] = exposure(o, amount, o["bondRequired"])
        info.update(
            quote(amount, bps),
            recipient=recipient,
            bps=bps,
            firstOrderId=first,
            initial=o,
        )
        if amount:
            return finish(
                call(
                    core,
                    "createAndDeposit",
                    [TERMS, U],
                    [args, amount],
                    s.funds(token, amount),
                )
            )
        return finish(call(core, "createOrder", [TERMS], [args]))

    i = uint(p["orderId"])
    o, phase, deadline = s.order(i)
    e, q = o["escrow"], o["bond"]
    rate = o["bps"] if o["recipient"] != ZERO else 0
    info.update(
        orderId=i,
        order=o,
        phase=phase,
        deadline=deadline,
        termsHash=s.observed_hash,
        commitmentVerified=s.hash_verified,
        proposal=s.offer,
        revision=o["revision"],
        consent=o["consent"],
        exposure=exposure(o, e, o["bondRequired"] if phase == 0 else q),
        **quote(e, rate),
    )
    # Local intent guard. Some core calls only bind a phase, a balance or the ID.
    # Never silently refresh explicit expectations when building such a call.
    stale = []
    if "policy" in p and uint(p["policy"], 8) != o["policy"]:
        stale.append("policy")
    if "expectedRevision" in p and uint(p["expectedRevision"]) != o["revision"]:
        stale.append("expectedRevision")
    if (
        "expectedTermsHash" in p
        and hexdata(p["expectedTermsHash"], 32) != s.observed_hash
    ):
        stale.append("expectedTermsHash")
    if action == "inspect":
        info["staleFields"] = stale
    else:
        require(not stale, "Stale order fields: " + ", ".join(stale))
    if action == "recordEvidence":
        s.market()
        require(
            "note" in info
            and w in (o["client"], o["contractor"])
            and s.registration(i)[0] != bytes(32),
            "Only parties on registered orders may attach notes",
        )
        return finish(
            call(
                s.proxy,
                "recordEvidence",
                [A, U, "string", "bytes32"],
                [core, i, *note_fields(info["note"])],
            )
        )
    if action in (
        "register",
        "authorizeBuyer",
        "assign",
        "authorizeSeller",
        "approveBond",
        "accept",
    ):
        return finish(_market_order(s, info, o))
    options = candidates(o, w, phase, s.offer, info["paused"])
    if action in ("setBurn", "retryBurn"):
        require(
            not {"sink", "destination", "to"} & p.keys(), "Burn destination is fixed"
        )
    if action in ("inspect", "retryBurn"):
        info["burn"] = s.burn(i, o)
        if any(info["burn"][k]["pending"] for k in ("price", "bond")):
            options.append("retryBurn")
    if action == "inspect":
        info["followup"] = dict(
            remainingSec=max(0, deadline - s.now) if deadline is not None else None,
            expired=deadline is not None and deadline <= s.now,
            candidates=options,
            notice="Phase and role only. A due default still requires a successful call.",
        )
        if s.offer["maker"] != ZERO:
            info["allocation"] = allocation(o, s.offer["x"], s.offer["y"])
        if not s.hash_verified:
            info["warning"] = (
                "Expired proposal is hidden. Stored commitment cannot be reconstructed."
            )
        return finish()
    if action == "fund":
        require(phase == 0 and not info["paused"], "Inactive funding window")
        require(w == o["client"] or p.get("gift") is True, "A gift confers no rights")
        inc = uint(p["amount"])
        require(
            inc > 0 and hexdata(p["token"], 20) == o["token"],
            "Funding amount or token mismatch",
        )
        info.update(
            increment=inc,
            after=quote(e + inc, rate),
            warning="Before acceptance only the buyer receives refunds, including gifts.",
        )
        return finish(
            call(core, "depositEscrow", [U, U], [i, inc], s.funds(o["token"], inc))
        )

    require(action in options, "Wrong actor, deadline or action")
    if action == "setBurn":
        require(
            hexdata(p.get("expectedTermsHash"), 32) == s.observed_hash,
            "Stale burn selection",
        )
        info.update(
            newPolicy=2,
            sink=BURN_SINK,
            warning="Irreversible. Clears even an expired offer. Deadlines and settlement rights do not change.",
        )
        return finish(
            call(core, "setBurn", [U, "bytes32"], [i, raw(s.observed_hash, 32)])
        )
    if action == "retryBurn":
        side = p.get("fromBond")
        require(type(side) is bool, "Explicit burn leg required")
        leg = info["burn"]["bond" if side else "price"]
        require(hexdata(p.get("asset"), 20) == leg["asset"], "Wrong burn asset")
        require(
            uint(p.get("expectedPending")) == leg["pending"] > 0,
            "Pending amount changed",
        )
        info.update(
            asset=leg["asset"],
            fromBond=side,
            expectedPending=leg["pending"],
            warning="One attempt only. A successful transaction may leave this amount pending.",
        )
        return finish(call(core, "retryBurn", [U, A, "bool"], [i, leg["asset"], side]))
    if action in TIMEOUTS.values() or action in ("markReady", "raiseDispute"):
        if action == "timeoutSettle":
            info["allocation"] = allocation(o, e, 0)
        elif action in ("timeoutForfeit", "timeoutDelivery"):
            info["allocation"] = forfeiture(o, action == "timeoutForfeit")
        return finish(call(core, action, [U], [i]))
    if action in ("extendDue", "extendReview"):
        new = uint(p["seconds"], 48)
        field, bit = ("DueSec", 2) if action == "extendDue" else ("RevSec", 4)
        require(
            o["consent"] & bit
            and o[field[0].lower() + field[1:]] < new <= o["max" + field],
            "Extension outside agreed cap",
        )
        info.update(
            seconds=new,
            warning="Changes a pre-authorized clock and invalidates the live offer.",
        )
        return finish(call(core, action, [U, "uint48"], [i, new]))
    if action in ("propose", "withdrawProposal", "acceptProposal"):
        require(
            hexdata(p.get("expectedTermsHash"), 32) == s.observed_hash, "Stale proposal"
        )
        tx_args = [i, raw(s.observed_hash, 32)]
        tx_types = [U, "bytes32"]
        x, y = uint(p.get("x")), uint(p.get("y"))
        if action == "propose":
            tx_args += [x, y]
            tx_types += [U, U]
            info["warning"] = (
                "Binding offer. Replaces any previous offer. The counterparty may close immediately."
            )
        else:
            require((x, y) == (s.offer["x"], s.offer["y"]), "Offer changed")
            info["warning"] = (
                "Withdrawal races acceptance. No funds move if withdrawal wins."
                if action == "withdrawProposal"
                else "Acceptance immediately closes and credits both sides."
            )
        info.update(x=x, y=y, allocation=allocation(o, x, y))
        return finish(call(core, action, tx_types, tx_args))
    if action == "cancel":
        require(uint(p["expectedE"]) == e, "Escrow changed")
        info.update(
            refund=e,
            warning="Only pre-acceptance. Return price to buyer. No bond was collected.",
        )
        return finish(
            call(core, "cancelOrder", [U, "bytes32"], [i, raw(s.observed_hash)])
        )
    if action in ("pay", "lateRefund"):
        require(uint(p["expectedE"]) == e, "Escrow changed")
        if action == "lateRefund":
            info["allocation"] = forfeiture(o, False)
            return finish(call(core, action, [U, U], [i, e]))
        require(uint(p.get("expectedPhase"), 8) == phase, "Unexpected payment phase")
        info.update(
            allocation=allocation(o, e, 0),
            warning="Independent buyer payment. All bond held at execution returns to seller.",
        )
        return finish(call(core, "settle", [U, "uint8", U], [i, phase, e]))

    bond_side = action in ("increaseBond", "releaseBond")
    token_key = "bondToken" if bond_side else "token"
    token, current = o[token_key], q if bond_side else e
    require(
        uint(p["expectedQ" if bond_side else "expectedE"]) == current
        and hexdata(p[token_key], 20) == token,
        "Wrong asset or prior balance",
    )
    amount = uint(
        p["releaseAmount"]
        if action == "releaseBond" and "releaseAmount" in p
        else p["amount"]
    )
    require(amount > 0, "Positive balance delta required")
    info.update(amount=amount, asset=token)
    if action in ("increasePrice", "increaseBond"):
        require(
            uint(p.get("consent"), 8) == o["consent"]
            and address(p["recipient"]) == o["recipient"]
            and rate <= uint(p["maxBps"], 16),
            "Defaults and fee terms require approval",
        )
        expected = exposure_hash(s.chain, core, i, o, phase, bond_side)
        require(
            s.view(core, "exposureHash", [U, "bool"], [i, bond_side], "bytes32")[0]
            == raw(expected),
            "Exposure commitment mismatch",
        )
        if "expectedExposureHash" in p:
            require(
                hexdata(p["expectedExposureHash"], 32) == expected, "Exposure changed"
            )
        value = s.funds(token, amount, exact=True)
        new = uint(current + amount)
        info.update(
            exposureHash=expected,
            increment=amount,
            exposure=exposure(o, e if bond_side else new, new if bond_side else q),
            warning="Additional funds face the same defaults. No immediate collection right or new deadline.",
        )
        if not bond_side:
            info["after"] = quote(new, rate)
        return finish(
            call(core, action, [U, "bytes32", U], [i, raw(expected), amount], value)
        )
    require(
        action in ("releaseBond", "returnPrice") and amount <= current, "Excess release"
    )
    info.update(
        remaining=current - amount,
        warning="Final unconditional credit. No reciprocal concession, cancellation or clock change.",
    )
    if bond_side:
        info.update(releaseAmount=amount, remainingBond=q - amount)
    else:
        info["after"] = quote(e - amount, rate)
    return finish(call(core, action, [U, U, U], [i, current, amount]))


def allocation(o, x, y):
    """Never combine price and bond, even if both refer to one asset."""
    require(
        x <= o["escrow"] and y <= o["bond"], "Allocation exceeds remaining balances"
    )
    f = quote(x, o["bps"] if o["recipient"] != ZERO else 0)["fee"]
    return dict(
        priceAsset=o["token"],
        bondAsset=o["bondToken"],
        gross=x,
        fee=f,
        sellerProceeds=x - f,
        buyerRefund=o["escrow"] - x,
        buyerCompensation=y,
        sellerBond=o["bond"] - y,
        paidSale=x > 0,
    )


def forfeiture(o, dispute):
    return dict(
        priceAsset=o["token"],
        bondAsset=o["bondToken"],
        fee=0,
        buyerRefund=0 if dispute else o["escrow"],
        priceForfeited=o["escrow"] if dispute else 0,
        bondForfeited=o["bond"],
        policy=o["policy"],
        destination="donation pool" if o["policy"] == 1 else BURN_SINK,
    )


def exposure(o, price, bond):
    balances = dict(o, escrow=price, bond=bond)
    return dict(
        consent=o["consent"],
        policy=o["policy"],
        escrow=price,
        bond=bond,
        deliveryExpiry=forfeiture(balances, False),
        reviewExpiry=allocation(balances, price, 0),
        disputeExpiry=forfeiture(balances, True),
        maxDueSec=o["maxDueSec"],
        maxRevSec=o["maxRevSec"],
        choiceSec=o["choiceSec"],
        notice="Acceptance binds both sides to the defaults. No proposal pauses a deadline. "
        "A declaration is not evidence of delivery quality.",
    )
