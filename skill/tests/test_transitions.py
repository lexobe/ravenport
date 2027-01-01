"""TEST #36, real ABI encoding with synthetic observations. No node, authorizations or funds."""

import pytest
from eth_abi import encode, decode
from eth_utils import keccak

from .test_preview import (
    B,
    S,
    N,
    R,
    ZERO,
    CODE,
    BOND,
    Reader,
    run,
    enc,
    event,
    receipt,
    sel,
)
from ravenport.port.issue36 import protocol as m
from ravenport.port.issue36 import confirm_effect, terms_hash
from ravenport.port.issue36.receipts import _effects


@pytest.fixture
def reader(monkeypatch):
    monkeypatch.setattr(m, "CORE", CODE)
    return Reader()


def active(r, state=1):
    r.order.update(
        startTime=45,
        readyAt=47 if state >= 2 else 0,
        disputeStart=48 if state == 3 else 0,
        state=state,
        revision=9,
        bond=800,
    )
    return r


def observe(r):
    return terms_hash(31337, N, 1, r.order, r.offer)


def submit(r, who, action, x, y):
    return run(r, action, who, expectedTermsHash=observe(r), x=x, y=y)


def core_event(name, index, data, *extra):
    return event(N, name, index, [enc("uint256", 1), *extra], data)


def test_creation(reader):
    p = run(reader, "create", B)
    t = p["calls"][0]
    assert len(m.ORDER.split()) == 22 and t["data"][:10] == sel(
        f"createAndDeposit({m.TERMS},uint256)"
    )
    terms, amount = decode([m.TERMS, "uint256"], bytes.fromhex(t["data"][10:]))
    assert terms == (ZERO, ZERO, 10, 20, 30, R, 10, ZERO, 800, 40, 50, 7)
    assert amount == 150000
    o = p["initial"]
    assert o["revision"] == 1
    logs = [
        core_event(
            "OrderCreated(uint256,address,bytes32)",
            0,
            terms_hash(31337, N, 1, o),
            enc("address", B),
        ),
        core_event("ForfeitPolicySet(uint256,uint8)", 1, enc("uint8", 1)),
        core_event(
            "EscrowDeposited(uint256,address,uint256,uint256)",
            2,
            enc("uint256 uint256", amount, amount),
            enc("address", B),
        ),
        core_event(
            "Revised(uint256,uint256,uint8,address)",
            3,
            enc("uint256 uint8 address", 2, 0, B),
        ),
    ]
    reader.after = dict(o, revision=2, escrow=amount)
    assert confirm_effect(reader, receipt(B, N, logs), p) == 1
    with pytest.raises(ValueError):
        confirm_effect(reader, receipt(B, N, logs[:-1]), p)


@pytest.mark.parametrize(
    "due,rev,mask", [(0, 0, 1), (40, 0, 3), (0, 50, 5), (40, 50, 7)]
)
def test_consent_exact(reader, due, rev, mask):
    args = dict(maxDueSec=due, maxRevSec=rev, amount=0)
    p = run(reader, "create", B, **args, consent=mask)
    assert p["calls"][0]["data"][:10] == sel(f"createOrder({m.TERMS})")
    assert p["initial"]["consent"] == mask
    for invalid in [0, mask ^ 2, mask ^ 4, mask | 8, None, True]:
        with pytest.raises(ValueError):
            run(reader, "create", B, **args, consent=invalid)


@pytest.mark.parametrize("stage", [1, 2, 3])
@pytest.mark.parametrize(
    "action,actor,wrong,bond,raises",
    [
        ("increasePrice", B, S, False, True),
        ("returnPrice", S, B, False, False),
        ("increaseBond", S, B, True, True),
        ("releaseBond", B, S, True, False),
    ],
)
def test_balance_actions(reader, stage, action, actor, wrong, bond, raises):
    r = active(reader, stage)
    r.offer = dict(maker=B, x=5000, y=3)
    params = dict(amount=40, expectedQ=800)
    p = run(r, action, actor, **params)
    t = p["calls"][0]
    middle = "bytes32" if raises else "uint256"
    assert t["data"][:10] == sel(f"{action}(uint256,{middle},uint256)")
    assert int(t["value"], 16) == (40 if raises else 0)
    new, events = _effects(p, 51)
    expected = dict(r.order, revision=10)
    expected["bond" if bond else "escrow"] += 40 if raises else -40
    assert new == expected
    assert any(
        v[1] == sel_full("ProposalCleared(uint256,uint256,uint8)") for v in events
    )
    for changes in (dict(amount=0), dict(expectedQ=0) if bond else dict(expectedE=0)):
        with pytest.raises(ValueError):
            run(r, action, actor, **(params | changes))
    with pytest.raises(ValueError):
        run(r, action, wrong, **params)
    r.paused = True
    if raises:
        with pytest.raises(ValueError):
            run(r, action, actor, **params)
    else:
        run(r, action, actor, **params)


