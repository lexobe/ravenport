"""Only synthetic public records. No network, provider, transaction or EVM."""

from copy import deepcopy
from unittest.mock import patch

import pytest
from eth_abi import encode
from eth_utils import keccak

from ravenport.common import ENDPOINTS, scope
from ravenport.port import ZERO, call
from ravenport.public_receipt import reconcile


def word(n):
    return f"0x{n:064x}"


def addr(n):
    return f"0x{n:040x}"


W, HELPER, EMPTY, CORE, PROXY, REGISTRY = map(addr, range(11, 17))
ORACLE = "0x420000000000000000000000000000000000000f"
TX = word(81)
MARKER = "0xef0100" + HELPER[2:]
BEFORE = 5_000_000
FEE = 42000 * 6 + 55 + 7


def block(n):
    return dict(
        number=hex(n),
        hash=word(n),
        parentHash=word(n - 1),
        stateRoot=word(n + 300),
        timestamp=hex(1000 + n),
        transactions=[TX] if n == 11 else [],
        baseFeePerGas="0x5",
    )


def abi(types, *values):
    return "0x" + encode(types.split(), values).hex()


class History:
    """Synthetic history with two nonce increments for type 4."""

    def __init__(self, chain=84532, action="delegate"):
        self.chain = chain
        self.config = dict(
            chainId=chain,
            wallet=W,
            delegate=HELPER,
            rpc=ENDPOINTS[chain][0],
            secondaryRpc=ENDPOINTS[chain][1],
            network="base-mainnet" if chain == 8453 else "base-sepolia",
            delegateHash="0x" + keccak(b"TEST helper").hex(),
            executor=EMPTY,
            proxy=PROXY,
            nesp=CORE,
            registry=REGISTRY,
        )
        target = {"delegate": HELPER, "clearDelegate": ZERO}.get(action)
        self.code = ["0x", MARKER] if target == HELPER else [MARKER, "0x"]
        if target is None:
            self.code = ["0x", "0x"]
        self.nonces = [3, 5 if target else 4]
        self.balances = [BEFORE, BEFORE - FEE]
        self.heights = {"latest": 14, "safe": 13, "finalized": 12}
        self.blocks = {n: block(n) for n in range(8, 15)}
        self.calls = {}
        self.operator = word(7)
        self.preview = dict(
            chainId=chain,
            version=36,
            proxy=PROXY,
            nesp=CORE,
            wallet=W,
            action=action,
            block="0xa",
            blockHash=word(10),
            observedAt=1010,
            orderId=23,
            authorizationTarget=target,
        )
        self.step = dict(
            chainId=chain,
            action=action,
            sender=W,
            payer=W,
            actor=W,
            broadcaster="ows",
            nonce=3,
            maxFeePerGas=10,
            maxPriorityFeePerGas=1,
            gasLimit=50000,
            gasCostLimitWei=500000,
            authorizationTarget=target,
            authorizationNonce=4 if target else None,
        )
        self.body = dict(
            action=action,
            preview=self.preview,
            step=self.step,
            scope=scope(self.config),
            exitReserveWei=200,
            feeBounds=dict(l1MaxWei=60, operatorMaxWei=10, totalMaxWei=500070),
            intent=dict(
                exitReserveWei=200, l1MaxWei=60, operatorMaxWei=10, maxFeeWei=500070
            ),
        )
        pos = dict(
            blockNumber="0xb",
            blockHash=word(11),
            transactionIndex="0x0",
            **{"from": W},
            type="0x4" if target else "0x2",
        )
        self.tx = dict(
            pos,
            hash=TX,
            chainId=hex(chain),
            nonce="0x3",
            gas=hex(50000),
            maxFeePerGas="0xa",
            maxPriorityFeePerGas="0x1",
            accessList=[],
        )
        if target:
            self.tx["authorizationList"] = [
                dict(chainId=hex(chain), nonce="0x4", address=target)
            ]
        self.rc = dict(
            pos,
            transactionHash=TX,
            logs=[],
            gasUsed=hex(42000),
            effectiveGasPrice="0x6",
            l1Fee=hex(55),
            status="0x1",
        )
        self.bind(dict(to=EMPTY, data="0x", value="0x0"))

    def bind(self, request):
        self.preview["calls"] = [request]
        self.step.update(
            to=request["to"], data=request["data"], valueWei=int(request["value"], 16)
        )
        self.tx.update(to=request["to"], input=request["data"], value=request["value"])
        self.rc["to"] = request["to"]

    def log(self, emitter, signature, topics, data):
        self.rc["logs"].append(
            dict(
                address=emitter,
                topics=["0x" + keccak(text=signature).hex(), *topics],
                data=data,
                blockNumber="0xb",
                blockHash=word(11),
                transactionHash=TX,
                transactionIndex="0x0",
                logIndex=hex(len(self.rc["logs"])),
                removed=False,
            )
        )

    def __call__(self, method, *args):
        if method == "eth_chainId":
            return hex(self.chain)
        if method == "eth_getBlockByNumber":
            tag, full = args
            n = self.heights[tag] if tag in self.heights else int(tag, 16)
            b = dict(self.blocks[n])
            if full:
                b["transactions"] = [deepcopy(self.tx)] if n == 11 else []
            return b
        if method in ("eth_getTransactionByHash", "eth_getTransactionReceipt"):
            assert args == (TX,)
            return deepcopy(
                self.tx if method == "eth_getTransactionByHash" else self.rc
            )
        if method == "eth_call":
            req, tag = args
            if req["to"] == ORACLE:
                assert tag == "0xb"
                assert req == call(ORACLE, "getOperatorFee", ["uint256"], [42000])
                return self.operator
            return self.calls[req["to"], req["data"], tag]
        who, tag = args
        if method == "eth_getCode" and who == HELPER:
            return "0x" + b"TEST helper".hex()
        if method == "eth_getCode" and who == EMPTY:
            return "0x"
        assert who == W
        values = {
            "eth_getCode": self.code,
            "eth_getTransactionCount": self.nonces,
            "eth_getBalance": self.balances,
        }[method]
        v = values[int(int(tag, 16) >= 11)]
        return v if isinstance(v, str) else hex(v)


