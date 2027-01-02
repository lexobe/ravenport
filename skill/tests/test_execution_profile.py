# SPDX-License-Identifier: MIT
"""TEST new Sepolia execution scope. Public-looking records are all fictional.

Only exercise the existing offline joined fixture. It intercepts proof verification,
all RPC reads, session selection and the final submission boundary.
"""
from copy import deepcopy
import json
import sqlite3

import pytest

from ravenport import admission, cli, common, execution, journal
from . import test_join_public as harness
from .test_preview import TX

joined = harness.joined
pytestmark = pytest.mark.parametrize("joined", [84532], indirect=True, ids=["sepolia"])
PROFILE = "base-sepolia-reviewed-v1"
KEY = "84532:" + PROFILE


def test_review_is_offline_and_bound_to_execution_profile(joined):
    x = joined
    assert execution.PROFILE == PROFILE
    assert tuple(execution.PAIR) == (
        "https://sepolia.base.org",
        "https://base-sepolia.gateway.tenderly.co",
    )
    assert (x.config["rpc"], x.config["secondaryRpc"]) == tuple(execution.PAIR)
    with pytest.raises(ValueError):
        x.dispatch("status", "--review-scope")
    report = x.dispatch(
        "status", "--review-scope", "--wallet-name", x.config["walletName"]
    )
    assert report["executionProfile"] == PROFILE and report["trustKey"] == KEY
    assert (report["primary"], report["secondaryReadOnly"]) == tuple(execution.PAIR)
    assert report["scope"] == x.record["scope"] == common.scope(x.config)
    assert (
        report["chainId"] == 84532
        and not report["authorized"]
        and not report["verifiedNetwork"]
    )
    assert not x.seen and not x.a.logs and not x.b.logs and not x.sent
    without = dict(x.config)
    del without["executionProfile"]
    assert common.scope(without) != report["scope"]
    trust = json.loads(x.trust.read_text())
    assert trust[KEY]["executionProfile"] == x.record["executionProfile"] == PROFILE
    assert common.digest(trust[KEY]) == x.config["trustDigest"]


@pytest.mark.parametrize(
    "problem",
    [
        "wrong-profile",
        "reader-overlap",
        "reversed",
        "same-source",
        "old-source",
        "network",
        "version",
        "protocol",
        "legacy-release",
        "legacy-trust",
        "legacy-scope",
        "trust-cross-profile",
        "proof-cross-profile",
        "expired",
        "not-yet",
        "checkpoint",
    ],
)
def test_admission_profiles_and_anchors_do_not_mix(joined, problem):
    x = joined
    config = x.files["TEST-config"]
    if problem == "wrong-profile":
        config["executionProfile"] = "TEST-other"
    if problem == "reader-overlap":
        config["readerProfile"] = "base-sepolia-tenderly-v1"
    if problem == "reversed":
        config["rpc"], config["secondaryRpc"] = execution.PAIR[::-1]
    if problem == "same-source":
        config["secondaryRpc"] = config["rpc"]
    if problem == "old-source":
        config["secondaryRpc"] = common.ENDPOINTS[84532][1]
    if problem == "network":
        config["network"] = "TEST-wrong"
    if problem == "version":
        config["version"] = 35
    if problem == "protocol":
        config["protocol"] = True
    if problem == "legacy-release":
        del x.record["executionProfile"]
    if problem == "legacy-trust":
        trust = json.loads(x.trust.read_text())
        old = trust.pop(KEY)
        del old["executionProfile"]
        x.trust.write_text(common.canonical({"84532": old}))
    if problem == "legacy-scope":
        legacy = dict(x.config)
        del legacy["executionProfile"]
        x.record["scope"] = common.scope(legacy)
    if problem == "trust-cross-profile":
        trust = json.loads(x.trust.read_text())
        trust[KEY]["executionProfile"] = "base-sepolia-tenderly-v1"
        x.trust.write_text(common.canonical(trust))
    if problem == "proof-cross-profile":
        x.record["executionProfile"] = "base-sepolia-tenderly-v1"
    if problem == "expired":
        x.record["expiresAt"] = common.now()
    if problem == "not-yet":
        x.record["validFrom"] = common.now() + 60
    if problem == "checkpoint":
        x.record["checkpoint"]["height"] = 2
    with pytest.raises((ValueError, KeyError)):
        x.execute(x.plan())
    assert not x.sent


