"""TEST synthetic public-profile software integration. No wallets or network.

Use fake readers, proofs, session and submission. Only the test trust file touches disk.
Exercise the real CLI, plan, approval binding, journal, and dual readback.
"""

from contextlib import nullcontext
from copy import deepcopy
from io import BytesIO
from types import SimpleNamespace
from unittest.mock import patch
import sqlite3

import pytest

from ravenport import admission, cli, common, ows_live
from ravenport.common import canonical, digest, now, scope
from .test_planning import SessionStub, Static, context
from .test_preview import (
    BLOCK,
    CODE,
    DELEGATE,
    END,
    N,
    S,
    TX,
    ZERO,
    addr,
    enc,
    event,
    model,
    receipt,
    sel,
)
from .test_public_receipt import word


class Observer(Static):
    """Two snapshots of fictional documents. Never evaluates or executes code."""

    def __init__(self, chain, timestamp):
        super().__init__(chain)
        self.timestamp = timestamp
        self.final = self.height = 1
        self.root = word(73)
        self.tx = self.rc = None
        self.logs = []
        self.nonce = 3
        self.marker = self.codes[S]
        self.operator = 2
        self.l1 = 95

    def __call__(self, method, *args):
        self.logs.append(method)
        if method == "eth_getBlockByNumber":
            tag, full = args
            n = {
                "latest": self.height,
                "safe": self.height,
                "finalized": self.final,
            }.get(tag)
            if n is None:
                n = int(tag, 16)
            assert 1 <= n <= self.height
            return dict(
                number=hex(n),
                hash=BLOCK if n == 1 else END,
                parentHash=word(0) if n == 1 else BLOCK,
                timestamp=hex(self.timestamp + n - 1),
                baseFeePerGas="0x5",
                stateRoot=self.root if n == 1 else word(74),
                transactions=[] if n == 1 else [deepcopy(self.tx) if full else TX],
            )
        if method in ("eth_getTransactionByHash", "eth_getTransactionReceipt"):
            assert args == (TX,)
            return deepcopy(self.tx if method.endswith("ByHash") else self.rc)
        if method == "eth_estimateGas":
            return hex(46000)
        if method == "eth_getTransactionCount":
            if args[1] == "pending":
                return hex(self.pending)
            return hex(3 if args[1] == "0x1" else self.nonce)
        if method == "eth_getBalance":
            return hex(self.balance if args[-1] == "0x1" else self.current_balance)
        if method == "eth_getCode" and args[0] == addr(151):
            return "0x"
        if method == "eth_getCode" and args[0] == S:
            return self.codes[S] if args[-1] == "0x1" else self.marker
        if method == "eth_call" and args[0]["data"][:10] == sel(
            "getL1FeeUpperBound(uint256)"
        ):
            return word(self.l1)
        if method == "eth_call" and args[0]["data"][:10] == sel(
            "getOperatorFee(uint256)"
        ):
            return word(self.operator)
        return super().__call__(method, *args)

    @property
    def current_balance(self):
        if self.height == 1:
            return self.balance
        return (
            self.balance
            - (42000 * 6 + 55 + 2)
            + (15 if self.tx["type"] == "0x2" else 0)
        )

    def include(self, step):
        assert self.height == 1
        self.height = 2
        typ4 = step["action"] in ("delegate", "clearDelegate")
        logs = []
        if typ4:
            self.marker = (
                "0x"
                if step["authorizationTarget"] == ZERO
                else "0xef0100" + step["authorizationTarget"][2:]
            )
        else:
            assert step["action"] == "withdraw"
            logs = [
                dict(
                    event(
                        N,
                        "BalanceWithdrawn(address,address,uint256)",
                        0,
                        [enc("address", S)],
                        enc("address uint256", ZERO, 15),
                    ),
                    transactionIndex="0x0",
                    removed=False,
                )
            ]
        self.nonce = self.pending = 5 if typ4 else 4
        self.rc = dict(
            receipt(S, step["to"], logs),
            type="0x4" if typ4 else "0x2",
            transactionIndex="0x0",
            gasUsed=hex(42000),
            effectiveGasPrice="0x6",
            l1Fee=hex(55),
        )
        self.tx = {
            k: self.rc[k]
            for k in (
                "from",
                "to",
                "blockNumber",
                "blockHash",
                "type",
                "transactionIndex",
            )
        }
        self.tx.update(
            hash=TX,
            chainId=hex(self.chain),
            nonce=hex(step["nonce"]),
            input=step["data"],
            value=hex(step["valueWei"]),
            gas=hex(step["gasLimit"]),
            maxFeePerGas=hex(step["maxFeePerGas"]),
            maxPriorityFeePerGas=hex(step["maxPriorityFeePerGas"]),
            accessList=[],
        )
        if typ4:
            self.tx["authorizationList"] = [
                dict(
                    chainId=hex(self.chain),
                    address=step["authorizationTarget"],
                    nonce=hex(step["authorizationNonce"]),
                )
            ]


