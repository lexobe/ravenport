"""TEST synthetic, in-memory observations. No signing, RPC network or public identities."""

import copy
import json

import pytest
from eth_abi import encode
from eth_utils import keccak

from ravenport.market.listings import digest
from ravenport.port import BOUND, ZERO

from ravenport.port.issue36 import (
    FIELDS,
    ORDER,
    accepted,
    confirm_acceptance,
    confirm_effect,
    plan,
    terms_hash,
)
from ravenport.port.issue36 import protocol as model
from ravenport.port.issue36.protocol import _reference, initial, phase_at


def addr(n):
    return "0x" + n.to_bytes(20, "big").hex()


def enc(types, *args):
    return "0x" + encode(types.split(), args).hex()


def sel(sig):
    return digest(sig.encode())[:10]


B, S, R, P, N, V, REG, IMPL, DELEGATE, PRICE, BOND = [addr(n) for n in range(128, 139)]
CODE = digest(b"TEST code")
TX = digest(b"TEST transaction")
BLOCK = digest(b"TEST anchor")
END = digest(b"TEST receipt")
HASH = digest(b"TEST work")
URI = "https://example.invalid/TEST-work"
REF = _reference((0, URI, bytes.fromhex(HASH[2:])))
BASE = dict(
    chainId=31337,
    proxy=P,
    nesp=N,
    validator=V,
    validatorHash=CODE,
    recipient=R,
    registry=REG,
    registryHash=CODE,
    implementation=IMPL,
    fromBlock=1,
    runtimeKeccak256=dict(proxy=CODE, implementation=CODE),
    noteImplementations=[IMPL],
    delegate=DELEGATE,
    delegateHash=CODE,
    amount=150000,
    expectedE=150000,
    escrow=150000,
    agreedPrice=150000,
    minNet=149850,
    token=ZERO,
    bondRequired=800,
    bondToken=ZERO,
    dueSec=10,
    revSec=20,
    disSec=30,
    maxDueSec=40,
    maxRevSec=50,
    policy=1,
    consent=7,
    wallet=B,
    client=B,
    contractor=S,
    sellerOwner=S,
    orderId=1,
    buyerRegistry=REG,
    buyerId=7,
    agentId=22,
    listingKind=0,
    listingUri=URI,
    listingHash=HASH,
    maxBps=10,
    bps=10,
)


def event(emitter, sig, idx, topics, data):
    return dict(
        address=emitter,
        topics=[digest(sig.encode()), *topics],
        data=data,
        logIndex=hex(idx),
        blockNumber="0x2",
        blockHash=END,
        transactionHash=TX,
    )


def receipt(sender, to, logs):
    return dict(
        status="0x1",
        blockNumber="0x2",
        blockHash=END,
        transactionHash=TX,
        to=to,
        logs=logs,
        **{"from": sender},
    )


def confirmation(o):
    logs = [
        event(
            P,
            "AgentBound(uint256,address,uint256,address,uint8,address,address)",
            7,
            [enc("uint256", 1), enc("address", REG), enc("uint256", 22)],
            enc("address uint8 address address", N, 1, S, S),
        )
    ]
    if o["bondRequired"]:
        logs.append(
            event(
                N,
                "BondDeposited(uint256,address,address,uint256)",
                8,
                [enc("uint256", 1), enc("address", S)],
                enc("address uint256", o["bondToken"], o["bondRequired"]),
            )
        )
    logs += [
        event(
            N,
            "Revised(uint256,uint256,uint8,address)",
            9,
            [enc("uint256", 1)],
            enc("uint256 uint8 address", o["revision"] + 1, 3, S),
        ),
        event(
            N,
            "PhaseStarted(uint256,uint8,uint256)",
            10,
            [enc("uint256", 1)],
            enc("uint8 uint256", 1, 61),
        ),
        event(
            N,
            "Exposure(uint256,uint8,uint256,uint256,uint8)",
            11,
            [enc("uint256", 1)],
            enc(
                "uint8 uint256 uint256 uint8",
                o["consent"],
                o["escrow"],
                o["bondRequired"],
                o["policy"],
            ),
        ),
        event(
            N,
            "Accepted(uint256,address,bytes32,uint256)",
            12,
            [enc("uint256", 1), enc("address", S)],
            terms_hash(31337, N, 1, o) + enc("uint256", 150000)[2:],
        ),
    ]
    return receipt(S, S, logs)