@pytest.mark.parametrize("old_domain", ["release", "approve"])
def test_an_old_decision_is_never_tried_as_a_fallback(joined, monkeypatch, old_domain):
    x = joined
    tried = []

    def verify(kind, document, proof, who):
        tried.append(kind)
        if kind == "execution-" + old_domain:
            raise ValueError("TEST only the obsolete domain would match")

    monkeypatch.setattr(admission, "_verify", verify)
    with pytest.raises(ValueError):
        x.execute(x.plan())
    assert tried and "execution-" + old_domain in tried
    assert set(tried) <= {"execution-release", "execution-approve"} and not x.sent


@pytest.mark.parametrize(
    "changed", ["limits", "timeout", "elapsed", "stale", "fee", "role"]
)
def test_last_checks_stop_without_submission(joined, monkeypatch, changed):
    x = joined
    ref = x.plan()
    original = type(x.b).__call__
    seen = []

    def read(reader, method, *args):
        v = original(reader, method, *args)
        if (
            reader is x.b
            and method == "eth_getBlockByNumber"
            and args[0] == "finalized"
        ):
            seen.append(method)
            if changed == "limits":
                raise ValueError("TEST budget exhausted")
            if changed == "timeout":
                raise TimeoutError("TEST stopped")
            if changed == "elapsed":
                expires = x.files["TEST-consent"]["expiresAt"]
                monkeypatch.setattr(admission, "now", lambda: expires)
        return v

    monkeypatch.setattr(type(x.b), "__call__", read)
    if changed == "stale":
        x.a.timestamp -= 61
        x.b.timestamp -= 61
    if changed == "fee":
        x.a.operator = x.b.operator = 5
    if changed == "role":
        x.record["actions"] = ["delegate"]
    with pytest.raises((ValueError, TimeoutError)):
        x.execute(ref)
    if changed in {"limits", "timeout", "elapsed"}:
        assert seen
    assert not x.sent


def reopen(x, monkeypatch):
    """An independent connection with just the committed journal at restart."""
    replacement = sqlite3.connect(":memory:")
    replacement.row_factory = sqlite3.Row
    x.db.backup(replacement)
    monkeypatch.setattr(cli, "database", lambda config: replacement)
    return replacement


def test_restart_keeps_known_hash_and_holds_on_source_failure(joined, monkeypatch):
    x = joined
    ref = x.plan("delegate")
    x.scenario.lost = True
    first = x.execute(ref)
    assert first["state"] == "pending" and first["txHash"] == TX
    assert {kind for kind, _ in x.seen} == {"execution-release", "execution-approve"}
    approved = [doc for kind, doc in x.seen if kind == "execution-approve"]
    assert all(
        doc["planRef"] == ref and doc["releaseDigest"] == common.digest(x.record)
        for doc in approved
    )
    replacement = reopen(x, monkeypatch)
    try:
        del x.files["TEST-release"], x.files["TEST-consent"]
        old_count = len(x.seen)
        x.a.final = x.b.final = 2
        receipt = x.b.rc
        x.b.rc = None
        unresolved = x.status()
        assert unresolved["state"] in ("pending", "unknown", "unverified")
        assert unresolved["txHash"] == TX
        x.b.rc = receipt
        final = x.status()
        assert final["state"] == "confirmed" and final["finality"] == "finalized"
        assert final["needsClear"] and final["txHash"] == TX
        row = replacement.execute(
            "SELECT state,tx FROM requests WHERE ref=?", (ref,)
        ).fetchone()
        assert tuple(row) == ("confirmed", TX)
        assert len(x.seen) == old_count and x.sent == ["delegate"]
    finally:
        replacement.close()