def forbid(*args, **kwargs):
    pytest.fail("Unexpected external client or process")


@pytest.fixture(params=[84532, 8453], ids=["sepolia-fixture", "mainnet-fixture"])
def joined(request, monkeypatch, tmp_path):
    chain = request.param
    config, intent, _ = context(chain)
    config.update(version=36, protocol=36, stateDir="TEST-memory-only")
    a = Observer(chain, now())
    b = deepcopy(a)
    monkeypatch.setattr(model, "CORE", CODE)
    monkeypatch.setattr("subprocess.Popen", forbid)
    monkeypatch.setattr("socket.socket", forbid)
    monkeypatch.setattr(ows_live, "_post", forbid)

    def rpc(c, *, secondary_source=False):
        if secondary_source:
            assert (
                chain == 84532
                and c["rpc"] == config["rpc"]
                and c["secondaryRpc"] == config["secondaryRpc"]
            )
            return b
        assert c["rpc"] in (config["rpc"], config["secondaryRpc"])
        return a if c["rpc"] == config["rpc"] else b

    for module in (common, cli, ows_live, admission):
        monkeypatch.setattr(module, "rpc", rpc)
    conn = sqlite3.connect(":memory:")
    request.addfinalizer(conn.close)
    with (
        patch.object(common, "Path") as path,
        patch.object(common.sqlite3, "connect", return_value=conn),
    ):
        root = path.return_value
        root.resolve.return_value = root
        root.stat.return_value.st_uid = common.os.getuid()
        root.stat.return_value.st_mode = 0o700
        root.__truediv__.return_value.is_symlink.return_value = False
        db = common.database(config)
    monkeypatch.setattr(cli, "closing", nullcontext)
    monkeypatch.setattr(cli, "database", lambda c: db)
    reviewer, witness, authority = addr(301), addr(302), addr(303)
    trusted_root = (tmp_path / "TEST-empty").resolve()
    trusted_root.mkdir(mode=0o700)
    trusted_fields = dict(
        chainId=chain,
        reviewer=reviewer,
        authority=authority,
        testReviewer=witness if chain == 8453 else None,
    )
    path = trusted_root / "ravenport-trust.json"
    key = str(chain)
    if chain == 84532:
        trusted_fields["executionProfile"] = config["executionProfile"]
        key += ":" + config["executionProfile"]
    path.write_text(canonical({key: trusted_fields}))
    path.chmod(0o600)
    config["trustDigest"] = digest(trusted_fields)
    prior = None
    if chain == 8453:
        prior = dict(
            chainId=84532,
            acceptedAt=a.timestamp - 30,
            evidenceSha256="1" * 64,
            releaseScope=scope(config),
            proof="TEST-prior",
        )
    record = dict(
        scope=scope(config),
        chainId=chain,
        validFrom=a.timestamp - 10,
        expiresAt=a.timestamp + 180,
        actions=["withdraw", "delegate", "clearDelegate"],
        defaultAccount=S,
        checkpoint=dict(height=1, blockHash=BLOCK, stateRoot=a.root),
        testAcceptance=prior,
        sellerDigest=digest(None),
        authority=authority,
    )
    if chain == 84532:
        record["executionProfile"] = config["executionProfile"]
    files = {
        "TEST-config": {k: v for k, v in config.items() if k != "walletName"},
        "TEST-release": dict(record=record, proof="TEST-review"),
    }

    def read_file(name):
        return common.read_json(canonical(files[name]).encode())

    monkeypatch.setattr(cli, "read_file", read_file)
    seen = []

    def proof(kind, record, proof, who):
        expected = {
            ("execution-release" if chain == 84532 else "release"): (
                "TEST-review",
                reviewer,
            ),
            ("execution-approve" if chain == 84532 else "approve"): (
                "TEST-decision",
                authority,
            ),
            "test-acceptance": ("TEST-prior", witness),
        }
        if (proof, who) != expected[kind]:
            raise ValueError("TEST proof mismatch")
        seen.append((kind, deepcopy(record)))

    monkeypatch.setattr(admission, "_verify", proof)

    class TestSession(SessionStub):
        def __init__(self, *, binary, home, name, index, registration):
            super().__init__()
            assert binary == "TEST-cli" and home == str(trusted_root)
            assert (name, index) == (config["walletName"], config["index"])
            self.registration = registration
            self.home = trusted_root

    monkeypatch.setattr(ows_live, "Session", TestSession)
    sent = []
    scenario = SimpleNamespace(lost=False)

    def boundary(c, body, permit, session, *, admission):
        assert c == config and session.registration == admission
        assert permit["planRef"] == digest(body)
        row = db.execute(
            "SELECT state,reservation FROM requests WHERE ref=?", (permit["planRef"],)
        ).fetchone()
        assert row["state"] == "submitting" and row["reservation"]
        sent.append(body["action"])
        a.include(body["step"])
        b.include(body["step"])
        if scenario.lost:
            raise RuntimeError("TEST response lost")
        return TX

    monkeypatch.setattr(ows_live, "submit_approved", boundary)

    flags = [
        "--wallet-name",
        config["walletName"],
        "--ows-cli",
        "TEST-cli",
        "--ows-home",
        str(trusted_root),
        "--release",
        "TEST-release",
        "--reviewer",
        reviewer,
    ]
    if prior:
        flags += ["--test-reviewer", witness]

    def dispatch(*args):
        return cli.dispatch(cli.parser().parse_args(["--config", "TEST-config", *args]))

    def plan(action="withdraw", explicit_chain=False):
        data = dict(intent)
        if explicit_chain:
            data["chainId"] = chain
        if action == "withdraw":
            data.update(token=ZERO, expectedCredit=15)
        else:
            data.update(orderId=1, agentId=22)
        with patch.object(
            cli.sys, "stdin", SimpleNamespace(buffer=BytesIO(canonical(data).encode()))
        ):
            p = dispatch("plan", action, "--prepare-ows", *flags)
        assert p["planRef"] == digest(p["plan"]) and p["releaseDigest"] == digest(
            record
        )
        assert not p["authorized"] and p["state"] == "planned"
        files["TEST-consent"] = dict(
            approved=True,
            expiresAt=data["expiresAt"] - 1,
            planRef=p["planRef"],
            consentProof="TEST-decision",
        )
        return p["planRef"]

    def execute(ref, network=None):
        return dispatch(
            "execute",
            ref,
            "--send-on",
            network or config["network"],
            "--approval",
            "TEST-consent",
            *flags,
        )

    def status():
        return dispatch(
            "status",
            "--wallet-name",
            config["walletName"],
            "--request",
            intent["requestId"],
        )

    return SimpleNamespace(
        chain=chain,
        dispatch=dispatch,
        flags=flags,
        db=db,
        config=config,
        plan=plan,
        execute=execute,
        status=status,
        record=record,
        a=a,
        b=b,
        sent=sent,
        seen=seen,
        files=files,
        trust=path,
        scenario=scenario,
    )