def run(a, b=None, tx=TX):
    return reconcile(a.config, a, deepcopy(a) if b is None else b, a.body, tx)


@pytest.mark.parametrize("chain", [84532, 8453])
@pytest.mark.parametrize("action", ["delegate", "clearDelegate"])
def test_public_final_pair(chain, action):
    a = History(chain, action)
    result = run(a, tx=None)
    assert result["state"] == "confirmed" and result["finality"] == "finalized"
    assert (
        result["txHash"] == TX
        and result["nonceAfter"] == 5
        and result["authorizationApplied"]
    )
    assert result["needsClear"] == (action == "delegate")
    assert (
        result["l2Wei"] == 252000
        and result["l1Wei"] == 55
        and result["operatorWei"] == 7
    )
    assert result["feeWei"] == FEE and result["beforeWei"] - result["afterWei"] == FEE
    assert "authorizationList" not in result and "input" not in result


@pytest.mark.parametrize(
    "issue",
    [
        "wrong-source",
        "wrong-chain",
        "older-state",
        "later-hash",
        "wrong-parent",
        "receipt-position",
        "receipt-status",
        "input",
        "sender-nonce",
        "wrong-auth",
        "authorization-nonce",
        "duplicate-authorization",
        "missing-receipt",
        "missing-tx",
        "fee-disagreement",
        "stale-marker",
        "lost-balance",
        "operator",
        "wrong-type",
        "missing-l1",
        "fee-over-budget",
        "missing-bounds",
        "total-cap",
        "overlap",
        "known-chain-conflict",
        "sender-balance",
        "revoked",
        "authorization-skipped",
    ],
)
def test_refuse_incomplete_and_contradictory_evidence(issue):
    a = History()
    b = deepcopy(a)
    if issue == "wrong-source":
        b = a
    if issue == "wrong-chain":
        b.chain = 8453
    if issue == "older-state":
        b.blocks[10]["stateRoot"] = word(512)
    if issue == "later-hash":
        b.blocks[12]["hash"] = word(531)
    if issue == "wrong-parent":
        b.blocks[11]["parentHash"] = word(123)
    if issue == "receipt-position":
        b.rc["transactionIndex"] = "0x1"
    if issue == "receipt-status":
        b.rc["status"] = "0x0"
    if issue == "input":
        b.tx["input"] = "0x02"
    if issue == "sender-nonce":
        b.nonces[0] = 4
    if issue == "wrong-auth":
        b.tx["authorizationList"][0]["address"] = ZERO
    if issue == "authorization-nonce":
        b.tx["authorizationList"][0]["nonce"] = "0x3"
    if issue == "duplicate-authorization":
        b.tx["authorizationList"] *= 2
    if issue == "missing-receipt":
        b.rc = None
    if issue == "missing-tx":
        b.tx = None
    if issue == "fee-disagreement":
        b.rc["l1Fee"] = "0x1"
    if issue == "stale-marker":
        b.code[1] = "0x"
    if issue == "lost-balance":
        b.balances[1] -= 1
    if issue == "operator":
        b.operator = word(8)
    if issue == "wrong-type":
        b.tx["type"] = "0x2"
    if issue == "missing-l1":
        for x in (a, b):
            del x.rc["l1Fee"]
    if issue == "fee-over-budget":
        for x in (a, b):
            x.rc["l1Fee"] = hex(61)
            x.balances[1] -= 6
    if issue == "missing-bounds":
        del a.body["feeBounds"]
    if issue == "total-cap":
        a.body["intent"]["maxFeeWei"] -= 1
    if issue == "overlap":
        for x in (a, b):
            x.blocks[11]["transactions"].append(TX)
    if issue == "known-chain-conflict":
        b.rc["chainId"] = hex(8453)
    if issue == "sender-balance":
        for x in (a, b):
            x.balances[1] += 1
    if issue == "revoked":
        a.config["chainId"] = 31337
    if issue == "authorization-skipped":
        for x in (a, b):
            x.code[1] = "0x"
            x.nonces[1] = 4
    result = run(a, b)
    assert result["state"] in ("unknown", "unverified") and result["txHash"] == TX


