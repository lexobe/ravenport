"""TEST mock exchanges only. No transport, keys, accounts or actual signing."""

import json
from unittest.mock import Mock

import pytest
from eth_abi import encode

from ravenport import wallet
from ravenport.common import digest, now, scope
from ravenport.ows_bridge import MemoryProcess, run


def addr(i):
    return "0x" + format(i, "040x")


def sample(action, mode="ok"):
    c = dict(
        chainId=31337,
        index=0,
        testFixture=True,
        local=True,
        walletName="TEST-local",
        wallet=addr(21),
        nesp=addr(22),
        proxy=addr(23),
        delegate=addr(24),
        executor=addr(25),
        walletProfile="ows-pipe",
        providerSha256=wallet._CLI,
    )
    expiry = now() + 500
    intent = dict(
        requestId="TEST-" + action,
        expiresAt=expiry,
        maxFeeWei=800000,
        exitReserveWei=500,
    )
    if action == "withdraw":
        intent.update(token=wallet._ZERO, expectedCredit=60)
        extra = dict(asset=wallet._ZERO, withdrawable=60)
        to, data, target = (
            c["nesp"],
            "0x51cff8d9" + encode(["address"], [wallet._ZERO]).hex(),
            None,
        )
    else:
        intent.update(orderId=5, agentId=7)
        to, data = c["executor"], "0x"
        target = c["delegate"] if action == "delegate" else wallet._ZERO
        extra = dict(orderId=5, authorizationTarget=target)
        if action == "delegate":
            extra.update(termsHash="0x" + "ab" * 32, bondRequired=20000, escrow=100000)
    tx = dict(to=to, data=data, value="0x0")
    preview = dict(
        authorized=False,
        broadcast=False,
        action=action,
        version=36,
        chainId=31337,
        nesp=c["nesp"],
        proxy=c["proxy"],
        wallet=c["wallet"],
        calls=[tx],
        **extra,
    )
    step = dict(
        requestId=intent["requestId"],
        expiresAt=expiry,
        action=action,
        chainId=31337,
        payer=c["wallet"],
        sender=c["wallet"],
        actor=c["wallet"],
        broadcaster="ows",
        to=to,
        data=data,
        valueWei=0,
        nonce=3,
        gasLimit=80000,
        maxFeePerGas=10,
        maxPriorityFeePerGas=1,
        gasCostLimitWei=800000,
        authorizationTarget=target,
        authorizationNonce=4 if target else None,
    )
    body = dict(
        action=action,
        requestId=intent["requestId"],
        expiresAt=expiry,
        preview=preview,
        scope=scope(c),
        intent=intent,
        step=step,
        exitReserveWei=500,
    )
    permit = dict(approved=True, expiresAt=expiry - 1, planRef=digest(body))
    marker = "0xef0100" + c["delegate"][2:] if action == "clearDelegate" else "0x"
    return c, body, permit, MemoryProcess(c["wallet"], 3, mode=mode, marker=marker)


@pytest.mark.parametrize(
    "action,kind", [("withdraw", 2), ("delegate", 4), ("clearDelegate", 4)]
)
def test_pipe_shape_and_consumption(action, kind):
    c, b, p, m = sample(action)
    before = digest(b)
    tx = run(c, b, p, m)
    assert len(tx) == 66 and tx.startswith("0x") and digest(b) == before
    assert m.calls[-1][0] == "send-tx" and m.calls[-1][1] > 0 and m.calls[-1][2] == kind
    assert m.calls[:-1] == ((("authorization", 0, 0),) if kind == 4 else ())
    assert not any(wallet.capabilities(c).values())
    assert b["step"]["data"] not in json.dumps(m.calls)
    with pytest.raises(ValueError):
        run(c, b, p, m)
    assert len(m.calls) == (2 if kind == 4 else 1)


@pytest.mark.parametrize(
    "section,key,value",
    [
        ("config", "testFixture", False),
        ("config", "local", False),
        ("config", "index", True),
        ("config", "walletProfile", "ows-1.4.6"),
        ("config", "providerSha256", "f" * 64),
        ("config", "walletName", "personal"),
        ("config", "chainId", 84532),
        ("config", "chainId", 8453),
        ("config", "proxy", addr(98)),
        ("permit", "approved", 1),
        ("permit", "expiresAt", 1),
        ("permit", "extra", None),
        ("body", "requestId", "TEST-other"),
        ("body", "scope", "0" * 64),
        ("body", "expiresAt", 1),
        ("body", "exitReserveWei", 0),
        ("intent", "requestId", "TEST-other"),
        ("intent", "orderId", 6),
        ("intent", "maxFeeWei", 1),
        ("intent", "expiresAt", 1),
        ("intent", "signature", None),
        ("intent", "wallet", addr(99)),
        ("preview", "authorizationTarget", wallet._ZERO),
        ("preview", "chainId", 1),
        ("preview", "authorized", True),
        ("preview", "broadcast", True),
        ("preview", "calls", []),
        ("preview", "version", 33),
        ("preview", "action", "clearDelegate"),
        ("step", "action", "withdraw"),
        ("step", "actor", addr(98)),
        ("step", "payer", addr(98)),
        ("step", "broadcaster", "untrusted"),
        ("step", "to", addr(98)),
        ("step", "nonce", 2),
        ("step", "authorizationNonce", 3),
        ("step", "authorizationTarget", wallet._ZERO),
        ("step", "gasCostLimitWei", 1),
        ("step", "chainId", 1),
        ("step", "valueWei", 1),
    ],
)
def test_shifted_fields_rejected_even_with_recomputed_digest(section, key, value):
    c, b, p, m = sample("delegate")
    item = {"config": c, "body": b, "permit": p, **b}[section]
    item[key] = value
    p["planRef"] = digest(b)
    with pytest.raises(ValueError):
        run(c, b, p, m)
    assert m.calls == ()