class Reader:
    def __init__(self):
        self.order = dict(initial(BASE), contractor=S, escrow=150000)
        self.after = None
        self.codes = {
            a: "0x" + b"TEST code".hex() for a in (P, N, V, REG, IMPL, DELEGATE)
        }
        self.codes[S] = "0xef0100" + DELEGATE[2:]
        self.slot = IMPL
        self.registry_slot = ZERO
        self.fields = {}
        self.upgrades = []
        self.balance = 1500000
        self.allowance = 0
        self.pending_allowance = 0
        self.reorg = False
        self.binding = True
        self.simulation = None
        self.paused = False
        self.preflights = []
        self.offer = model.empty_proposal()
        self.after_offer = model.empty_proposal()

    def __call__(self, method, *args):
        if method == "eth_chainId":
            return "0x7a69"
        if method == "eth_getBlockByNumber":
            end = args[0] == "0x2"
            return dict(
                number="0x2" if end else "0x1",
                hash=END if end or self.reorg and args[0] == "0x1" else BLOCK,
                parentHash=BLOCK,
                timestamp="0x33" if end else "0x32",
            )
        if method == "eth_getLogs":
            if args[0]["topics"][0] != BOUND:
                return self.upgrades
            if not self.binding:
                return []
            return [
                dict(
                    address=P,
                    topics=[
                        BOUND,
                        enc("uint256", 1),
                        enc("address", REG),
                        enc("uint256", 7),
                    ],
                    data=enc("address uint8 address address", N, 0, B, B),
                    blockHash=BLOCK,
                    logIndex="0x2",
                )
            ]
        assert args[-1] in ("0x1", "0x2")
        if method == "eth_getCode":
            return self.codes.get(args[0], "0x")
        if method == "eth_getStorageAt":
            return enc("address", self.slot if args[0] == P else self.registry_slot)
        if method == "eth_getBalance":
            return hex(self.balance)
        assert method == "eth_call"
        tx = args[0]
        if "from" in tx:
            self.preflights.append(tx)
            if self.simulation is not None:
                return self.simulation
            return "0x" + tx["data"][74:138] if tx["to"] == S else "0x"
        end = args[1] == "0x2"
        o = (
            (
                self.after
                or dict(
                    self.order,
                    state=1,
                    startTime=51,
                    bond=self.order["bondRequired"],
                    revision=self.order["revision"] + 1,
                )
            )
            if end
            else self.order
        )
        offer = self.after_offer if end else self.offer
        phase = phase_at(o, 51 if end else 50)[0]
        visible = offer if phase in (1, 2, 3) else model.empty_proposal()
        if tx["data"][:10] == sel("exposureHash(uint256,bool)"):
            return model.exposure_hash(
                31337, N, 1, o, phase, bool(int(tx["data"][-64:], 16))
            )
        returns = {
            "VERSION()": enc("uint256", 36),
            "BURN_SINK()": enc("address", model.BURN_SINK),
            "pendingBurn(uint256,address,bool)": enc("uint256", 0),
            "sentBurn(uint256,address,bool)": enc("uint256", 0),
            "getOrder(uint256)": enc(ORDER, *(o[k] for k in FIELDS.split())),
            "termsHash(uint256)": terms_hash(31337, N, 1, o, offer),
            "phaseOf(uint256)": enc("uint8", phase_at(o, 51 if end else 50)[0]),
            "paused()": enc("bool", self.paused),
            "getProposal(uint256)": enc(
                "address uint256 uint256", visible["maker"], visible["x"], visible["y"]
            ),
            "feeValidator()": enc("address", V),
            "feePolicy(address,uint256)": enc("address uint16 uint256", R, 10, 1),
            "ownerOf(uint256)": enc("address", S),
            "nesp()": enc("address", N),
            "registration(address,uint256)": enc(
                "bytes32 address bool uint256", REF, REG, end, 7
            ),
            "balanceOf(address)": enc("uint256", self.balance),
            "allowance(address,address)": enc(
                "uint256", self.pending_allowance if end else self.allowance
            ),
            "withdrawableOf(address,address)": enc("uint256", 0 if end else 15),
            "usedNonce(address,uint256,bytes32)": enc("bool", False),
            **self.fields,
        }
        return {sel(k): v for k, v in returns.items()}[tx["data"][:10]]