@pytest.mark.parametrize("applied", [True, False])
def test_reverted_still_costs_money_and_may_have_applied_authorization(applied):
    a = History()
    a.rc["status"] = "0x0"
    if not applied:
        a.code[1] = "0x"
        a.nonces[1] = 4
    result = run(a)
    assert result["state"] == "reverted" and result["feeWei"] == FEE
    assert result["authorizationApplied"] is applied and result["needsClear"] is applied


def test_pending_and_unavailable_hash_never_confirm():
    a = History()
    b = deepcopy(a)
    b.heights["finalized"] = 10
    assert run(a, b)["state"] == "pending"
    a.rc = None
    assert run(a)["state"] == "pending"
    a.tx = None
    assert run(a)["state"] == "unknown"


def test_finalized_tag_disagrees_with_number():
    a = History()

    def inconsistent(method, *args):
        response = a(method, *args)
        if args == ("finalized", False):
            response["stateRoot"] = word(35)
        return response

    assert run(a, inconsistent)["state"] == "unknown"


def test_change_during_last_read_rejects_confirmation():
    a = History()
    stop = False

    def changing(method, *args):
        nonlocal stop
        if method == "eth_getBalance":
            stop = True
        response = a(method, *args)
        if stop and args == ("0xb", False):
            response["stateRoot"] = word(51)
        return response

    assert run(a, changing)["state"] == "unverified"