def sel_full(signature):
    return "0x" + keccak(text=signature).hex()


def test_exact_token_approval(reader):
    r = active(reader)
    r.order["bondToken"] = BOND
    r.allowance = 30
    p = run(r, "increaseBond", S, bondToken=BOND, amount=30, expectedQ=800)
    assert p["calls"][0]["value"] == "0x0"
    for amt in (29, 31):
        r.allowance = amt
        with pytest.raises(ValueError):
            run(r, "increaseBond", S, bondToken=BOND, amount=30, expectedQ=800)


def test_zero_balances_stay_active(reader):
    r = active(reader)
    for action, actor, amount in [("returnPrice", S, 150000), ("releaseBond", B, 800)]:
        p = run(r, action, actor, amount=amount, expectedQ=800)
        r.order, _ = _effects(p, 51)
    assert r.order["state"] == 1 and r.order["escrow"] == r.order["bond"] == 0
    assert "increasePrice" in run(r, "inspect", B)["followup"]["candidates"]
    assert not submit(r, B, "propose", 0, 0)["allocation"]["paidSale"]
    p = run(r, "increasePrice", B, expectedE=0, amount=100)
    assert p["exposure"]["reviewExpiry"]["gross"] == 100
    for old in ("collect", "cancel", "timeoutRelease", "decrease", "increase"):
        with pytest.raises(ValueError):
            run(r, old, S)


def test_independent_receipt(reader):
    r = active(reader)
    old = observe(r)
    r.offer = dict(maker=S, x=17, y=0)
    r.order.update(bond=900, revision=11)
    with pytest.raises(ValueError, match="Stale order fields"):
        run(r, "pay", B, expectedPhase=1, expectedTermsHash=old)
    assert not r.preflights
    p = run(r, "pay", B, expectedPhase=1)
    assert p["allocation"]["sellerBond"] == 900 and p["allocation"]["gross"] == 150000
    assert p["calls"][0]["data"][:10] == sel("settle(uint256,uint8,uint256)")
    with pytest.raises(ValueError):
        run(r, "pay", B, expectedPhase=2)
    with pytest.raises(ValueError):
        run(r, "pay", S, expectedPhase=1)


@pytest.mark.parametrize("maker,other", [(B, S), (S, B)])
def test_proposal_aba(reader, maker, other):
    r = active(reader)
    old = observe(r)
    for actor, x in [(maker, 60), (other, 70), (maker, 60)]:
        p = submit(r, actor, "propose", x, 5)
        r.order, _ = _effects(p, 51)
        r.offer = dict(maker=actor, x=x, y=5)
        if r.order["revision"] == 10:
            first = observe(r)
    for act, who in [
        ("acceptProposal", other),
        ("withdrawProposal", maker),
        ("propose", other),
    ]:
        for stale in (old, first):
            with pytest.raises(ValueError):
                run(r, act, who, expectedTermsHash=stale, x=60, y=5)
    for who, act in [
        (maker, "acceptProposal"),
        (other, "withdrawProposal"),
        (R, "propose"),
    ]:
        with pytest.raises(ValueError):
            submit(r, who, act, 60, 5)
    for x, y in [(150001, 0), (1, 801)]:
        with pytest.raises(ValueError):
            submit(r, maker, "propose", x, y)
    p = submit(r, maker, "withdrawProposal", 60, 5)
    assert _effects(p, 51)[0] == dict(r.order, revision=13)
    assert (
        submit(r, other, "acceptProposal", 60, 5)["allocation"]["buyerCompensation"]
        == 5
    )


