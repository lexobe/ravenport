# SPDX-License-Identifier: MIT
"""TEST v36 role separation. Synthetic records, in-memory journal, no signer or RPC."""
from copy import deepcopy
from itertools import combinations
import json

import pytest

from ravenport import admission, cli, common, execution
from . import test_join_public as harness
from .test_planning import context
from .test_preview import B, S, ZERO, addr

joined = harness.joined
PROFILE = "base-sepolia-reviewed-v1"
TRUST_KEY = "84532:" + PROFILE
ROLES = dict(reviewer=addr(301), authority=addr(303), buyer=B, seller=S)


def trust(roles):
    return dict(
        chainId=84532,
        executionProfile=PROFILE,
        testReviewer=None,
        reviewer=roles["reviewer"],
        authority=roles["authority"],
        testRoles=deepcopy(roles),
    )


def pair():
    # Same synthetic operator label, different account positions and public addresses.
    template, _, _ = context(84532)
    template.update(
        testRoles=deepcopy(ROLES),
        trustDigest=common.digest(trust(ROLES)),
        walletName="TEST-one-controller",
        version=36,
        protocol=36,
    )
    buyer = dict(deepcopy(template), wallet=B, index=3, executor=addr(151))
    seller = dict(deepcopy(template), wallet=S, index=4, executor=addr(152))
    return buyer, seller


def test_same_operator_can_use_distinct_role_addresses():
    buyer, seller = pair()
    original = deepcopy((buyer, seller))
    assert buyer["walletName"] == seller["walletName"]
    assert execution.test_roles(buyer) == execution.test_roles(seller) == ROLES
    assert execution.check_test_pair(buyer, seller) == ROLES
    assert common.scope(buyer) != common.scope(seller)
    seller["walletName"] = "TEST-another-label"
    assert execution.check_test_pair(buyer, seller) == ROLES
    seller["walletName"] = buyer["walletName"]
    assert (buyer, seller) == original


@pytest.mark.parametrize("left,right", list(combinations(ROLES, 2)))
def test_all_six_role_collisions_are_rejected(left, right):
    buyer, seller = pair()
    shared = dict(ROLES)
    shared[right] = shared[left]
    for cfg, side in ((buyer, "buyer"), (seller, "seller")):
        cfg.update(
            wallet=shared[side],
            testRoles=shared,
            trustDigest=common.digest(trust(shared)),
        )
        with pytest.raises(ValueError):
            execution.test_roles(cfg)
    with pytest.raises(ValueError):
        execution.check_test_pair(buyer, seller)


@pytest.mark.parametrize("role", list(ROLES))
@pytest.mark.parametrize(
    "value", [ZERO, None, False, "0x1234", "0x" + "AB" * 20, addr(301) + " "]
)
def test_each_role_requires_a_canonical_nonzero_address(role, value):
    buyer, _ = pair()
    buyer["testRoles"][role] = value
    with pytest.raises(ValueError):
        execution.test_roles(buyer)


@pytest.mark.parametrize("key", [*ROLES, "extra"])
def test_exact_roster_required(key):
    buyer, _ = pair()
    if key == "extra":
        buyer["testRoles"]["other"] = addr(177)
    else:
        del buyer["testRoles"][key]
    with pytest.raises(ValueError):
        execution.test_roles(buyer)


@pytest.mark.parametrize("chain", [31337, 8453, 1])
def test_foreign_context_cannot_carry_sepolia_roles(chain):
    buyer, seller = pair()
    for cfg in (buyer, seller):
        cfg.update(chainId=chain)
        with pytest.raises(ValueError):
            execution.test_roles(cfg)
    with pytest.raises(ValueError):
        execution.check_test_pair(buyer, seller)


def test_opt_in_scope_is_not_the_legacy_scope():
    buyer, seller = pair()
    legacy = deepcopy(buyer)
    del legacy["testRoles"]
    assert execution.test_roles(legacy) is None
    assert common.scope(buyer) != common.scope(legacy)
    with pytest.raises(ValueError):
        execution.check_test_pair(legacy, seller)
    for role in ROLES:
        changed = deepcopy(buyer)
        changed["testRoles"][role] = addr(506)
        assert common.scope(changed) != common.scope(buyer)


@pytest.mark.parametrize("sender", [addr(301), addr(303), addr(812)])
def test_only_a_trading_role_can_be_the_actor(sender):
    buyer, _ = pair()
    with pytest.raises(ValueError):
        execution.test_roles(dict(buyer, wallet=sender))