def test_registered_requires_id_owner_uri_readback():
    a = History(action="registerIdentity")
    uri = "https://test.invalid/TEST-public"
    a.bind(call(REGISTRY, "register", ["string"], [uri]))
    a.body["intent"]["agentURI"] = uri
    a.log(
        REGISTRY,
        "Registered(uint256,string,address)",
        [word(47), word(int(W, 16))],
        abi("string", uri),
    )
    for name, out in [
        ("ownerOf", abi("address", W)),
        ("getAgentWallet", abi("address", W)),
        ("tokenURI", abi("string", uri)),
    ]:
        data = call(REGISTRY, name, ["uint256"], [47])["data"]
        a.calls[REGISTRY, data, "0xb"] = out
    assert run(a)["agentId"] == 47
    a.calls[REGISTRY, data, "0xb"] = abi("string", "TEST-wrong")
    assert run(a)["state"] == "unverified"


def test_publication_and_mismatched_event():
    a = History(action="publish")
    a.bind(
        call(
            PROXY,
            "publish",
            ["address", "uint256", "bytes32"],
            [REGISTRY, 22, bytes(32)],
        )
    )
    a.preview.update(registry=REGISTRY, agentId=22, contentHash=word(0))
    a.log(
        PROXY,
        "Published(address,uint256,bytes32)",
        [word(int(REGISTRY, 16)), word(22), word(0)],
        "0x",
    )
    assert run(a)["state"] == "confirmed"
    b = deepcopy(a)
    b.rc["logs"][0]["data"] = word(0)
    assert run(a, b)["state"] == "unknown"
    a.rc["logs"][0]["removed"] = True
    assert run(a)["state"] == "unknown"


def test_native_withdrawal_reconciles_credit_and_cash_separately():
    a = History(action="withdraw")
    a.bind(call(CORE, "withdraw", ["address"], [ZERO]))
    a.preview.update(asset=ZERO, withdrawable=119900)
    a.balances[1] += 119900
    data = call(CORE, "withdrawableOf", ["address", "address"], [ZERO, W])["data"]
    a.calls[CORE, data, "0xa"] = word(119900)
    a.calls[CORE, data, "0xb"] = word(0)
    with patch("ravenport.journal.effects", return_value=None) as check:
        assert run(a)["state"] == "confirmed"
        check.assert_called_once()
        a.calls[CORE, data, "0xb"] = word(1)
        assert run(a)["state"] == "unverified"


def test_token_withdrawal_preserves_native_fee_and_token_deltas():
    a = History(action="withdraw")
    token = addr(30)
    a.bind(call(CORE, "withdraw", ["address"], [token]))
    a.preview.update(asset=token, withdrawable=15)
    cash = call(token, "balanceOf", ["address"], [W])["data"]
    owed = call(CORE, "withdrawableOf", ["address", "address"], [token, W])["data"]
    a.calls[token, cash, "0xa"] = word(8)
    a.calls[token, cash, "0xb"] = word(23)
    a.calls[CORE, owed, "0xa"] = word(15)
    a.calls[CORE, owed, "0xb"] = word(0)
    with patch("ravenport.journal.effects", return_value=None):
        assert run(a)["state"] == "confirmed"
        a.calls[token, cash, "0xb"] = word(22)
        assert run(a)["state"] == "unverified"


