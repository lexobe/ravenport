"""TEST joint-block checks. No transport or wallet exists in this fixture."""

from copy import deepcopy
from types import SimpleNamespace

import pytest
from eth_abi import encode
from ravenport import execution
from .test_preview import S, B, N, REG, ZERO, REF, BASE, BOND


def fixture(action):
    p = dict(
        orderId=1,
        order=dict(token=ZERO, bondToken=BOND, bondRequired=800),
        previousURI="urn:example:TEST",
        firstOrderId=2,
    )
    p.update(buyerId=7, listingDigest="0x" + REF.hex(), buyerOwnerAtPlan=B, increment=1)
    who = S if action in ("approveBond", "accept", "publish", "delegate") else B
    raw = deepcopy(BASE)
    raw.update(agentId=22 if who == S else 7, agentURI=p["previousURI"])
    state = dict(
        code=REF,
        buyerId=7,
        bound=False,
        seller=S,
        buyer=B,
        balance=800,
        allowance=800,
        first=2,
        uri=p["previousURI"],
    )
    if action == "register":
        state.update(code=bytes(32), buyerId=0)

    def view(contract, method, layout, values, returns="address"):
        if method == "ownerOf":
            assert contract == REG
            return [state["buyer"] if values == [7] else state["seller"]]
        assert contract == BOND and returns == "uint256"
        return [state[{"balanceOf": "balance", "allowance": "allowance"}[method]]]

    snap = SimpleNamespace(
        view=view,
        core=N,
        p={"registry": REG},
        tag="0x1",
        registration=lambda _: (
            state["code"],
            REG if state["buyerId"] else ZERO,
            state["bound"],
            state["buyerId"],
        ),
        fee=lambda *_: (None, 10, state["first"]),
        r=lambda *_: "0x" + encode(["string"], [state["uri"]]).hex(),
    )
    return snap, dict(action=action, intent=raw, preview=p, step={"sender": who}), state


@pytest.mark.parametrize(
    "action,key,changed",
    [
        ("register", "code", REF),
        ("register", "buyer", S),
        ("register", "buyerId", 7),
        ("assign", "buyerId", 6),
        ("assign", "buyer", S),
        ("assign", "first", 3),
        ("approveBond", "seller", B),
        ("approveBond", "balance", 799),
        ("delegate", "buyer", S),
        ("delegate", "buyerId", 8),
        ("delegate", "code", bytes([1]) * 32),
        ("accept", "buyer", S),
        ("approveBond", "buyer", S),
        ("fund", "buyerId", 8),
        ("fund", "code", bytes(32)),
        ("fund", "bound", True),
        ("delegate", "bound", True),
        ("delegate", "code", bytes(32)),
        ("accept", "code", bytes(32)),
        ("accept", "seller", B),
        ("accept", "bound", True),
        ("accept", "allowance", 801),
        ("accept", "allowance", 799),
        ("accept", "balance", 799),
        ("publish", "uri", "urn:example:other"),
        ("publish", "seller", B),
    ],
)
def test_stop_on_new_observation(action, key, changed):
    reader, body, fields = fixture(action)
    execution.current_business(reader, body)
    fields[key] = changed
    with pytest.raises(ValueError):
        execution.current_business(reader, body)


@pytest.mark.parametrize(
    "change",
    [
        {"buyerId": 8},
        {"buyerId": True},
        {"listingKind": 1},
        {"listingUri": "urn:other"},
        {"listingHash": "0x" + "39" * 32},
        {"listingHash": None},
    ],
)
def test_explicit_binding_matches_before_account_access(change, monkeypatch):
    from .test_preview import CODE, model

    monkeypatch.setattr(model, "CORE", CODE)
    from .test_planning import context, SessionStub
    from ravenport import planning

    c, d, r = context(84532)
    d.update(
        {
            k: BASE[k]
            for k in (
                "orderId",
                "agentId",
                "buyerId",
                "listingUri",
                "listingHash",
                "listingKind",
            )
        }
    )
    session = SessionStub()
    before = planning.prepare(c, r, "delegate", d, session=session)
    assert before["preview"]["buyerId"] == d["buyerId"]
    assert before["preview"]["listingDigest"] == "0x" + REF.hex()
    assert session.calls == 1
    if change.get("listingHash", 1) is None:
        del d["listingHash"]
    else:
        d.update(change)
    with pytest.raises(ValueError):
        planning.prepare(c, r, "delegate", d, session=session)
    assert session.calls == 1
