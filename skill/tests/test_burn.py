"""TEST #36 offline rights, stale decisions and attempt accounting with synthetic observations."""

import pytest
from eth_abi import decode

from ravenport.port.issue36 import confirm_effect, protocol, plan
from .test_preview import (
    BASE,
    B,
    S,
    R,
    N,
    BOND,
    ZERO,
    Reader,
    CODE,
    run,
    enc,
    receipt,
    sel,
)
from .test_transitions import active, core_event, observe


class BurnReader(Reader):
    def __init__(self):
        super().__init__()
        self.legs = {}
        self.after_legs = {}
        self.header = {}

    def __call__(self, method, *args):
        if method == "eth_call":
            tx, block = args
            for idx, name in enumerate(("pendingBurn", "sentBurn")):
                if tx["data"][:10] == sel(name + "(uint256,address,bool)"):
                    ident, asset, side = decode(
                        ["uint256", "address", "bool"], bytes.fromhex(tx["data"][10:])
                    )
                    assert (
                        ident == 1
                        and asset == self.order["bondToken" if side else "token"]
                    )
                    legs = self.after_legs if block == "0x2" else self.legs
                    return enc("uint256", legs.get(side, (0, 0))[idx])
        result = super().__call__(method, *args)
        if method == "eth_getBlockByNumber" and args[0] == "0x2":
            result.update(self.header)
        return result


@pytest.fixture
def reader(monkeypatch):
    monkeypatch.setattr(protocol, "CORE", CODE)
    return BurnReader()


@pytest.mark.parametrize("phase", [0, 1, 2, 3, 4, 5, 6, 8, 9, 10, 11, 12])
@pytest.mark.parametrize("who", [B, S, R])
def test_switch_rights_and_clock(reader, phase, who):
    r = reader
    if phase:
        active(r, {9: 1, 10: 1, 11: 2, 12: 3}.get(phase, phase))
    if phase in (9, 10):
        r.order.update(startTime=40 if phase == 9 else 20)
    if phase == 11:
        r.order.update(startTime=25, readyAt=30)
    if phase == 12:
        r.order.update(startTime=10, readyAt=15, disputeStart=20)
    r.paused = True
    allowed = (phase == 0 and who == B) or (
        phase in (1, 2, 3, 9, 10, 11, 12) and who in (B, S)
    )
    initial = run(r, "inspect", who)
    assert initial["phase"] == phase
    assert ("setBurn" in initial["followup"]["candidates"]) == allowed
    before = observe(r)
    if not allowed:
        with pytest.raises(ValueError):
            run(r, "setBurn", who, expectedTermsHash=before)
        assert not r.preflights
        return
    p = run(r, "setBurn", who, expectedTermsHash=before)
    expected = sel("setBurn(uint256,bytes32)") + enc("uint256", 1)[2:] + before[2:]
    assert p["calls"] == [dict(to=N, data=expected, value="0x0")]
    assert not p["broadcast"] and not p["authorized"]
    r.order.update(policy=2, revision=r.order["revision"] + 1)
    new = run(r, "inspect", who)
    assert (new["phase"], new["deadline"]) == (phase, initial["deadline"])
    assert "setBurn" not in new["followup"]["candidates"]
    assert new["termsHash"] != before
    with pytest.raises(ValueError):
        run(r, "setBurn", who, expectedTermsHash=observe(r))


@pytest.mark.parametrize("expired", [False, True])
def test_set_burn_clears_proposal(reader, expired):
    r = active(reader)
    if expired:
        r.order["startTime"] = 20
    r.offer = dict(maker=B, x=33, y=77)
    old = observe(r)
    p = run(r, "setBurn", S, expectedTermsHash=old)
    assert p["commitmentVerified"] == (not expired)
    r.after = dict(r.order, revision=10, policy=2)
    logs = [
        core_event(
            "ProposalCleared(uint256,uint256,uint8)", 0, enc("uint256 uint8", 9, 2)
        ),
        revised(1, 2, S),
        core_event("ForfeitPolicySet(uint256,uint8)", 2, enc("uint8", 2)),
    ]
    assert confirm_effect(r, receipt(S, N, logs), p) == 1
    with pytest.raises(ValueError):
        confirm_effect(r, receipt(S, N, logs[1:]), p)
    r.order, r.offer = r.after, protocol.empty_proposal()
    for act in ("propose", "acceptProposal", "withdrawProposal", "setBurn"):
        with pytest.raises(ValueError):
            run(r, act, S, expectedTermsHash=old, x=33, y=77)


def test_old_commitments_rejected(reader):
    r = reader
    before = observe(r)
    previous = run(r)
    r.order.update(revision=2, policy=2)
    for args in (
        dict(policy=2, expectedTermsHash=before),
        dict(policy=1),
        dict(policy=2, expectedRevision=1),
    ):
        with pytest.raises(ValueError):
            run(r, **args)
    assert (
        run(r, policy=2, expectedTermsHash=observe(r))["commitment"]
        != previous["commitment"]
    )
    active(r)
    old = run(r, "increasePrice", B, amount=100, policy=2)["exposureHash"]
    r.order["policy"] = 1
    with pytest.raises(ValueError):
        run(r, "increasePrice", B, amount=100, expectedExposureHash=old)