def test_separate_credits_for_same_holder_and_asset():
    a = History(action="acceptProposal")
    a.bind(call(CORE, "acceptProposal", ["uint256", "bytes32"], [23, bytes(32)]))
    for amount, kind in [(59940, 0), (15000, 3)]:
        a.log(
            CORE,
            "BalanceCredited(uint256,address,address,uint256,uint8)",
            [word(23), word(int(W, 16))],
            abi("address uint256 uint8", ZERO, amount, kind),
        )
    owed = call(CORE, "withdrawableOf", ["address", "address"], [ZERO, W])["data"]
    a.calls[CORE, owed, "0xa"] = word(2)
    a.calls[CORE, owed, "0xb"] = word(74942)
    with patch("ravenport.journal.effects", return_value=23):
        result = run(a)
        assert result["state"] == "confirmed" and result["orderId"] == 23
        assert [(x["kind"], x["amount"]) for x in result["credits"]] == [
            (0, 59940),
            (3, 15000),
        ]
        a.calls[CORE, owed, "0xb"] = word(74940)
        assert run(a)["state"] == "unverified"


def test_public_evidence_does_not_inherit_local_expiry_or_fake_roles():
    a = History()
    a.step["expiresAt"] = 1
    assert run(a)["state"] == "confirmed"
    for flag in ("local", "testFixture", "memory", "softwareOnly", "offlineRecords"):
        b = deepcopy(a)
        b.config[flag] = True
        assert run(b)["state"] == "unknown"


def test_failure_to_confirm_effect_does_not_lose_observed_cost():
    a = History()
    with patch(
        "ravenport.journal.effects", side_effect=ValueError("TEST synthetic error")
    ):
        result = run(a)
    assert result["state"] == "unverified" and result["feeWei"] == FEE
    assert result["needsClear"] and "TEST synthetic" not in str(result)


def test_recovered_hash_requires_two_matching_observations():
    a = History()
    b = deepcopy(a)
    b.tx["hash"] = word(92)
    result = run(a, b, tx=None)
    assert result["state"] == "unknown" and "txHash" not in result


@pytest.mark.parametrize(
    "which",
    [
        "source",
        "implicit-mainnet",
        "budget",
        "operator",
        "helper",
        "head-nonce",
        "authority",
        "previous-time",
        "gas-price",
        "history",
    ],
)
def test_additional_guards(which):
    a = History(chain=8453)
    if which == "source":
        a.config["secondaryRpc"] = a.config["rpc"]
    if which == "implicit-mainnet":
        del a.config["network"]
    if which == "budget":
        a.body["exitReserveWei"] = a.body["intent"]["exitReserveWei"] = BEFORE - 500069
    if which == "operator":
        a.rc["operatorFee"] = hex(8)
    if which == "helper":
        a.config["delegateHash"] = word(98)
    if which == "authority":
        a.tx["authorizationList"][0]["authority"] = REGISTRY
    if which == "previous-time":
        a.preview["observedAt"] += 1
    if which == "gas-price":
        a.tx["gasPrice"] = hex(8)
    if which == "history":
        a.blocks[11]["timestamp"] = hex(998)
    a.body["scope"] = scope(a.config)

    def peer(method, *args):
        if (
            which == "head-nonce"
            and method == "eth_getTransactionCount"
            and args[-1] == hex(14)
        ):
            return "0x4"
        return a(method, *args)

    assert run(a, peer)["state"] in ("unknown", "unverified")


# Synthetic records only. Substituting journal.effects isolates the independent
# public allowance, balance, marker and fee checks from business event replay.
TOKEN = addr(301)
OTHER_TOKEN = addr(302)
APPROVALS = ("approve", "approveBond", "clearApproval")
SPENDING = ("create", "fund", "increasePrice", "accept", "increaseBond")


