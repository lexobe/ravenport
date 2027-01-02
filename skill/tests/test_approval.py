"""No RPC connections, wallets or signed transactions. Test verifier inputs are synthetic."""

import json
import sqlite3
from copy import deepcopy
from contextlib import closing
from types import SimpleNamespace
import pytest
from eth_account import Account
from eth_account.messages import encode_defunct

from ravenport import admission, ows_live, common, journal
from ravenport.profiles import RELEASE_CANDIDATE, EARLY, OFFICIAL
from ravenport.wallet import _CLI
from .test_release_guard import ready
from .test_preview import addr, ZERO
from .test_public_receipt import word


def test_proof_domain_never_interchangeable():
    # A mathematical recovery fixture, not a signature from an account.
    fixture = "0x" + ("00" * 31 + "01") * 2 + "1b"
    signer = Account.recover_message(
        encode_defunct(text='Ravenport/v36/release\n{"a":1}'), signature=fixture
    ).lower()
    admission._verify("release", {"a": 1}, fixture, signer)
    for kind, data in (
        ("release", {"a": 2}),
        ("approve", {"a": 1}),
        ("test-acceptance", {"a": 1}),
    ):
        with pytest.raises(ValueError):
            admission._verify(kind, data, fixture, signer)


@pytest.mark.parametrize("index", [0, 4, 2**31 - 1])
def test_explicit_index_is_atomic(monkeypatch, tmp_path, index):
    c, b = ready("delegate", 84532)
    c.update(index=index, version=36, protocol=36, fromBlock=1)
    home = tmp_path.resolve()
    (home / ".ows").mkdir()
    monkeypatch.setattr(ows_live, "_identity", lambda p: (0, RELEASE_CANDIDATE))
    original = c["wallet"] if not index else addr(700)
    grant = dict(
        executionProfile=c["executionProfile"],
        scope=common.scope(c),
        chainId=84532,
        validFrom=common.now() - 5,
        expiresAt=common.now() + 60,
        actions=["delegate"],
        authority=addr(701),
        defaultAccount=original,
        checkpoint=dict(height=1, blockHash=word(1), stateRoot=word(2)),
        sellerDigest=common.digest(None),
        testAcceptance=None,
    )
    ticket = dict(reviewer=addr(702), release=dict(record=grant, proof="TEST-proof"))
    monkeypatch.setattr(admission, "_verify", lambda *a: None)
    session = ows_live.Session(
        binary=home / "TEST-fake",
        home=home,
        name=c["walletName"],
        index=index,
        registration=ticket,
    )
    calls = []

    def fake(argv, **kw):
        calls.append(argv)
        if "list" in argv:
            out = (
                f"ID: fixture\nName: {session.name}\n eip155:1 → {original}\n".encode()
            )
        else:
            out = b"{}"
        return SimpleNamespace(returncode=0, stdout=out)

    monkeypatch.setattr(ows_live.subprocess, "run", fake)
    from pathlib import Path

    monkeypatch.setattr(Path, "is_file", lambda _: True)
    assert session.inspect(c)["delegate"]
    step = b["step"]
    session._command(84532, step=step)
    session._command(84532, step=step, wire=b"TEST", port=40000, path="/" + "a" * 48)
    assert len(calls) == 3
    for cmd in calls[1:]:
        assert (
            cmd[cmd.index("--index") + 1] == str(index)
            and cmd[cmd.index("--chain") + 1] == "84532"
        )
        assert "TEST" not in cmd and cmd[cmd.index("--wallet") + 1] == session.name
    if index:
        grant["defaultAccount"] = addr(703)
        with pytest.raises(ValueError):
            session.inspect(c)
    with pytest.raises(ValueError):
        session.inspect(dict(c, index=index + 1))


@pytest.mark.parametrize("pin", [OFFICIAL, EARLY, _CLI])
def test_no_older_send(monkeypatch, tmp_path, pin):
    monkeypatch.setattr(ows_live, "_identity", lambda p: (0, pin))
    with pytest.raises(ValueError, match="pipe binary"):
        ows_live.Session(binary=tmp_path / "TEST", home=tmp_path, name="TEST", index=0)