def test_nonprocess_and_stale_permit():
    c, b, p, m = sample("withdraw")
    callback = Mock()
    with pytest.raises(ValueError):
        run(c, b, p, callback)
    callback.assert_not_called()
    b["intent"]["expectedCredit"] = 30
    with pytest.raises(ValueError):
        run(c, b, p, m)
    p["planRef"] = digest(b)
    with pytest.raises(ValueError):
        run(c, b, p, m)
    assert m.calls == ()


@pytest.mark.parametrize(
    "action,mode",
    [
        ("withdraw", "lost"),
        ("withdraw", "invalid-reply"),
        ("delegate", "lost"),
        ("delegate", "invalid-auth"),
        ("clearDelegate", "lost"),
        ("clearDelegate", "invalid-reply"),
    ],
)
def test_unknown_never_retried(action, mode):
    c, b, p, m = sample(action, mode)
    with pytest.raises(RuntimeError, match="Reconcile") as exc:
        run(c, b, p, m)
    calls = m.calls
    assert sum(x[0] == "send-tx" for x in calls) == int(mode != "invalid-auth")
    assert "0x" not in str(exc.value)
    with pytest.raises(ValueError):
        run(c, b, p, m)
    assert m.calls == calls


def test_no_marker_replacement_and_no_blind_clearing():
    for action in ("delegate", "clearDelegate"):
        c, b, p, m = sample(action)
        m.marker = "0xef0100" + addr(94)[2:]
        with pytest.raises(ValueError):
            run(c, b, p, m)
        assert not m.calls


@pytest.mark.parametrize("action", ["withdraw", "delegate", "clearDelegate"])
@pytest.mark.parametrize("mode", ["ok", "lost"])
def test_journal_handoff_and_replay(action, mode):
    """Explicit test injection, with no local files or transaction execution."""
    import sqlite3
    from contextlib import closing
    from unittest.mock import patch

    from ravenport import common, journal

    c, b, p, m = sample(action, mode)
    c["stateDir"] = "TEST-memory"
    header = dict(number="0xa", hash="0x" + "01" * 32, transactions=[])
    b["preview"].update(block=header["number"], blockHash=header["hash"])
    p["planRef"] = digest(b)
    s = b["step"]

    def read(method, *args):
        if method == "eth_getBlockByNumber":
            return header
        if method == "eth_getTransactionCount":
            return hex(s["nonce"])
        if method == "eth_getCode":
            return m.marker
        if method == "eth_getTransactionByHash":
            result = {
                "hash": args[0],
                "chainId": hex(31337),
                "type": "0x2",
                "from": s["sender"],
                "to": s["to"],
                "input": s["data"],
                "value": hex(s["valueWei"]),
                "nonce": hex(s["nonce"]),
                "gas": hex(s["gasLimit"]),
                "maxFeePerGas": hex(s["maxFeePerGas"]),
                "maxPriorityFeePerGas": hex(s["maxPriorityFeePerGas"]),
            }
            if action != "withdraw":
                result.update(
                    type="0x4",
                    authorizationList=[
                        dict(
                            chainId=hex(31337),
                            address=s["authorizationTarget"],
                            nonce=hex(s["authorizationNonce"]),
                        )
                    ],
                )
            return result
        if method == "eth_getTransactionReceipt":
            return None
        raise AssertionError("Unexpected test request")

    with closing(sqlite3.connect(":memory:")) as db:
        with (
            patch.object(common, "Path") as path,
            patch.object(common.sqlite3, "connect", return_value=db),
            patch.object(common.os, "getuid", return_value=123),
        ):
            root = path.return_value
            root.resolve.return_value = root
            root.stat.return_value.st_uid = 123
            root.stat.return_value.st_mode = 0o700
            root.__truediv__.return_value.is_symlink.return_value = False
            assert common.database(c) is db
        ref = journal.put(db, c, b)["planRef"]
        with (
            patch.object(journal, "prepare", return_value=b),
            patch.object(wallet, "submit", side_effect=AssertionError) as real,
        ):
            result = journal.execute(db, c, read, ref, p, memory_process=m)
            assert result["state"] == ("pending" if mode == "ok" else "unknown")
            assert ("txHash" in result) == (mode == "ok")
            assert len(m.calls) == (1 if action == "withdraw" else 2)
            other = MemoryProcess(m.sender, m.nonce, marker=m.marker)
            with pytest.raises(ValueError):
                journal.execute(db, c, read, ref, p, memory_process=other)
            assert not other.calls
            real.assert_not_called()
        record = journal.lookup(db, c, ref=ref)[0]
        assert record["state"] == result["state"] and record["reservation"]