def token_case(action, chain=84532, reverted=False):
    from ravenport.port import SLOT, REF
    from ravenport.port.issue36.protocol import TERMS

    a = History(chain, action)
    bond = action in ("approveBond", "accept", "increaseBond")
    order = dict(
        client=addr(99) if bond else W,
        contractor=W if bond else addr(99),
        token=OTHER_TOKEN if bond else TOKEN,
        bondToken=TOKEN if bond else OTHER_TOKEN,
        bondRequired=73,
    )
    a.config.update(token=order["token"], bondToken=order["bondToken"])
    a.body["scope"] = scope(a.config)
    a.preview.update(order=order)
    before, after = 73, 0
    if action in APPROVALS:
        if action != "clearApproval":
            before, after = 0, 73
        a.preview.update(asset=TOKEN, previousAllowance=before, allowance=after)
        a.bind(call(TOKEN, "approve", ["address", "uint256"], [CORE, after]))
    elif action == "create":
        a.preview.update(initial=order, gross=73)
        terms = (TOKEN, ZERO, 10, 10, 10, addr(96), 10, OTHER_TOKEN, 73, 10, 10, 1)
        a.bind(call(CORE, "createAndDeposit", [TERMS, "uint256"], [terms, 73]))
    elif action == "accept":
        a.code = [MARKER, MARKER]
        a.bind(
            call(
                W,
                "bindAndAccept",
                ["uint256", "bytes32", SLOT, REF],
                [
                    23,
                    bytes(32),
                    (REGISTRY, 22, bytes(32), b""),
                    (0, "urn:example:TEST", bytes(32)),
                ],
            )
        )
    else:
        a.preview.update(increment=73)
        if action == "fund":
            a.bind(call(CORE, "depositEscrow", ["uint256", "uint256"], [23, 73]))
        else:
            a.bind(
                call(
                    CORE, action, ["uint256", "bytes32", "uint256"], [23, bytes(32), 73]
                )
            )
    if reverted:
        after = before
        a.rc["status"] = "0x0"
    if action in SPENDING and not reverted:
        query = call(TOKEN, "balanceOf", ["address"], [W])["data"]
        a.calls[TOKEN, query, "0xa"] = word(90)
        a.calls[TOKEN, query, "0xb"] = word(17)
    for height, amount in (("0xa", before), ("0xb", after), ("0xe", after)):
        a.calls[allowance_key(height)] = word(amount)
    return a


def allowance_key(tag):
    return (
        TOKEN,
        call(TOKEN, "allowance", ["address", "address"], [W, CORE])["data"],
        tag,
    )


@pytest.mark.parametrize("chain", [84532, 8453])
@pytest.mark.parametrize("action", APPROVALS + SPENDING)
@pytest.mark.parametrize("reverted", [True, False])
def test_token_receipt_and_residual(chain, action, reverted):
    a = token_case(action, chain, reverted)
    with patch("ravenport.journal.effects", return_value=None) as effects:
        result = run(a)
    assert effects.call_count == int(not reverted)
    assert result["state"] == ("reverted" if reverted else "confirmed")
    assert result["feeWei"] == FEE and result["finality"] == "finalized"
    approving = action in ("approve", "approveBond")
    old = 0 if approving else 73
    new = old if reverted else (73 if approving else 0)
    assert result["allowance"] == dict(
        asset=TOKEN,
        owner=W,
        spender=CORE,
        before=old,
        after=new,
        current=new,
        currentBlock=14,
    )
    assert result["needsAllowanceClear"] is bool(new)
    assert result["needsClear"] is (action == "accept")


@pytest.mark.parametrize("action", SPENDING + ("clearApproval",))
def test_success_with_residual_is_unverified(action):
    a = token_case(action)
    for tag in ("0xb", "0xe"):
        a.calls[allowance_key(tag)] = word(1)
    result = run(a)
    assert result["state"] == "unverified" and result["receiptStatus"] == 1
    assert result["allowance"]["after"] == 1 and result["needsAllowanceClear"] is True
    assert result["feeWei"] == FEE and "Do not resubmit" in result["reason"]


