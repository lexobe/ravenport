"""Local-only user workflow. A note cannot prove execution or receipt by a counterparty."""

import io
import json
import time
from pathlib import Path
import sys
from types import SimpleNamespace
from unittest.mock import patch
import pytest
from ravenport import cli, journal


def exercise(config, *args, body=None):
    argv = cli.parser().parse_args(["--config", str(config), *args])
    stdin = SimpleNamespace(buffer=io.BytesIO(json.dumps(body).encode()))
    with (
        patch.object(sys, "stdin", stdin),
        patch.object(cli, "rpc", side_effect=AssertionError),
        patch.object(journal.wallet, "submit", side_effect=AssertionError),
    ):
        return cli.dispatch(argv)


def test_ordered_permissions(tmp_path):
    tmp = Path(tmp_path).resolve()
    config = tmp / "local.json"
    config.write_text(
        json.dumps(
            dict(
                chainId=31337,
                local=True,
                offlineRecords=True,
                proxy="0x" + "12" * 20,
                nesp="0x" + "34" * 20,
                stateDir=str(tmp / "state"),
            )
        )
    )
    expiry = int(time.time()) + 120
    payload = dict(orderId=8, evidenceDigest="0x" + "bc" * 32, expiresAt=expiry)
    delivery = exercise(
        config, "plan", "deliver", body=dict(payload, requestId="TEST-one")
    )
    review = exercise(
        config,
        "plan",
        "review",
        body=dict(payload, requestId="TEST-two", decision="reject"),
    )
    a, b = delivery["planRef"], review["planRef"]
    grant = tmp / "grant.json"
    grant.write_text(json.dumps(dict(approved=True, planRefs=[a, b], expiresAt=expiry)))
    with pytest.raises(ValueError):
        exercise(config, "execute", b, "--approval", str(grant))
    for ref in (a, b):
        result = exercise(config, "execute", ref, "--approval", str(grant))
        assert (
            result["state"] == "local"
            and result["sent"] is result["verifiedOnChain"] is False
        )
        with pytest.raises(ValueError):
            exercise(config, "execute", ref, "--approval", str(grant))
    result = exercise(config, "status", "--request", "TEST-two")
    assert result["decision"] == "reject" and result["orderId"] == 8
    with pytest.raises(ValueError):
        exercise(config, "plan", "pay", body=payload)
    with pytest.raises(ValueError):
        exercise(
            config,
            "plan",
            "review",
            body=dict(
                payload, requestId="TEST-other", decision="approve", keyfile="no"
            ),
        )


def test_disappearing_receipt_blocks_reservation():
    from .test_acceptance import TestRecovery

    case = TestRecovery("test_lost_confirmation_resolves_without_resubmission")
    case.setUp()
    try:
        assert case.execute()["state"] == "confirmed"
        original = case.read.tx
        case.read.tx = None
        result = case.recover()
        assert result["state"] == "unknown" and "txHash" in result
        assert journal.lookup(case.db, case.c, ref=case.ref)[0]["state"] == "unknown"
        case.read.tx = original
        assert case.recover()["state"] == "confirmed"
        case.submit.assert_called_once()
    finally:
        case.doCleanups()