@pytest.mark.parametrize("action", ["withdraw", "delegate", "clearDelegate"])
def test_cli_to_reservation_and_dual_readback(joined, action):
    x = joined
    if action == "clearDelegate":
        for source in (x.a, x.b):
            source.codes[S] = source.marker = "0xef0100" + DELEGATE[2:]
    ref = x.plan(action)
    assert x.status()["state"] == "planned" and not x.sent
    first = x.execute(ref)
    assert first["state"] == "pending" and x.sent == [action]
    with pytest.raises(ValueError):
        x.execute(ref)
    x.a.final = 2
    assert x.status()["state"] == "pending"
    x.b.final = 2
    result = x.status()
    assert result["state"] == "confirmed" and result["txHash"] == TX
    assert result["needsClear"] is (action == "delegate")
    assert result["feeWei"] == 252057 and result["finality"] == "finalized"
    assert any(
        kind == ("execution-approve" if x.chain == 84532 else "approve")
        and r["releaseDigest"] == digest(x.record)
        for kind, r in x.seen
    )
    assert ("test-acceptance" in {k for k, _ in x.seen}) is (x.chain == 8453)
    assert all("eth_getTransactionReceipt" in y.logs for y in (x.a, x.b))
    x.b.root = word(999)
    assert x.status()["state"] in ("unknown", "unverified")
    assert x.sent == [action]