@pytest.fixture
def r(monkeypatch):
    monkeypatch.setattr(model, "CORE", CODE)
    return Reader()


def run(reader, action="accept", wallet=S, **kwargs):
    return plan(reader, dict(BASE, action=action, wallet=wallet, **kwargs))


@pytest.mark.parametrize(
    "token,asset,q",
    [
        (ZERO, ZERO, 800),
        (ZERO, ZERO, 0),
        (PRICE, PRICE, 800),
        (PRICE, BOND, 800),
        (ZERO, BOND, 800),
        (PRICE, ZERO, 800),
        (PRICE, BOND, 0),
    ],
)
def test_TEST_acceptance_matrix(r, token, asset, q):
    r.order.update(token=token, bondToken=asset, bondRequired=q)
    r.allowance = q if q else 123
    p = run(r, token=token, bondToken=asset, bondRequired=q)
    json.dumps(p)
    (tx,) = p["calls"]
    assert (
        tx["value"] == hex(q if asset == ZERO else 0)
        and tx["to"] == S
        and p["fee"] == 150
    )
    assert p["termsHash"] == terms_hash(31337, N, 1, r.order)
    assert (
        p["commitment"]
        == "0x"
        + keccak(
            encode(
                [
                    "uint256",
                    "uint256",
                    "address",
                    "address",
                    "uint256",
                    "(" + ",".join(ORDER.split()) + ")",
                    "address",
                    "uint256",
                    "address",
                ],
                [
                    36,
                    31337,
                    P,
                    N,
                    1,
                    tuple(r.order[x] for x in FIELDS.split()),
                    REG,
                    7,
                    S,
                ],
            )
        ).hex()
    )
    rec = confirmation(r.order)
    assert accepted(rec, p) == TX and confirm_acceptance(r, rec, p) == 51


@pytest.mark.parametrize(
    "changes",
    [
        {"chainId": 84532},
        {"maxBps": 9},
        {"recipient": S},
        {"bps": 11},
        {"sellerOwner": B},
        {"token": PRICE},
        {"validatorHash": HASH},
        {"registryHash": HASH},
        {"maxRevSec": 49},
        {"maxDueSec": 41},
        {"escrow": 151000},
        {"expectedE": 140000},
        {"minNet": 149851},
        {"agreedPrice": 150001},
        {"delegateHash": HASH},
        {"bondToken": BOND},
        {"bondRequired": 801},
        {"buyerId": 99},
        {"listingHash": CODE},
        {"policy": 2},
        {"client": R},
        {"contractor": B},
        {"agentId": 7},
        {"fromBlock": 3},
        {"revSec": 21},
        {"disSec": 24},
        {"runtimeKeccak256": {"proxy": CODE, "implementation": HASH}},
    ],
)
def test_TEST_refuse_changed_authorization(r, changes):
    with pytest.raises(ValueError):
        run(r, **changes)
    assert not r.preflights


def test_TEST_approval_and_cleanup(r):
    r.order.update(bondToken=BOND)
    req = run(r, "approveBond", bondToken=BOND)
    assert req["calls"][0] == dict(
        to=BOND,
        data=sel("approve(address,uint256)") + enc("address uint256", N, 800)[2:],
        value="0x0",
    )
    r.allowance = 801
    with pytest.raises(ValueError):
        run(r, bondToken=BOND)
    with pytest.raises(ValueError):
        run(r, "approveBond", bondToken=BOND)
    assert run(r, "clearApproval", token=BOND)["allowance"] == 0
    r.allowance = 800
    p = run(r, bondToken=BOND)
    r.pending_allowance = 1
    with pytest.raises(ValueError):
        confirm_acceptance(r, confirmation(r.order), p)


