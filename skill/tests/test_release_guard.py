"""TEST synthetic plan comparisons. No provider, network, transaction or contract execution."""

from copy import deepcopy

import pytest
from ravenport import planning, wallet
from ravenport.common import ENDPOINTS, digest, now, scope
from ravenport.port import call
from ravenport.release_guard import validate
from ravenport.profiles import RELEASE_CANDIDATE
from .test_bridge import sample
from .test_preview import (
    B,
    S,
    ZERO,
    R,
    REG,
    BASE,
    BOND,
    CODE,
    BLOCK,
    Reader,
    enc,
    model,
    run,
)
from .test_transitions import active, observe

URLS = {
    31337: "http://127.0.0.1:49152",
    84532: "https://sepolia.base.org",
    8453: "https://mainnet.base.org",
}


def permit(body):
    return dict(approved=True, expiresAt=body["expiresAt"] - 1, planRef=digest(body))


def ready(action, chain):
    c, b, _, _ = sample(action)
    c.update(
        providerSha256=RELEASE_CANDIDATE,
        softwareOnly=chain == 31337,
        testFixture=chain == 31337,
        local=chain == 31337,
        chainId=chain,
        rpc=URLS[chain],
    )
    if chain != 31337:
        c["providerSha256"] = RELEASE_CANDIDATE
        c["secondaryRpc"] = ENDPOINTS[chain][1]
        c["network"] = "base-mainnet" if chain == 8453 else "base-sepolia"
    if chain == 84532:
        from ravenport.execution import PROFILE, PAIR

        c.update(
            executionProfile=PROFILE, version=36, protocol=36, secondaryRpc=PAIR[1]
        )
    b["scope"] = scope(c)
    p = b["preview"]
    p.update(chainId=chain, block="0x1", blockHash=BLOCK, observedAt=now())
    b["step"]["chainId"] = chain
    if chain != 31337:
        b["intent"].update(l1MaxWei=200, operatorMaxWei=5, maxFeeWei=800205)
        b["feeBounds"] = dict(l1MaxWei=200, operatorMaxWei=5, totalMaxWei=800205)
        if action == "delegate":
            if chain == 84532:
                from .test_preview import REF

                p.update(buyerId=7, buyerOwnerAtPlan=B, listingDigest="0x" + REF.hex())
            p.update(agentId=7, contractor=c["wallet"], previousCode="0x")
        if action == "clearDelegate":
            p.update(previousCode="0xef0100" + c["delegate"][2:])
    return c, b


@pytest.mark.parametrize("chain", URLS)
@pytest.mark.parametrize("action", ["withdraw", "delegate", "clearDelegate"])
def test_cross_chain_and_budget(chain, action):
    c, b = ready(action, chain)
    original = deepcopy(b)
    assert validate(c, b, permit(b)) is None
    assert b == original
    for other in URLS:
        if other != chain:
            with pytest.raises(ValueError):
                validate(dict(c, rpc=URLS[other]), b, permit(b))
    for k, v in (
        ("payer", B),
        ("actor", B),
        ("authorizationNonce", 2),
        ("nonce", True),
        ("gasCostLimitWei", 1),
        ("requestId", "TEST-other"),
        ("authorizationTarget", S),
        ("chainId", 42),
        ("to", REG),
        ("valueWei", 1),
    ):
        shifted = dict(b, step=dict(b["step"], **{k: v}))
        with pytest.raises(ValueError):
            validate(c, shifted, permit(shifted))
    if chain != 31337:
        for key in ("softwareOnly", "local", "testFixture", "memory"):
            changed = dict(c, **{key: True})
            shifted = dict(b, scope=scope(changed))
            with pytest.raises(ValueError):
                validate(changed, shifted, permit(shifted))
        for key in b["feeBounds"]:
            shifted = dict(b, feeBounds=dict(b["feeBounds"], **{key: True}))
            with pytest.raises(ValueError):
                validate(c, shifted, permit(shifted))
        short = dict(b, intent=dict(b["intent"], maxFeeWei=800204))
        with pytest.raises(ValueError):
            validate(c, short, permit(short))
        if action != "withdraw":
            shifted = dict(b, preview=dict(b["preview"], previousCode="0xab"))
            with pytest.raises(ValueError):
                validate(c, shifted, permit(shifted))