def revised(idx, code, caller):
    return core_event(
        "Revised(uint256,uint256,uint8,address)",
        idx,
        enc("uint256 uint8 address", 10, code, caller),
    )


def closed(idx, stage, code, caller):
    return core_event(
        "Closed(uint256,uint8,uint8,address)",
        idx,
        enc("uint8 uint8 address", stage, code, caller),
    )


def attempt(idx, side, amount, sent, asset=ZERO):
    name = "BurnDelivered" if sent else "BurnPending"
    return core_event(
        name + "(uint256,address,bool,uint256)",
        idx,
        enc("uint256", amount),
        enc("address", asset),
        enc("bool", side),
    )


def outcome(sent, amount):
    return (0, amount) if sent else (amount, 0)


@pytest.mark.parametrize(
    "price_sent,bond_sent", [(False, False), (True, True), (False, True), (True, False)]
)
@pytest.mark.parametrize("asset", [ZERO, BOND])
def test_two_leg_closure(reader, price_sent, bond_sent, asset):
    r = active(reader, 3)
    r.order.update(policy=2, startTime=10, readyAt=15, disputeStart=20, bondToken=asset)
    p = run(r, "timeoutForfeit", R, policy=2)
    assert p["allocation"]["fee"] == 0
    assert p["allocation"]["destination"] == protocol.BURN_SINK
    r.after = dict(r.order, revision=10, state=5, escrow=0, bond=0)
    r.after_legs = {False: outcome(price_sent, 150000), True: outcome(bond_sent, 800)}
    logs = [
        revised(0, 15, R),
        closed(1, 5, 15, R),
        attempt(2, False, 150000, price_sent),
        attempt(3, True, 800, bond_sent, asset),
    ]
    assert confirm_effect(r, receipt(R, N, logs), p) == 1
    for altered in (
        logs[:-1],
        logs + [attempt(4, True, 800, bond_sent, asset)],
        logs[:2] + [attempt(2, False, 150000, not price_sent), logs[-1]],
        logs[:3] + [attempt(3, False, 800, bond_sent, asset)],
    ):
        with pytest.raises(ValueError):
            confirm_effect(r, receipt(R, N, altered), p)
    r.after_legs[True] = outcome(bond_sent, 799)
    with pytest.raises(ValueError):
        confirm_effect(r, receipt(R, N, logs), p)


@pytest.mark.parametrize("bond", [0, 800])
@pytest.mark.parametrize(
    "action,code,actor,start",
    [("lateRefund", 24, B, 40), ("timeoutDelivery", 18, R, 20)],
)
def test_delivery_refund_no_price_burn(reader, bond, action, code, actor, start):
    r = active(reader)
    r.order.update(policy=2, bond=bond, startTime=start)
    p = run(r, action, actor, policy=2)
    r.after = dict(r.order, revision=10, state=8, escrow=0, bond=0)
    r.after_legs[True] = outcome(False, bond)
    refund = core_event(
        "BalanceCredited(uint256,address,address,uint256,uint8)",
        1,
        enc("address uint256 uint8", ZERO, 150000, 1),
        enc("address", B),
    )
    logs = [revised(0, code, actor), refund, closed(2, 8, code, actor)]
    if bond:
        logs.append(attempt(3, True, bond, False))
    assert confirm_effect(r, receipt(actor, N, logs), p) == 1
    r.after_legs[False] = (150000, 0)
    with pytest.raises(ValueError):
        confirm_effect(r, receipt(actor, N, logs), p)


@pytest.mark.parametrize(
    "side,simulated,sent",
    [(s, p, q) for s in (False, True) for p in (False, True) for q in (False, True)],
)
def test_retry_independent_of_simulation(reader, side, simulated, sent):
    r = reader
    r.order.update(state=5, policy=2, escrow=0)
    r.after = dict(r.order)
    r.legs = {side: (800, 0), not side: (0, 80)}
    r.after_legs = {**r.legs, side: outcome(sent, 800)}
    r.simulation = enc("bool", simulated)
    r.paused = True
    inspect = run(r, "inspect", R)
    assert inspect["followup"]["candidates"] == ["retryBurn"] and not inspect["calls"]
    args = dict(asset=ZERO, fromBond=side, expectedPending=800, policy=2)
    p = run(r, "retryBurn", R, **args)
    assert p["simulatedDelivery"] is simulated
    assert (
        p["calls"][0]["data"]
        == sel("retryBurn(uint256,address,bool)")
        + enc("uint256 address bool", 1, ZERO, side)[2:]
    )
    logs = [attempt(0, side, 800, sent)]
    tx = receipt(R, N, logs)
    assert confirm_effect(r, tx, p) == 1
    for override in (
        dict(policy=1),
        dict(expectedTermsHash=CODE),
        dict(expectedRevision=0),
        dict(asset=BOND),
        dict(fromBond=not side),
        dict(fromBond=int(side)),
        dict(expectedPending=0),
        dict(expectedPending=801),
        dict(sink=ZERO),
    ):
        with pytest.raises(ValueError):
            run(r, "retryBurn", R, **(args | override))
    with pytest.raises(ValueError):
        confirm_effect(r, receipt(R, N, [attempt(0, side, 800, not sent)]), p)
    r.after_legs[not side] = (0, 81)
    with pytest.raises(ValueError):
        confirm_effect(r, tx, p)
    r.legs[side] = (0, 800)
    with pytest.raises(ValueError):
        run(r, "retryBurn", R, **args)
    r.legs[side] = (800, 800)
    with pytest.raises(ValueError):
        run(r, "inspect", B)