def test_TEST_changed_snapshot_and_chain(r):
    r.fields["termsHash(uint256)"] = HASH
    with pytest.raises(ValueError):
        run(r)
    r.fields.clear()
    r.reorg = True
    with pytest.raises(ValueError):
        run(r)
    r.reorg = False
    r.fields["getOrder(uint256)"] = enc("uint256", 1) * 1
    with pytest.raises(ValueError):
        run(r)
    r.fields.clear()
    r.fields["phaseOf(uint256)"] = enc("uint8", 1)
    with pytest.raises(ValueError):
        run(r)


def test_TEST_registry_slot_and_upgrades(r):
    r.registry_slot = IMPL
    with pytest.raises(KeyError):
        run(r)
    p = run(r, registryImplementation=IMPL, registryImplementationHash=CODE)
    r.upgrades = [{"blockNumber": "0x2"}]
    with pytest.raises(ValueError):
        confirm_acceptance(r, confirmation(r.order), p)
    r.upgrades = []
    r.registry_slot = addr(150)
    with pytest.raises(ValueError):
        confirm_acceptance(r, confirmation(r.order), p)


def test_TEST_no_fallback(r):
    r.simulation = "0x"
    with pytest.raises(ValueError):
        run(r)
    r.simulation = None
    r.codes[S] = "0x"
    with pytest.raises(ValueError):
        run(r)
    with pytest.raises(ValueError):
        run(r, "bind")
    r.binding = False
    with pytest.raises(ValueError):
        run(r, "accept")


def test_TEST_short_balance_or_allowance(r):
    r.balance = 799
    with pytest.raises(ValueError):
        run(r)
    r.order["bondToken"] = BOND
    r.allowance = 800
    with pytest.raises(ValueError):
        run(r, bondToken=BOND)
    r.balance = 800
    r.allowance = 799
    with pytest.raises(ValueError):
        run(r, bondToken=BOND)


def test_TEST_receipt_is_not_enough(r):
    p = run(r)
    base = confirmation(r.order)
    for idx in range(6):
        rec = copy.deepcopy(base)
        rec["logs"].pop(idx)
        with pytest.raises(ValueError):
            accepted(rec, p)
        for field, bad in [
            ("address", R),
            ("logIndex", "0x1" if idx else "0xff"),
            ("removed", True),
            ("blockHash", BLOCK),
            ("transactionHash", HASH),
            ("data", "0x"),
        ]:
            rec = copy.deepcopy(base)
            rec["logs"][idx][field] = bad
            with pytest.raises(ValueError):
                accepted(rec, p)
    for change in [
        dict(state=0),
        dict(startTime=49),
        dict(bond=799),
        dict(token=PRICE),
        dict(escrow=149999),
    ]:
        r.after = dict(r.order, state=1, startTime=51, bond=800, revision=2)
        r.after.update(change)
        with pytest.raises(ValueError):
            confirm_acceptance(r, base, p)


@pytest.mark.parametrize(
    "stage,at,expected,deadline",
    [
        (0, 99, 0, None),
        (1, 49, 1, 50),
        (1, 50, 9, 70),
        (1, 69, 9, 70),
        (1, 70, 10, 70),
        (2, 59, 2, 60),
        (2, 60, 11, 60),
        (3, 69, 3, 70),
        (3, 70, 12, 70),
        (4, 80, 4, None),
        (5, 80, 5, None),
        (6, 80, 6, None),
        (8, 80, 8, None),
    ],
)
def test_TEST_boundaries(stage, at, expected, deadline):
    o = dict(initial(BASE), state=stage, startTime=40, readyAt=40, disputeStart=40)
    assert phase_at(o, at) == (expected, deadline)
    if stage == 1:
        assert phase_at(dict(o, revSec=30), 70) == (10, 70)