def test_approval_and_relabel():
    c, b = ready("withdraw", 31337)
    for edits in (
        dict(expiresAt=now()),
        dict(planRef="0" * 64),
        dict(approved=1),
        dict(other=True),
    ):
        with pytest.raises(ValueError):
            validate(c, b, dict(permit(b), **edits))
    for patch in (
        dict(action="authorizeBuyer"),
        dict(scope="old"),
        dict(exitReserveWei=0),
        dict(extra="unknown"),
    ):
        changed = dict(b, **patch)
        with pytest.raises(ValueError):
            validate(c, changed, permit(changed))
    for patch in (
        dict(payload="0x"),
        dict(expectedCredit=3),
        dict(token=S),
        dict(expiresAt=0),
    ):
        changed = dict(b, intent=dict(b["intent"], **patch))
        with pytest.raises(ValueError):
            validate(c, changed, permit(changed))


def wrap(c, action, d, p):
    d.update(
        requestId="TEST-" + action,
        expiresAt=now() + 120,
        exitReserveWei=1,
        maxFeeWei=900000,
    )
    p.update(block="0x1", blockHash=BLOCK)
    (tx,) = p["calls"]
    step = dict(
        action=action,
        chainId=31337,
        actor=c["wallet"],
        sender=c["wallet"],
        payer=c["wallet"],
        to=tx["to"],
        data=tx["data"],
        valueWei=int(tx["value"], 16),
        nonce=2,
        gasLimit=90000,
        maxFeePerGas=10,
        maxPriorityFeePerGas=1,
        gasCostLimitWei=900000,
        authorizationTarget=None,
        authorizationNonce=None,
        broadcaster="ows",
        requestId=d["requestId"],
        expiresAt=d["expiresAt"],
    )
    return dict(
        requestId=d["requestId"],
        expiresAt=d["expiresAt"],
        step=step,
        scope=scope(c),
        preview=p,
        action=action,
        intent=d,
        exitReserveWei=1,
    )


def fixture(action, actor, reader, **extras):
    c = {k: v for k, v in BASE.items() if k in planning.ROUTE_FIELDS}
    c.update(
        wallet=actor,
        local=True,
        testFixture=True,
        softwareOnly=True,
        index=0,
        walletName="TEST-actor",
        providerSha256=RELEASE_CANDIDATE,
        walletProfile="ows-pipe",
        rpc=URLS[31337],
        executor=R,
    )
    intent = {k: v for k, v in BASE.items() if k not in planning.ROUTE_FIELDS}
    intent.update(extras)
    if action in ("approve", "create", "fund", "assign"):
        proof = dict(
            wallet=S,
            agentId=22,
            checkedAt=now() - 5,
            validUntil=now() + 90,
            authority=False,
            capabilities=dict(send=True, delegate=True, clear=True),
            **{k: c[k] for k in ("chainId", "registry", "proxy", "nesp", "delegate")},
        )
        intent.update(
            agreement="TEST-price", mode="selected", sellerId=22, sellerProof=proof
        )
        c["trustedSeller"] = deepcopy(proof)
    if action in ("approve", "create"):
        intent.update(contractor=ZERO)
    if action == "approveBond":
        c["bondToken"] = intent["bondToken"] = BOND
        reader.order["bondToken"] = BOND
    if action in ("approve", "clearApproval"):
        c["token"] = intent["token"] = BOND
    p = run(reader, action, actor, **intent)
    b = wrap(c, action, intent, p)
    return c, b


@pytest.fixture
def r(monkeypatch):
    monkeypatch.setattr(model, "CORE", CODE)
    return Reader()