def test_confirmation_exact_credits(reader):
    r = active(reader)
    r.order.update(escrow=100000, bond=20000, bondToken=BOND, recipient=B)
    r.offer = dict(maker=S, x=60000, y=5000)
    p = submit(r, B, "acceptProposal", 60000, 5000)
    assert p["allocation"] == dict(
        priceAsset=ZERO,
        bondAsset=BOND,
        gross=60000,
        fee=60,
        sellerProceeds=59940,
        buyerRefund=40000,
        buyerCompensation=5000,
        sellerBond=15000,
        paidSale=True,
    )

    def credit(k, who, asset, n, kind):
        return core_event(
            "BalanceCredited(uint256,address,address,uint256,uint8)",
            k,
            enc("address uint256 uint8", asset, n, kind),
            enc("address", who),
        )

    logs = [
        core_event(
            "ProposalCleared(uint256,uint256,uint8)", 0, enc("uint256 uint8", 9, 22)
        ),
        core_event(
            "Revised(uint256,uint256,uint8,address)",
            1,
            enc("uint256 uint8 address", 10, 22, B),
        ),
        credit(2, B, BOND, 5000, 4),
        core_event(
            "Settlement(uint256,uint256,uint256,uint256)",
            3,
            enc("uint256 uint256 uint256", 60000, 5000, 60),
        ),
        credit(4, B, ZERO, 40000, 1),
        credit(5, S, ZERO, 59940, 0),
        credit(6, B, ZERO, 60, 2),
        credit(7, S, BOND, 15000, 3),
        core_event(
            "Closed(uint256,uint8,uint8,address)",
            8,
            enc("uint8 uint8 address", 4, 22, B),
        ),
    ]
    r.after = dict(r.order, revision=10, state=4, escrow=0, bond=0)
    assert confirm_effect(r, receipt(B, N, logs), p) == 1
    for index in range(len(logs)):
        with pytest.raises(ValueError):
            confirm_effect(r, receipt(B, N, logs[:index] + logs[index + 1 :]), p)
    r.after["bond"] = 1
    with pytest.raises(ValueError):
        confirm_effect(r, receipt(B, N, logs), p)


@pytest.mark.parametrize(
    "stage,start,phase,action,terminal",
    [
        (1, 40, 9, "lateRefund", 8),
        (1, 20, 10, "timeoutDelivery", 8),
        (2, 30, 11, "timeoutSettle", 4),
        (3, 20, 12, "timeoutForfeit", 5),
    ],
)
def test_expiry_with_hidden_proposal(reader, stage, start, phase, action, terminal):
    r = active(reader, stage)
    r.order[{1: "startTime", 2: "readyAt", 3: "disputeStart"}[stage]] = start
    r.offer = dict(maker=B, x=1, y=1)
    info = run(r, "inspect", B)
    assert (
        info["phase"] == phase
        and not info["commitmentVerified"]
        and info["proposal"]["maker"] == ZERO
    )
    with pytest.raises(ValueError):
        submit(r, S, "acceptProposal", 1, 1)
    p = run(r, action, B if phase == 9 else R)
    n, logs = _effects(p, 51)
    assert n["state"] == terminal and logs[0][1] == sel_full(
        "ProposalCleared(uint256,uint256,uint8)"
    )
    if phase == 9:
        with pytest.raises(ValueError):
            run(r, "cancel", B)
        assert run(r, "pay", B, expectedPhase=9)["allocation"]["gross"] == 150000


def test_proposed_indexed_maker_and_replacement(reader):
    r = active(reader)
    r.offer = dict(maker=B, x=0, y=0)
    p = submit(r, S, "propose", 5001, 15)
    logs = [
        core_event(
            "ProposalCleared(uint256,uint256,uint8)", 0, enc("uint256 uint8", 9, 21)
        ),
        core_event(
            "Revised(uint256,uint256,uint8,address)",
            1,
            enc("uint256 uint8 address", 10, 21, S),
        ),
        core_event(
            "Proposed(uint256,uint256,address,uint256,uint256)",
            2,
            enc("uint256 uint256 uint256", 10, 5001, 15),
            enc("address", S),
        ),
    ]
    r.after = dict(r.order, revision=10)
    r.after_offer = dict(maker=S, x=5001, y=15)
    assert confirm_effect(r, receipt(S, N, logs), p) == 1
    r.after_offer.update(y=16)
    with pytest.raises(ValueError):
        confirm_effect(r, receipt(S, N, logs), p)
    r.after_offer.update(y=15)
    logs[2]["topics"][-1] = enc("address", B)
    with pytest.raises(ValueError):
        confirm_effect(r, receipt(S, N, logs), p)