def test_version_and_destination(reader):
    r = reader
    for fn, arg in [
        ("VERSION()", enc("uint256", 33)),
        ("BURN_SINK()", enc("address", S)),
    ]:
        r.fields = {fn: arg}
        with pytest.raises(ValueError):
            run(r, "inspect")
    r.fields = {}
    for act in ("policy", "setForfeitPolicy", "deliverBurn", "setBurn"):
        with pytest.raises(ValueError):
            run(r, act, B)
    with pytest.raises(ValueError):
        run(r, "inspect", version=33)
    assert not r.preflights


@pytest.mark.parametrize(
    "change,ok",
    [
        (dict(timestamp="0x32"), True),
        (dict(timestamp="0x31"), False),
        (dict(parentHash="0x" + "01" * 32), False),
    ],
)
def test_same_second_next_block(reader, change, ok):
    r = reader
    p = run(r, "setBurn", B, expectedTermsHash=observe(r))
    r.after = dict(r.order, revision=2, policy=2)
    logs = [
        core_event(
            "Revised(uint256,uint256,uint8,address)",
            0,
            enc("uint256 uint8 address", 2, 2, B),
        ),
        core_event("ForfeitPolicySet(uint256,uint8)", 1, enc("uint8", 2)),
    ]
    r.header.update(change)
    if ok:
        assert confirm_effect(r, receipt(B, N, logs), p) == 1
    else:
        with pytest.raises(ValueError):
            confirm_effect(r, receipt(B, N, logs), p)


@pytest.mark.parametrize(
    "action,actor,stage,change,extra",
    [
        ("fund", B, 0, {}, {}),
        ("cancel", B, 0, {}, {}),
        ("increasePrice", B, 1, {}, {"amount": 10}),
        ("increaseBond", S, 1, {}, {"amount": 70, "expectedQ": 800}),
        ("releaseBond", B, 1, {}, {"amount": 50, "expectedQ": 800}),
        ("returnPrice", S, 1, {}, {"amount": 101}),
        ("pay", B, 1, {}, {"expectedPhase": 1}),
        ("lateRefund", B, 1, {"startTime": 40}, {}),
        ("timeoutDelivery", R, 1, {"startTime": 20}, {}),
        ("timeoutSettle", R, 2, {"startTime": 25, "readyAt": 30}, {}),
        (
            "timeoutForfeit",
            R,
            3,
            {"startTime": 10, "readyAt": 15, "disputeStart": 20},
            {},
        ),
    ],
)
def test_explicit_expectations_cannot_be_refreshed(
    reader, action, actor, stage, change, extra
):
    r = active(reader, stage) if stage else reader
    r.order.update(change)
    before = dict(
        policy=1, expectedTermsHash=observe(r), expectedRevision=r.order["revision"]
    )
    r.order.update(policy=2, revision=r.order["revision"] + 1)
    current = dict(
        policy=2, expectedTermsHash=observe(r), expectedRevision=r.order["revision"]
    )
    status = run(r, "inspect", actor, **before)
    assert status["staleFields"] == ["policy", "expectedRevision", "expectedTermsHash"]
    assert status["order"] == r.order and not status["calls"]
    for key in before:
        with pytest.raises(ValueError, match=key):
            run(r, action, actor, **extra, **(current | {key: before[key]}))
    assert not r.preflights
    good = run(r, action, actor, **extra, **current)
    intent = dict(BASE, action=action, wallet=actor, **extra)
    intent.pop("policy")
    assert plan(r, intent)["calls"] == good["calls"]


@pytest.mark.parametrize("action", ["create", "approve"])
@pytest.mark.parametrize(
    "constraint",
    [dict(policy=2), dict(expectedRevision=1), dict(expectedTermsHash=CODE)],
)
def test_default_only_before_creation(reader, action, constraint):
    with pytest.raises(ValueError, match="new order starts"):
        run(reader, action, B, token=BOND, **constraint)
    assert not reader.preflights