def test_enablement_does_not_reclassify_existing_ledger(joined, monkeypatch):
    x = joined
    ref = x.plan()
    _, old = journal.lookup(x.db, x.config, ref=ref)
    original = deepcopy(old)
    legacy = dict(x.config, secondaryRpc=common.ENDPOINTS[84532][1])
    del legacy["executionProfile"]
    trust = json.loads(x.trust.read_text())[KEY]
    del trust["executionProfile"]
    legacy["trustDigest"] = common.digest(trust)
    old["scope"] = common.scope(legacy)
    old["requestId"] = old["intent"]["requestId"] = old["step"]["requestId"] = (
        "TEST-legacy"
    )
    legacy_ref = journal.put(x.db, legacy, old)["planRef"]
    assert legacy_ref != ref and original["scope"] != old["scope"]
    with x.db:
        x.db.execute(
            "UPDATE requests SET state='pending',tx=? WHERE ref=?", (TX, legacy_ref)
        )
    for source in (x.a, x.b):
        source.include(old["step"])
        source.final = 2
    with pytest.raises(ValueError):
        x.dispatch(
            "status", "--wallet-name", legacy["walletName"], "--request", "TEST-legacy"
        )
    x.files["TEST-config"] = {k: v for k, v in legacy.items() if k != "walletName"}
    observed = []

    def older(c, *, secondary_source=False):
        url = c["secondaryRpc"] if secondary_source else c["rpc"]
        observed.append(url)
        assert url in common.ENDPOINTS[84532]
        return x.a if url == common.ENDPOINTS[84532][0] else x.b

    monkeypatch.setattr(common, "rpc", older)
    monkeypatch.setattr(cli, "rpc", older)
    result = x.dispatch(
        "status", "--wallet-name", legacy["walletName"], "--request", "TEST-legacy"
    )
    assert result["state"] == "confirmed" and result["txHash"] == TX
    assert set(observed) == set(common.ENDPOINTS[84532])
    assert result["planRef"] == legacy_ref
    with pytest.raises(ValueError):
        x.status()
    with pytest.raises(ValueError):
        x.plan()
    assert not x.sent


@pytest.mark.parametrize("operation", ["plan", "execute", "check"])
def test_complete_old_configuration_is_stopped_before_verification(
    joined, monkeypatch, operation
):
    x = joined
    cfg = x.files["TEST-config"]
    cfg.pop("executionProfile")
    cfg["secondaryRpc"] = common.ENDPOINTS[84532][1]
    old = json.loads(x.trust.read_text())[KEY]
    del old["executionProfile"]
    cfg["trustDigest"] = common.digest(old)
    x.trust.write_text(common.canonical({"84532": old}))
    x.record.pop("executionProfile")
    x.record["scope"] = common.scope(dict(cfg, walletName=x.config["walletName"]))
    monkeypatch.setattr(admission, "_verify", harness.forbid)
    monkeypatch.setattr(cli, "rpc", harness.forbid)
    with pytest.raises(ValueError):
        if operation == "plan":
            x.plan()
        elif operation == "check":
            x.dispatch("status", "--agent-id", "22", "--check-account", *x.flags)
        else:
            x.execute("0" * 64)
    assert not x.sent


def test_read_pin_does_not_grant_execution_and_reverse(joined):
    x = joined
    pin = common.scope(x.config)
    with pytest.raises(ValueError):
        x.dispatch("status", "--read-pin", pin)
    cfg = x.files["TEST-config"]
    cfg.pop("executionProfile")
    cfg["readerProfile"] = "base-sepolia-tenderly-v1"
    review = x.dispatch("status", "--review-scope")
    assert review["readScope"] != pin and not review["executable"]
    with pytest.raises(ValueError):
        x.plan()
    assert not x.sent and not x.seen