def test_fresh_journal_cannot_repeat_business_or_nonce(tmp_path):
    c, b = ready("delegate", 84532)
    c["stateDir"] = str(tmp_path / "first")
    b["intent"]["agreement"] = "TEST-agreement"
    b["step"]["action"] = "create"
    ows_live._lock(tmp_path, c, b)
    original = deepcopy(b)
    b["requestId"] = "other"
    b["step"]["nonce"] += 3
    b["step"]["authorizationNonce"] += 3
    with pytest.raises(ValueError, match="already reserved"):
        ows_live._lock(tmp_path, c, b)
    b["intent"]["agreement"] = "different"
    with pytest.raises(ValueError, match="state directory"):
        ows_live._lock(tmp_path, dict(c, stateDir=str(tmp_path / "other")), b)
    b["step"]["nonce"] = original["step"]["authorizationNonce"]
    with pytest.raises(ValueError, match="already reserved"):
        ows_live._lock(tmp_path, c, b)


def test_durable_hash_and_no_payload(tmp_path):
    c, b = ready("withdraw", 84532)
    c["stateDir"] = str((tmp_path / "journal").resolve())
    ref = common.digest(b)
    with closing(common.database(c)) as db:
        journal.put(db, c, b)
        journal.reserve(db, c, ref, b)
    ows_live._lock(tmp_path, c, b)
    ows_live._remember(tmp_path, c, b, word(15))
    with closing(common.database(c)) as db:
        row, _ = journal.lookup(db, c, request=b["requestId"])
        assert row["tx"] == word(15)
    with closing(sqlite3.connect(tmp_path / "ravenport-reservations.sqlite3")) as db:
        row = db.execute("SELECT * FROM attempts").fetchone()
        assert len(row) == 4 and row[2:] == (ref, word(15))
    with pytest.raises(ValueError):
        ows_live._remember(tmp_path, c, b, word(16))


@pytest.mark.parametrize(
    "issue",
    [
        "valid",
        "expired",
        "short",
        "mismatch",
        "noBudget",
        "code",
        "wrongOwner",
        "token",
    ],
)
def test_seller_at_commit(issue):
    seller, token = addr(90), ZERO if issue != "token" else addr(91)
    d = dict(
        sellerOwner=seller,
        agreement="TEST",
        sellerId=3,
        bondToken=token,
        bondRequired=20,
    )
    proof = dict(
        agreement="TEST",
        wallet=seller,
        checkedAt=common.now() - 3,
        validUntil=common.now() + 50,
        setupMaxWei=1,
        acceptMaxWei=2,
        clearMaxWei=3,
        exitReserveWei=4,
        bondRequired=20,
        bondToken=token,
    )
    d["sellerProof"] = proof
    if issue == "expired":
        proof["validUntil"] = common.now()
    if issue == "mismatch":
        proof["agreement"] = "other"
    if issue == "noBudget":
        proof["exitReserveWei"] = 0
    s = SimpleNamespace(
        registry=lambda: addr(99),
        tag="0x1",
        r=lambda m, *a: (
            ("0x01" if issue == "code" else "0x")
            if m == "eth_getCode"
            else hex(29 if issue == "short" else 30)
        ),
        view=lambda _, method, *a: (
            (addr(777) if issue == "wrongOwner" else seller,)
            if method == "ownerOf"
            else (19,)
        ),
    )
    if issue == "valid":
        admission.seller_check(s, dict(intent=d, preview={}))
    else:
        with pytest.raises(ValueError):
            admission.seller_check(s, dict(intent=d, preview={}))


@pytest.mark.parametrize("issue", ["good", "duplicate", "wrong", "missing", "removed"])
def test_log_pages(monkeypatch, issue):
    pages = []

    class Stub:
        def __init__(self, *a, **kw):
            pass

        def request(self, _, url, data, *a):
            q = json.loads(data)
            self.result = hex(84532)
            if q["method"] == "eth_getLogs":
                query = q["params"][0]
                lo, hi = (int(query[k], 16) for k in ("fromBlock", "toBlock"))
                pages.append((lo, hi))
                row = dict(
                    removed=issue == "removed",
                    blockNumber=hex(hi + 1 if issue == "wrong" else hi),
                    blockHash=word(hi),
                    logIndex="0x0",
                )
                self.result = (
                    None
                    if issue == "missing"
                    else [row] * (2 if issue == "duplicate" else 1)
                )

        def getresponse(self):
            return SimpleNamespace(
                status=200,
                read=lambda n: json.dumps(
                    dict(jsonrpc="2.0", id=1, result=self.result)
                ).encode(),
            )

        def close(self):
            pass

    monkeypatch.setattr(common.http.client, "HTTPSConnection", Stub)
    query = dict(fromBlock="0x1", toBlock=hex(401))
    read = common.rpc(dict(chainId=84532, rpc=common.ENDPOINTS[84532][0]))
    if issue == "good":
        assert len(read("eth_getLogs", query)) == 3
        assert pages == [(1, 200), (201, 400), (401, 401)]
    else:
        with pytest.raises(ValueError):
            read("eth_getLogs", query)