@pytest.mark.parametrize(
    "action,actor,stage,extras",
    [
        ("create", B, 0, {}),
        ("assign", B, 0, {}),
        ("approve", B, 0, {}),
        ("clearApproval", B, 0, {}),
        ("approveBond", S, 0, {}),
        ("accept", S, 0, {}),
        ("fund", B, 0, {}),
        ("cancel", B, 0, {}),
        ("setBurn", B, 0, {}),
        ("pay", B, 1, dict(expectedPhase=1)),
        ("markReady", S, 1, {}),
        ("raiseDispute", B, 2, {}),
        ("extendDue", B, 1, dict(seconds=12)),
        ("extendReview", S, 2, dict(seconds=22)),
        ("increasePrice", B, 1, dict(amount=1)),
        ("increaseBond", S, 1, dict(expectedQ=800, amount=4)),
        ("returnPrice", S, 1, dict(amount=7)),
        ("releaseBond", B, 1, dict(expectedQ=800, releaseAmount=2)),
        ("propose", B, 1, dict(x=7000, y=20)),
        ("acceptProposal", S, 2, dict(x=7000, y=20)),
        ("withdrawProposal", B, 3, dict(x=7000, y=20)),
        ("lateRefund", B, 9, {}),
        ("timeoutDelivery", R, 10, {}),
        ("timeoutSettle", R, 11, {}),
        ("timeoutForfeit", R, 12, {}),
        ("recordEvidence", B, 1, dict(note={"content": "TEST"})),
        ("revoke", S, 0, dict(nonce=BLOCK)),
    ],
)
def test_review_actions(r, action, actor, stage, extras):
    if stage:
        active(r, {9: 1, 10: 1, 11: 2, 12: 3}.get(stage, stage))
    if stage == 9:
        r.order.update(startTime=40)
    if stage == 10:
        r.order.update(startTime=20)
    if stage == 11:
        r.order.update(startTime=25, readyAt=30)
    if stage == 12:
        r.order.update(startTime=10, readyAt=15, disputeStart=20)
    if action in ("withdrawProposal", "acceptProposal"):
        r.offer = dict(maker=B, x=7000, y=20)
    if action in ("setBurn", "withdrawProposal", "acceptProposal", "propose"):
        extras = dict(extras, expectedTermsHash=observe(r))
    c, b = fixture(action, actor, r, **extras)
    validate(c, b, permit(b))
    changed = deepcopy(b)
    changed["step"]["valueWei"] += 1
    changed["preview"]["calls"][0]["value"] = hex(changed["step"]["valueWei"])
    with pytest.raises(ValueError):
        validate(c, changed, permit(changed))
    changed = deepcopy(b)
    data = changed["step"]["data"]
    # Change one encoded argument on both surfaces, leaving the intent untouched.
    data = data[:-1] + ("1" if data[-1] == "0" else "0")
    changed["preview"]["calls"][0]["data"] = changed["step"]["data"] = data
    with pytest.raises(ValueError):
        validate(c, changed, permit(changed))


@pytest.mark.parametrize("action", ["publish", "registerIdentity"])
def test_identity_public_intent(action):
    from ravenport.market.listings import REGISTRATION, digest as keccak_bytes
    from ravenport.common import canonical

    c, _ = ready("withdraw", 31337)
    c.update(registry=REG)
    d = dict(publicConsent=True, agentURI="urn:example:TEST-public-intent")
    p = dict(
        action=action,
        wallet=c["wallet"],
        proxy=c["proxy"],
        nesp=c["nesp"],
        chainId=31337,
        version=36,
        broadcast=False,
        authorized=False,
        observedAt=now(),
    )
    if action == "publish":
        profile = dict(
            type=REGISTRATION,
            name="TEST",
            description="TEST synthetic",
            registrations=[dict(agentId=51, agentRegistry=f"eip155:31337:{REG}")],
        )
        d.update(profileText=canonical(profile), agentId=51)
        h = keccak_bytes(d["profileText"].encode())
        p.update(registry=REG, contentHash=h, agentId=51)
        tx = call(
            c["proxy"],
            "publish",
            ["address", "uint256", "bytes32"],
            [REG, 51, bytes.fromhex(h[2:])],
        )
    else:
        tx = call(REG, "register", ["string"], [d["agentURI"]])
    p["calls"] = [tx]
    b = wrap(c, action, d, p)
    validate(c, b, permit(b))
    d["publicConsent"] = False
    with pytest.raises(ValueError):
        validate(c, b, permit(b))