@pytest.mark.parametrize(
    "field,value",
    [
        ("proxy", addr(440)),
        ("nesp", addr(441)),
        ("implementation", addr(442)),
        ("validator", addr(443)),
        ("recipient", addr(444)),
        ("registry", addr(445)),
        ("delegate", addr(446)),
        ("delegateHash", "0x" + "a1" * 32),
        ("historyDigest", "1" * 64),
        ("fromBlock", 17),
        ("trustDigest", "2" * 64),
        ("rpc", "https://test.invalid"),
        ("executionProfile", "TEST-different"),
        ("readerProfile", "base-sepolia-tenderly-v1"),
        ("protocol", 35),
        ("wallet", B),
        ("testRoles", dict(ROLES, reviewer=addr(451))),
    ],
)
def test_pair_rejects_one_sided_changes(field, value):
    buyer, seller = pair()
    seller[field] = value
    with pytest.raises(ValueError):
        execution.check_test_pair(buyer, seller)


def test_symmetric_bad_digest_and_reversed_senders_are_rejected():
    buyer, seller = pair()
    with pytest.raises(ValueError):
        execution.check_test_pair(seller, buyer)
    with pytest.raises(ValueError):
        execution.check_test_pair(
            dict(buyer, trustDigest="0" * 64), dict(seller, trustDigest="0" * 64)
        )


@pytest.mark.parametrize("value", [None, "", ZERO, "0x" + "aB" * 20, *ROLES.values()])
def test_fee_recipient_is_canonical_and_distinct(value):
    buyer, seller = pair()
    for c in (buyer, seller):
        c["recipient"] = value
        with pytest.raises(ValueError):
            execution.test_roles(c)
    with pytest.raises(ValueError):
        execution.check_test_pair(buyer, seller)


@pytest.mark.parametrize("field", ["proxy", "nesp", "recipient"])
def test_identical_incomplete_route_does_not_count_as_match(field):
    buyer, seller = pair()
    for c in (buyer, seller):
        del c[field]
    with pytest.raises(ValueError):
        execution.check_test_pair(buyer, seller)