@pytest.mark.parametrize(
    "defect",
    [
        "checkpoint",
        "network",
        "approval",
        "nonce",
        "fee",
        "budget",
        "trust",
        "release",
        "expiry",
    ],
)
def test_stop_before_dispatch(joined, defect):
    x = joined
    ref = x.plan()
    network = None
    if defect == "fee":
        x.b.operator += 1
    if defect == "budget":
        x.a.l1 = x.b.l1 = 301
    if defect == "trust":
        x.trust.write_text(canonical({str(x.chain): {}}))
    if defect == "expiry":
        x.files["TEST-consent"]["expiresAt"] = now() - 1
    if defect == "release":
        x.record["actions"] = ["delegate"]
    if defect == "checkpoint":
        x.b.root = word(302)
    if defect == "nonce":
        x.b.pending += 1
    if defect == "network":
        network = "base-sepolia" if x.chain == 8453 else "base-mainnet"
    if defect == "approval":
        x.files["TEST-consent"]["consentProof"] = "TEST-no"
    with pytest.raises(ValueError):
        x.execute(ref, network)
    assert not x.sent


def test_explicit_chain_is_the_selected_chain(joined):
    x = joined
    x.plan(explicit_chain=True)
    assert not x.sent


def test_cross_network_witness_required(joined):
    x = joined
    x.record["testAcceptance"] = None if x.chain == 8453 else {}
    with pytest.raises(ValueError):
        x.plan()
    assert not x.sent


def test_release_and_index_zero_must_describe_the_same_account(joined):
    x = joined
    x.record["defaultAccount"] = addr(450)
    with pytest.raises(ValueError):
        x.execute(x.plan())
    assert not x.sent


def test_lost_confirmation_is_reconciled_without_permission_or_resend(joined):
    x = joined
    ref = x.plan("delegate")
    x.scenario.lost = True
    first = x.execute(ref)
    assert first["txHash"] == TX and first["state"] == "pending"
    assert first["needsClear"]
    del x.files["TEST-release"], x.files["TEST-consent"]
    x.a.final = x.b.final = 2
    historical = x.status()
    assert historical["state"] == "confirmed" and historical["txHash"] == TX
    assert x.sent == ["delegate"]


def test_withdrawal_must_stop_if_second_observer_reports_a_different_credit(joined):
    ref = joined.plan()
    joined.b.fields["withdrawableOf(address,address)"] = enc("uint256", 16)
    with pytest.raises(ValueError):
        joined.execute(ref)
    assert not joined.sent