def test_registration_and_retry(r):
    from .test_burn import BurnReader

    r.fields["registration(address,uint256)"] = enc(
        "bytes32 address bool uint256", bytes(32), ZERO, False, 0
    )
    c, b = fixture("register", B, r, agentId=7)
    validate(c, b, permit(b))
    b["intent"]["agentId"] = 8
    with pytest.raises(ValueError):
        validate(c, b, permit(b))
    x = BurnReader()
    x.order.update(policy=2, escrow=0, state=5)
    x.legs[True] = (12, 0)
    x.simulation = enc("bool", False)
    c, b = fixture(
        "retryBurn", B, x, asset=ZERO, policy=2, expectedPending=12, fromBond=True
    )
    validate(c, b, permit(b))
    b["intent"]["fromBond"] = False
    with pytest.raises(ValueError):
        validate(c, b, permit(b))


@pytest.mark.parametrize("chain", [84532, 8453])
def test_secondary_and_positive_l1_required(chain):
    c, b = ready("withdraw", chain)
    for changes in (
        dict(secondaryRpc=c["rpc"]),
        dict(secondaryRpc=URLS[31337]),
        dict(walletProfile="basic"),
        dict(providerSha256=wallet._CLI),
    ):
        changed = dict(c, **changes)
        b["scope"] = scope(changed)
        with pytest.raises(ValueError):
            validate(changed, b, permit(b))
    b["scope"] = scope(c)
    b["feeBounds"].update(l1MaxWei=0, totalMaxWei=800005)
    b["intent"]["l1MaxWei"] = 0
    with pytest.raises(ValueError):
        validate(c, b, permit(b))


@pytest.mark.parametrize(
    "field",
    [
        "agentId",
        "sellerOwner",
        "buyerId",
        "listingHash",
        "bondRequired",
        "policy",
        "expectedE",
        "consent",
        "dueSec",
        "minNet",
    ],
)
def test_seller_recheck_identity_and_bond(r, field):
    c, b = fixture("accept", S, r)
    validate(c, b, permit(b))
    current = b["intent"][field]
    b["intent"][field] = {"sellerOwner": B, "listingHash": BLOCK, "minNet": 150000}.get(
        field, current + 1 if type(current) is int else None
    )
    with pytest.raises(ValueError):
        validate(c, b, permit(b))


def test_listing_verified_bytes_and_atomic_terms(r):
    from .test_listing import offer
    from ravenport.port.issue36 import plan

    rpc, shared, profile, doc = offer(r, priceMode="negotiable")
    r.fields["registration(address,uint256)"] = enc(
        "bytes32 address bool uint256",
        model._reference(
            (0, shared["listingUri"], bytes.fromhex(shared["listingHash"][2:]))
        ),
        REG,
        False,
        7,
    )
    preview = plan(
        rpc,
        dict(shared, wallet=S, action="accept", orderId=1),
        profile_bytes=profile,
        listing_bytes=doc,
    )
    c = {k: v for k, v in shared.items() if k in planning.ROUTE_FIELDS}
    c.update(
        wallet=S,
        local=True,
        index=0,
        walletName="TEST-seller",
        rpc=URLS[31337],
        walletProfile="ows-pipe",
        providerSha256=RELEASE_CANDIDATE,
    )
    d = {k: v for k, v in shared.items() if k not in planning.ROUTE_FIELDS}
    d.update(orderId=1, listingText=doc.decode(), profileText=profile.decode())
    body = wrap(c, "accept", d, preview)
    assert validate(c, body, permit(body)) is None
    for key in ("profileText", "listingText"):
        bad = dict(body, intent=dict(d, **{key: d[key] + " "}))
        with pytest.raises(ValueError):
            validate(c, bad, permit(bad))


@pytest.mark.parametrize("mode", ["bounty", "selected"])
def test_buyer_gate(r, mode):
    c, b = fixture("create", B, r)
    if mode == "bounty":
        b["intent"].update(
            mode=mode, listingKind=1, prefundConsent=True, exitTerms="TEST cancellation"
        )
        for key in ("sellerOwner", "sellerId", "sellerProof"):
            del b["intent"][key]
        validate(c, b, permit(b))
        b["intent"]["prefundConsent"] = False
    else:
        validate(c, b, permit(b))
        b["intent"]["sellerProof"]["capabilities"]["clear"] = False
    with pytest.raises(ValueError):
        validate(c, b, permit(b))