@pytest.mark.parametrize("tag", ["0xa", "0xb", "0xe"])
@pytest.mark.parametrize("fault", ["missing", "split", "short"])
def test_allowance_read_error_keeps_observations(tag, fault):
    a = token_case("accept", reverted=True)
    b = deepcopy(a)
    if fault == "missing":
        del b.calls[allowance_key(tag)]
    elif fault == "short":
        a.calls[allowance_key(tag)] = b.calls[allowance_key(tag)] = "0x00"
    else:
        b.calls[allowance_key(tag)] = word(0)
    result = run(a, b)
    assert result["state"] == "unverified" and result["feeWei"] == FEE
    assert result["receiptStatus"] == 0 and result["needsClear"] is True
    assert result["needsAllowanceClear"] is (None if tag == "0xe" else True)
    for key, height in (("before", "0xa"), ("after", "0xb"), ("current", "0xe")):
        assert result["allowance"][key] == (None if height == tag else 73)


def test_approval_and_later_consumption_are_distinct():
    a = token_case("approveBond")
    with patch("ravenport.journal.effects", return_value=None):
        assert run(a)["needsAllowanceClear"] is True
        a.calls[allowance_key("0xe")] = word(0)
        result = run(a)
        assert result["state"] == "confirmed" and not result["needsAllowanceClear"]
        assert (
            result["allowance"]["after"] == 73 and result["allowance"]["current"] == 0
        )
        a.calls[allowance_key("0xb")] = word(0)
        result = run(a)
        assert result["state"] == "unverified" and result["needsAllowanceClear"] is None


def test_wrong_owner_and_existing_marker_before_bond_approval():
    a = token_case("approveBond")
    a.code = [MARKER, MARKER]
    result = run(a)
    assert result["state"] == "unverified" and result["needsAllowanceClear"] is True
    a = token_case("approveBond")
    a.preview["order"]["contractor"] = addr(99)
    assert run(a)["state"] == "unverified"


def test_unknown_never_certifies_clearance():
    a = token_case("accept", reverted=True)
    a.rc = None
    assert run(a)["needsAllowanceClear"] is None
    a.tx = None
    result = run(a)
    assert result["state"] == "unknown" and result["needsAllowanceClear"] is None
    assert "Do not resubmit" in result["reason"]


def test_later_allowance_and_failed_business_validation():
    a = token_case("accept")
    a.calls[allowance_key("0xe")] = word(90)
    with patch("ravenport.journal.effects", side_effect=ValueError("TEST")):
        result = run(a)
    assert result["state"] == "unverified" and result["feeWei"] == FEE
    assert result["allowance"]["after"] == 0 and result["allowance"]["current"] == 90
    assert result["needsAllowanceClear"] and result["needsClear"]


def test_native_does_not_report_an_allowance():
    a = History(action="fund")
    a.preview.update(order=dict(client=W, token=ZERO), increment=50)
    a.bind(call(CORE, "depositEscrow", ["uint256", "uint256"], [23, 50], 50))
    a.balances[1] -= 50
    with patch("ravenport.journal.effects", return_value=23):
        result = run(a)
    assert result["state"] == "confirmed" and "allowance" not in result
    assert result["needsAllowanceClear"] is None


@pytest.mark.parametrize("action", APPROVALS + SPENDING)
def test_mismatched_intent_token_cannot_confirm(action):
    a = token_case(action)
    field = (
        "bondToken" if action in ("accept", "approveBond", "increaseBond") else "token"
    )
    a.body["intent"][field] = OTHER_TOKEN
    with patch("ravenport.journal.effects", return_value=None):
        result = run(a)
    assert result["state"] == "unverified" and result["feeWei"] == FEE
    assert result["needsAllowanceClear"] is None


def test_failed_cost_validation_retains_token_residual():
    a = token_case("accept", reverted=True)
    a.rc["operatorFee"] = hex(9)
    result = run(a)
    assert result["state"] == "unverified" and result["receiptStatus"] == 0
    assert result["allowance"]["current"] == 73 and result["needsAllowanceClear"]


def test_pending_clear_does_not_prove_cleanup():
    a = token_case("clearApproval")
    a.heights["finalized"] = 10
    result = run(a)
    assert result["state"] == "pending" and result["allowance"]["current"] == 0
    assert result["needsAllowanceClear"] is None