@pytest.mark.parametrize("joined", [84532], indirect=True, ids=["TEST-software"])
class TestControlledRegistration:
    @pytest.fixture
    def controlled(self, joined):
        x = joined
        x.old_scope = x.record["scope"]
        x.old_entry = json.loads(x.trust.read_text())[TRUST_KEY]
        entry = trust(ROLES)
        assert x.old_entry == {k: v for k, v in entry.items() if k != "testRoles"}
        x.trust.write_text(common.canonical({TRUST_KEY: entry}))
        x.config.update(testRoles=deepcopy(ROLES), trustDigest=common.digest(entry))
        x.files["TEST-config"].update(
            testRoles=deepcopy(ROLES), trustDigest=x.config["trustDigest"]
        )
        x.record["scope"] = common.scope(x.config)
        # The other side is a public configuration, never a second consent.
        peer = deepcopy(x.files["TEST-config"])
        peer.pop("walletName", None)
        peer.pop("stateDir", None)
        peer.update(wallet=B, index=3, executor=addr(152))
        x.files["TEST-other"] = peer
        x.flags.extend(["--test-peer", "TEST-other"])
        return x

    def test_unchanged_proof_domains_no_extra_prompt(self, controlled):
        x = controlled
        assert "testRoles" not in x.record and x.old_scope != x.record["scope"]
        report = x.dispatch(
            "status", "--review-scope", "--wallet-name", x.config["walletName"]
        )
        assert report["scope"] == x.record["scope"] and not report["authorized"]
        assert not x.seen and not x.sent and not x.a.logs and not x.b.logs
        ref = x.plan()
        state = x.execute(ref)
        assert state["state"] == "pending" and x.sent == ["withdraw"]
        assert {kind for kind, _ in x.seen} == {
            "execution-release",
            "execution-approve",
        }
        for kind, doc in x.seen:
            if kind == "execution-release":
                assert doc == x.record
            else:
                assert doc["planRef"] == ref and doc["releaseDigest"] == common.digest(
                    x.record
                )
        x.a.final = x.b.final = 2
        assert x.status()["state"] == "confirmed"
        assert x.sent == ["withdraw"]

    @pytest.mark.parametrize(
        "case",
        [
            "old-entry",
            "old-reference",
            "old-scope",
            "old-digest",
            "stale-approval",
            "missing-review",
            "wrong-review",
            "missing-decision",
            "wrong-decision",
            "wrong-authority",
            "mismatched-roster",
            "extra-release-field",
        ],
    )
    def test_legacy_or_incomplete_authority_cannot_submit(self, controlled, case):
        x = controlled
        ref = x.plan()
        if case == "old-entry":
            x.trust.write_text(common.canonical({TRUST_KEY: x.old_entry}))
        elif case == "old-reference":
            x.files["TEST-consent"]["planRef"] = "f" * 64
        elif case == "old-scope":
            x.record["scope"] = x.old_scope
        elif case == "old-digest":
            x.files["TEST-config"]["trustDigest"] = common.digest(x.old_entry)
        elif case == "stale-approval":
            x.files["TEST-consent"]["expiresAt"] = common.now()
        elif case == "missing-review":
            del x.files["TEST-release"]["proof"]
        elif case == "wrong-review":
            x.files["TEST-release"]["proof"] = "TEST-decision"
        elif case == "missing-decision":
            del x.files["TEST-consent"]["consentProof"]
        elif case == "wrong-decision":
            x.files["TEST-consent"]["consentProof"] = "TEST-review"
        elif case == "wrong-authority":
            x.record["authority"] = addr(780)
        elif case == "mismatched-roster":
            changed = trust(dict(ROLES, buyer=addr(840)))
            x.trust.write_text(common.canonical({TRUST_KEY: changed}))
        else:
            x.record["testRoles"] = ROLES
        with pytest.raises((ValueError, KeyError)):
            x.execute(ref)
        assert not x.sent

    @pytest.mark.parametrize("role", ["reviewer", "authority"])
    def test_declared_signer_cannot_be_another_role(self, controlled, role):
        x = controlled
        other = ROLES["buyer"]
        changed = trust(ROLES)
        changed[role] = other
        x.trust.write_text(common.canonical({TRUST_KEY: changed}))
        c = dict(x.config, trustDigest=common.digest(changed))
        grant = dict(
            reviewer=changed["reviewer"],
            testReviewer=None,
            release={"record": dict(x.record, authority=changed["authority"])},
        )
        with pytest.raises(ValueError):
            admission.trusted(x.trust.parent, c, grant)
        assert not x.seen and not x.sent

    def test_pair_cli_is_offline_without_any_grant(self, controlled, monkeypatch):
        x = controlled
        buyer, seller = pair()
        for cfg, name in [(buyer, "TEST-config"), (seller, "TEST-other")]:
            x.files[name] = {k: v for k, v in cfg.items() if k != "walletName"}
        monkeypatch.setattr(cli, "rpc", harness.forbid)
        report = x.dispatch("status", "--test-pair", "TEST-other")
        assert report["authorized"] is False and report["verifiedNetwork"] is False
        assert not x.seen and not x.sent
        x.files["TEST-other"]["wallet"] = B
        with pytest.raises(ValueError):
            x.dispatch("status", "--test-pair", "TEST-other")

    def test_account_check_includes_peer_without_approving_any_action(self, controlled):
        x = controlled
        x.record["actions"] = ["delegate", "accept", "clearDelegate"]
        report = x.dispatch("status", "--agent-id", "22", "--check-account", *x.flags)
        assert report["capability"]["wallet"] == S
        assert not report["capability"]["authority"]
        assert {kind for kind, _ in x.seen} == {"execution-release"} and not x.sent

    @pytest.mark.parametrize("stage", ["plan", "account", "execute"])
    @pytest.mark.parametrize(
        "change",
        ["missing", "different-table", "wrong-buyer", "other-route", "bad-digest"],
    )
    def test_active_operations_recheck_the_peer(self, controlled, stage, change):
        x = controlled
        x.record["actions"] = ["delegate", "accept", "clearDelegate", "withdraw"]
        # A peer mismatch after a sound plan must stop before the submission boundary.
        ref = x.plan() if stage == "execute" else None
        peer = x.files["TEST-other"]
        if change == "missing":
            del x.flags[-2:]
        elif change == "different-table":
            peer["testRoles"]["reviewer"] = addr(202)
            peer["trustDigest"] = common.digest(trust(peer["testRoles"]))
        elif change == "wrong-buyer":
            peer["wallet"] = S
        elif change == "other-route":
            peer["proxy"] = addr(203)
        elif change == "bad-digest":
            peer["trustDigest"] = "f" * 64
        with pytest.raises(ValueError):
            if stage == "plan":
                x.plan()
            elif stage == "account":
                x.dispatch("status", "--agent-id", "22", "--check-account", *x.flags)
            else:
                x.execute(ref)
        assert not x.sent

    @pytest.mark.parametrize("reset_trust", [False, True])
    def test_leaving_test_scope_cannot_reuse_test_permission(
        self, controlled, reset_trust
    ):
        x = controlled
        ref = x.plan()
        del x.flags[-2:]
        del x.files["TEST-config"]["testRoles"]
        if reset_trust:
            x.trust.write_text(common.canonical({TRUST_KEY: x.old_entry}))
            x.files["TEST-config"]["trustDigest"] = common.digest(x.old_entry)
        with pytest.raises(ValueError):
            x.execute(ref)
        with pytest.raises(ValueError):
            x.status()
        assert not x.sent

    def test_previous_uncontrolled_release_cannot_approve_the_test_roster(
        self, controlled
    ):
        x = controlled
        x.record["scope"] = x.old_scope
        with pytest.raises(ValueError):
            x.plan()
        assert not x.sent