def test_TEST_note_independence(r):
    p = run(r, note={"content": "TEST text"})
    assert p["calls"][0]["data"][:10] == sel(
        "bindAndAcceptWithNote(uint256,bytes32,(address,uint256,bytes32,bytes),(uint8,string,bytes32),string,bytes32)"
    )
    rec = confirmation(r.order)
    rec["logs"].append(
        event(
            P,
            "EvidenceRecorded(address,uint256,address,string,bytes32)",
            13,
            [enc("address", N), enc("uint256", 1), enc("address", S)],
            enc("string bytes32", "TEST text", bytes(32)),
        )
    )
    assert confirm_acceptance(r, rec, p) == 51
    rec["logs"][-1]["data"] = enc(
        "string bytes32", "TEST text", bytes.fromhex(HASH[2:])
    )
    with pytest.raises(ValueError):
        accepted(rec, p)
    with pytest.raises(ValueError):
        run(r, note={"contentHash": HASH}, noteImplementations=[])


def test_TEST_withdraw_36_layout(r):
    # TEST #36 BalanceWithdrawn(address indexed to, address tokenAddr, uint256 amount)
    for token in (ZERO, BOND):
        p = run(r, "withdraw", token=token)
        log = event(
            N,
            "BalanceWithdrawn(address,address,uint256)",
            1,
            [enc("address", S)],
            enc("address uint256", token, 15),
        )
        valid = receipt(S, N, [log])
        assert confirm_effect(r, valid, p) is True
        for bad in [
            dict(
                log,
                topics=[*log["topics"], enc("address", token)],
                data=enc("uint256", 15),
            ),
            dict(log, data=enc("address uint256", PRICE, 15)),
            dict(log, data=enc("address uint256", token, 16)),
            dict(log, chainId=8453),
        ]:
            with pytest.raises(ValueError):
                confirm_effect(r, receipt(S, N, [bad]), p)


def test_TEST_contradictory_receipts(r):
    p = run(r)
    original = confirmation(r.order)
    original["transactionIndex"] = 1
    original["chainId"] = "0x7a69"
    original["logs"][0].update(chainId=31337, transactionIndex="0x1")
    assert confirm_acceptance(r, original, p) == 51
    for key, bad in [
        ("chainId", "0x2105"),
        ("transactionIndex", 2),
        ("blockNumber", "0x4"),
        ("transactionHash", HASH),
        ("blockHash", BLOCK),
        ("removed", True),
    ]:
        for position in ("receipt", "log"):
            rec = copy.deepcopy(original)
            obj = rec if position == "receipt" else rec["logs"][1]
            obj[key] = bad
            with pytest.raises(ValueError):
                confirm_acceptance(r, rec, p)
    no_index = copy.deepcopy(original)
    del no_index["transactionIndex"]
    no_index["logs"][2]["transactionIndex"] = "0x3"
    with pytest.raises(ValueError):
        accepted(no_index, p)
    no_chain = copy.deepcopy(original)
    del no_chain["chainId"]
    no_chain["logs"][0]["chainId"] = 8453
    with pytest.raises(ValueError):
        accepted(no_chain, p)


def test_TEST_registration_requires_complete_event_and_snapshot(r):
    k = "registration(address,uint256)"
    r.fields[k] = enc("bytes32 address bool uint256", bytes(32), ZERO, False, 0)
    p = run(r, "register", B, agentId=7)
    r.fields[k] = enc("bytes32 address bool uint256", REF, REG, False, 7)
    r.fields["ownerOf(uint256)"] = enc("address", B)

    def payload(kind, uri, dig):
        return enc("uint8 string bytes32", kind, uri, bytes.fromhex(dig[2:]))

    logs = [
        event(
            P,
            "OrderRegistered(uint256,address,address,uint8,string,bytes32)",
            1,
            [enc("uint256", 1), enc("address", N), enc("address", B)],
            payload(0, URI, HASH),
        ),
        event(
            P,
            "AgentBound(uint256,address,uint256,address,uint8,address,address)",
            2,
            [enc("uint256", 1), enc("address", REG), enc("uint256", 7)],
            enc("address uint8 address address", N, 0, B, B),
        ),
    ]
    rec = receipt(B, P, logs)
    assert confirm_effect(r, rec, p) == 1
    for wrong in [
        payload(1, URI, HASH),
        payload(0, URI + "-other", HASH),
        payload(0, URI, CODE),
        "0x",
        payload(0, URI, HASH) + "00",
    ]:
        revised = copy.deepcopy(rec)
        revised["logs"][0]["data"] = wrong
        with pytest.raises(ValueError):
            confirm_effect(r, revised, p)