def test_bond_exposure_independent_encoding(reader):
    r = active(reader)
    o = r.order
    terms = keccak(
        encode(
            ["address"] * 5 + ["uint16", "uint8", "uint8"],
            [B, S, ZERO, ZERO, R, 10, 1, 7],
        )
    )
    times = keccak(
        encode(["uint48"] * 6 + ["uint8", "uint256"], [10, 20, 30, 20, 40, 50, 1, 55])
    )
    value = keccak(
        encode(
            [
                "uint256",
                "uint256",
                "address",
                "uint256",
                "bytes32",
                "bytes32",
                "bool",
                "uint256",
            ],
            [36, 31337, N, 1, terms, times, True, 800],
        )
    )
    p = run(r, "increaseBond", S, amount=100, expectedQ=800)
    assert p["exposureHash"] == "0x" + value.hex()
    assert p["exposure"]["disputeExpiry"]["bondForfeited"] == 900
    assert (
        m.exposure_hash(31337, N, 1, dict(o, escrow=0, revision=10), 1, True)
        == p["exposureHash"]
    )
    assert (
        m.exposure_hash(31337, N, 1, dict(o, dueSec=11), 1, True) != p["exposureHash"]
    )
    with pytest.raises(ValueError):
        run(
            r,
            "increaseBond",
            S,
            amount=100,
            expectedQ=800,
            expectedExposureHash="0x" + "00" * 32,
        )


@pytest.mark.parametrize(
    "action,wallet,stage,seconds,code",
    [
        ("extendDue", B, 1, 30, 4),
        ("extendReview", S, 1, 40, 5),
        ("extendReview", S, 2, 40, 5),
        ("markReady", S, 1, None, 6),
        ("raiseDispute", B, 2, None, 7),
    ],
)
def test_clocks_clear_without_money(reader, action, wallet, stage, seconds, code):
    r = active(reader, stage)
    r.offer = dict(maker=S, x=0, y=0)
    p = run(r, action, wallet, seconds=seconds)
    new, events = _effects(p, 51)
    assert new["choiceSec"] == 20 and new["escrow"] == 150000 and new["bond"] == 800
    assert new["revision"] == 10 and len(events) == 3
    assert events[0][-1] == encode(["uint256", "uint8"], [9, code])
    if seconds:
        with pytest.raises(ValueError):
            run(r, action, wallet, seconds=51)
    with pytest.raises(ValueError):
        run(r, action, S if wallet == B else B, seconds=seconds)


def test_hidden_proposal_timeout_receipt(reader):
    r = active(reader)
    r.order.update(startTime=20)
    r.offer = dict(maker=S, x=200, y=20)
    p = run(r, "timeoutDelivery", R)
    r.after = dict(r.order, state=8, escrow=0, bond=0, revision=10)
    assert p["allocation"]["buyerRefund"] == 150000
    logs = [
        core_event(
            "ProposalCleared(uint256,uint256,uint8)", 0, enc("uint256 uint8", 9, 18)
        ),
        core_event(
            "Revised(uint256,uint256,uint8,address)",
            1,
            enc("uint256 uint8 address", 10, 18, R),
        ),
        core_event(
            "BalanceCredited(uint256,address,address,uint256,uint8)",
            2,
            enc("address uint256 uint8", ZERO, 150000, 1),
            enc("address", B),
        ),
        core_event(
            "Closed(uint256,uint8,uint8,address)",
            3,
            enc("uint8 uint8 address", 8, 18, R),
        ),
        core_event(
            "PoolCredited(uint256,address,uint256,uint8,bool)",
            4,
            enc("uint256 uint8 bool", 800, 1, True),
            enc("address", ZERO),
        ),
    ]
    assert confirm_effect(r, receipt(R, N, logs), p) == 1
    with pytest.raises(ValueError):
        confirm_effect(r, receipt(R, N, logs[1:]), p)


def test_zero_gross_and_rounding(reader):
    r = active(reader)
    for x, fee in ((0, 0), (999, 0), (1000, 1)):
        p = submit(r, S, "propose", x, 800)
        assert p["allocation"]["fee"] == fee
        assert p["allocation"]["paidSale"] == (x > 0)
        assert p["allocation"]["buyerCompensation"] == 800
    r.order.update(escrow=0, bond=0)
    r.offer = dict(maker=B, x=0, y=0)
    p = submit(r, S, "acceptProposal", 0, 0)
    new, logs = _effects(p, 51)
    assert new["state"] == 4 and len(logs) == 4
    assert logs[-2][1] == sel_full("Settlement(uint256,uint256,uint256,uint256)")


def test_no_legacy_acceptance(reader):
    with pytest.raises(ValueError):
        run(reader, consent=1)
    with pytest.raises(ValueError):
        run(reader, consent=None)
    with pytest.raises(ValueError):
        run(reader, signature="0xab")
    with pytest.raises(ValueError):
        run(reader, nonce="0x" + "01" * 32)
    reader.fields["getOrder(uint256)"] = "0x" + "00" * (21 * 32)
    with pytest.raises(ValueError):
        run(reader)
