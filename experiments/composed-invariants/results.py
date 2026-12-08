"""Builds results.json from the outputs run.sh leaves in OUT_DIR.

    python3 -I experiments/composed-invariants/results.py OUT_DIR RUNS DEPTH > experiments/composed-invariants/results.json

Verdict per claim:
  NOT VERIFIED  a counterexample check passed (it reproduces a violation), or an evidence check failed;
  INCONCLUSIVE  a check was skipped, timed out or missing, or a coverage counter stayed at 0;
  VERIFIED      every evidence check passed and every coverage counter is above 0.
"""

import glob
import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.dont_write_bytecode = True
import counters  # noqa: E402

INV = "forge:ComposedInvariantsTest."
PROBE = "forge:ComposedProbesTest."
FORK = "forge:ComposedRegistryForkTest."
REPRO_INVARIANT = "FOUNDRY_INVARIANT_RUNS=512 FOUNDRY_INVARIANT_DEPTH=256 forge test --match-path test/invariant/ComposedInvariants.t.sol"
REPRO_PROBE = "forge test --match-path test/invariant/ComposedProbes.t.sol --match-test "
REPRO_FORK = "BASE_RPC_URL=<base mainnet rpc> forge test --match-path test/invariant/ComposedRegistryFork.t.sol"
REPRO_HALMOS = "FOUNDRY_DYNAMIC_TEST_LINKING=false halmos --match-contract {c} --match-test '^{t}\\('"

# NESP's accept gate, one Halmos check per entry-point group (create, lifecycle, windows, admin and withdraw).
NESP_HALMOS = ["halmos:NespStateMachineSymbolicTest.check_createdOrderStartsInitialized"] + [
    "halmos:NespStateMachineSymbolicTest.check_%s_%s" % (p, g)
    for p in ("initializedExit", "cancelledTerminal") for g in ("create", "lifecycle", "windows", "admin")]

CLAIMS = [
    {
        "id": "P1",
        "claim": "A Ravenport order whose contractor agent slot is filled reaches Disputing or Forfeited in NESP only if "
                 "order.contractor called acceptOrder, and the slot carried a signature of ownerOf(agentId) at placement "
                 "over the SPEC 2.2 digest of the call's own parameters (client = caller, bound nesp).",
        "spec": ["1", "2.2", "7.4"],
        "trust": [
            "the identity registry's ownerOf is honest (see P1-registry for the registry SPEC 8 names)",
            "an ERC-1271 owner answers isValidSignature for its own key",
            "keccak256 is collision-free",
            "order.contractor is the wallet the agent owner named in the signed auth; acceptance is by that wallet",
        ],
        "evidence": [INV + "invariant_P1_AntiSmear", PROBE + "test_P1_UnacceptedOrderCanOnlyBeCancelledWithFullRefund",
                     PROBE + "test_P1_FakeRegistryBindsItselfNotTheRealAgent"] + NESP_HALMOS + [
                     "halmos:RavenportSymbolicTest.check_placeOrderNeedsOwnerSignatureOverCallParams",
                     "halmos:RavenportSymbolicTest.check_digestBindsEveryField",
                     "mutant:sig-ignored", "mutant:client-not-bound", "mutant:hash-unsigned"],
        "counterexamples": [],
        "coverage": ["P1.disputeOnFilledContractorSlot", "P1.forfeitOnFilledContractorSlot",
                     "smear.attempt.disputeUnaccepted", "smear.attempt.acceptByNonContractor"],
    },
    {
        "id": "P1-registry",
        "claim": "P1 holds for agents of the registry SPEC 8 names (0x8004A169...a432 on Base) without trusting any "
                 "single key.",
        "spec": ["7.4", "8"],
        "trust": [],
        "evidence": [],
        "counterexamples": [FORK + "test_RegistryTrust_UpgradeableByOneEoa",
                            FORK + "test_RegistryTrust_OwnerUpgradeDefeatsAntiSmear"],
        "coverage": [],
        "attack_cost": "one signature from the registry owner EOA (0x5472...2603 at block 67112655): upgradeToAndCall "
                       "to an implementation whose ownerOf names the attacker; no delay",
    },
    {
        "id": "P2",
        "claim": "No call to Ravenport changes Ravenport's balance of ETH or of any token, or leaves it an allowance to "
                 "NESP, on every placeOrder path (ETH, ERC-20, unfunded), with fee-on-transfer and re-entrant tokens.",
        "spec": ["1", "5.1", "5.4"],
        "trust": ["the order's token reports balances honestly (a token is chosen by the client)"],
        "evidence": [INV + "invariant_P2_NoCustody", PROBE + "test_P2_DonationsStayAndCallsLeaveHoldingsUnchanged",
                     "halmos:RavenportSymbolicTest.check_placeOrderEthLeavesHoldingsUnchanged",
                     "halmos:RavenportSymbolicTest.check_placeOrderErc20LeavesHoldingsUnchanged",
                     "mutant:allowance-left"],
        "counterexamples": [],
        "coverage": ["placeOrder.ok.eth", "placeOrder.ok.erc20", "placeOrder.ok.unfunded", "setHook.1", "setHook.2"],
    },
    {
        "id": "P2-literal",
        "claim": "Ravenport holds no funds at the end of every transaction (SPEC 5.1 wording).",
        "spec": ["5.1"],
        "trust": [],
        "evidence": [],
        "counterexamples": [PROBE + "test_P2_DonationsStayAndCallsLeaveHoldingsUnchanged"],
        "coverage": [],
    },
    {
        "id": "P3",
        "claim": "A (registry, agentId, nonce) is consumed or revoked at most once, a revoked nonce never works, and "
                 "usedNonce reports exactly the keys spent.",
        "spec": ["2.2", "5.5"],
        "trust": [],
        "evidence": [INV + "invariant_P3_NonceOnce", "halmos:RavenportSymbolicTest.check_revokedNonceIsNeverUsable",
                     "halmos:RavenportSymbolicTest.check_unrevokedNonceIsUsable", "mutant:nonce-not-marked"],
        "counterexamples": [],
        "coverage": ["placeOrder.attempt.replay", "revokeAuth.attempt.replay", "revokeAuth.ok",
                     "revokeAuth.revert.0xa34a246b"],
    },
    {
        "id": "P3-transfer",
        "claim": "An unused auth signed by an owner can never be used once that owner has sold the agent.",
        "spec": ["2.2", "5.5"],
        "trust": [],
        "evidence": [],
        "counterexamples": [PROBE + "test_P3_UnusedAuthRevivesWhenAgentReturnsToSigner"],
        "coverage": [],
    },
    {
        "id": "P4",
        "claim": "Every OrderPlaced pairs with a NESP order created in the same transaction with OrderCreatedFor "
                 "creator = Ravenport, client = caller, the signed contractor, token and windows (0 becomes NESP's "
                 "default), zero fee, escrow = amount and state Initialized; every NESP order Ravenport created has an "
                 "OrderPlaced. Holds with NESP orders interleaved by token callbacks.",
        "spec": ["5.4", "5.7", "7.3"],
        "trust": ["readers take OrderPlaced only from the official proxy and its accepted implementations (SPEC 7.3)"],
        "evidence": [INV + "invariant_P4_Correspondence",
                     "halmos:RavenportSymbolicTest.check_placeOrderEthLeavesHoldingsUnchanged",
                     "halmos:RavenportSymbolicTest.check_placeOrderErc20LeavesHoldingsUnchanged",
                     "mutant:fee-recipient-set"],
        "counterexamples": [],
        "coverage": ["placeOrder.ok", "createDirect.ok", "setHook.2"],
    },
    {
        "id": "P5",
        "claim": "Each filled slot in OrderPlaced names the slot's (registry, agentId) and the ownerOf read at the "
                 "signature check, and that owner signed; unfilled slots record registry, agentId and owner as 0.",
        "spec": ["5.4", "5.7", "7.1"],
        "trust": ["the identity registry's ownerOf is honest"],
        "evidence": [INV + "invariant_P5_Binding", "mutant:unfilled-id-leaks", "mutant:owner-swapped",
                     "mutant:sig-ignored"],
        "counterexamples": [],
        "coverage": ["placeOrder.ok.clientFilled", "placeOrder.ok.contractorFilled", "placeOrder.ok.erc1271Owner",
                     "transferAgent.ok"],
    },
    {
        "id": "P5-endOfTx",
        "claim": "The owner recorded in OrderPlaced is ownerOf at the end of the placing transaction (or block).",
        "spec": ["5.7"],
        "trust": [],
        "evidence": [],
        "counterexamples": [PROBE + "test_P5_RecordedOwnerIsOwnerAtCheckNotAtEndOfTx"],
        "coverage": ["P5.ownerMovedLaterInSameTx"],
    },
    {
        "id": "P6",
        "claim": "Per order, deposits = live escrow + payouts + refunds + forfeits; per asset, NESP's balance = live "
                 "escrow + withdrawable balances + forfeit pool; once a Ravenport order is terminal, deposits = payouts "
                 "+ refunds + forfeits.",
        "spec": ["1", "9"],
        "trust": [],
        "evidence": [INV + "invariant_P6_EscrowConservation"],
        "counterexamples": [],
        "coverage": ["depositEscrow.ok", "settleWithSigs.ok", "settleWithSigs.ok.erc1271", "timeoutForfeit.ok",
                     "timeoutSettle.ok", "approve.ok", "cancelOrder.ok", "withdraw.ok", "drain.forfeit.ok"],
    },
    {
        "id": "P6-liveness",
        "claim": "Every funded Ravenport order can reach a terminal state, so its deposits end as payouts, refunds or "
                 "forfeits.",
        "spec": ["1", "7.4", "9"],
        "trust": [],
        "evidence": [],
        "counterexamples": [PROBE + "test_P6Liveness_ContractorLocksEscrowWithOverflowingReviewWindow",
                            PROBE + "test_P6Liveness_OverflowingDisputeWindowLocksEscrow"],
        "coverage": ["liveness.runsWithStuckFundedOrder"],
    },
]

FINDINGS = [
    {
        "id": "F1",
        "where": "NESPCore 9fadae7 (not Ravenport)",
        "claims": ["P6-liveness"],
        "summary": "uint48 window arithmetic overflows. In Reviewing every exit computes readyAt + revSec, and in "
                   "Disputing every exit computes disputeStart + disSec; when the sum passes 2^48-1 each exit panics "
                   "with 0x11 and the escrow is locked for good. The contractor alone can do it to a funded order: "
                   "acceptOrder, extendReview(id, type(uint48).max), markReady. A dispute window signed at placement "
                   "near 2^48 does the same once either side disputes.",
        "reproduce": [REPRO_PROBE + "test_P6Liveness_ContractorLocksEscrowWithOverflowingReviewWindow",
                      REPRO_PROBE + "test_P6Liveness_OverflowingDisputeWindowLocksEscrow"],
    },
    {
        "id": "F2",
        "where": "ERC-8004 IdentityRegistry on Base, 0x8004A169FB4a3325136EB29fA0ceB6D2e539a432, block 67112655",
        "claims": ["P1-registry"],
        "summary": "The registry is an ERC-1967 UUPS proxy (implementation 0x7274e874...9c02, OpenZeppelin "
                   "UPGRADE_INTERFACE_VERSION 5.0.0) whose owner() 0x547289319C3e6aedB179C0b8e8aF0B5ACd062603 has no "
                   "code. One signature from that key can upgrade it to an implementation that reports any owner, after "
                   "which an outsider binds a real agent and drives it to Forfeited.",
        "reproduce": [REPRO_FORK],
    },
    {
        "id": "F3",
        "where": "Ravenport placeOrder",
        "claims": ["P5-endOfTx"],
        "summary": "OrderPlaced records ownerOf at the signature check. A token's transferFrom callback later in the same "
                   "placeOrder can move the agent NFT (the probe moves the client agent with the owner's approval), so "
                   "ownerOf at the end of the transaction differs from the recorded owner. The recorded owner did sign.",
        "reproduce": [REPRO_PROBE + "test_P5_RecordedOwnerIsOwnerAtCheckNotAtEndOfTx"],
    },
    {
        "id": "F4",
        "where": "Ravenport auth model",
        "claims": ["P3-transfer"],
        "summary": "An unused auth is checked against the owner at use. After the signer sells the agent it fails with "
                   "ErrBadAuth; if the agent returns to the signer it works again, unless its nonce was revoked.",
        "reproduce": [REPRO_PROBE + "test_P3_UnusedAuthRevivesWhenAgentReturnsToSigner"],
    },
    {
        "id": "F5",
        "where": "SPEC 5.1 wording",
        "claims": ["P2-literal"],
        "summary": "Tokens sent straight to Ravenport and ETH forced in by selfdestruct stay in it. No Ravenport call "
                   "moves them or changes Ravenport's holdings, so the enforceable form is a per-call delta of zero.",
        "reproduce": [REPRO_PROBE + "test_P2_DonationsStayAndCallsLeaveHoldingsUnchanged"],
    },
]

METHOD = {
    "tla_plus": {
        "decision": "skipped",
        "reason": "Every property here is about the deployed bytecode and is checked on it: Foundry runs the real "
                  "NESPCore and Ravenport over random call sequences, and Halmos proves the one-step transitions P1's "
                  "induction needs on the same bytecode. The cross-transaction state is NESP's 7-state machine per order "
                  "plus Ravenport's nonce set; a TLA+ model of it would restate the Solidity guards and could drift from "
                  "them, without reaching the overflow (F1) or registry (F2) findings, which depend on uint48 arithmetic "
                  "and deployed code. TLA+ would add value for the off-chain negotiation protocol "
                  "(specs/spec-negotiation.md), which is outside this workstream.",
    },
    "halmos_scope": "Halmos assumes keccak256 is collision-free. NESP checks make one symbolic call (any of 24 entry "
                    "points, split into four groups that each run as their own check; any sender, value and later "
                    "time) from a fresh order with symbolic windows and escrow; an "
                    "order argument is the order under test or a second real order, and token arguments are ETH or one "
                    "deployed ERC-20. Global NESP state other than these orders is concrete: unpaused, no fee validator.",
    "local_vs_ci": "CI has no .nesp/ artifact and no BASE_RPC_URL, so it skips every suite in this workstream "
                   "(ComposedInvariants, ComposedProbes, ComposedRegistryFork) and runs no Halmos, Slither or mutants. "
                   "All numbers below come from local runs against NESPCore built from the pinned commit.",
}


def load_json(path, default=None):
    try:
        with open(path) as f:
            return json.load(f)
    except (OSError, ValueError):
        return default


def forge_status(out):
    statuses, invariant = {}, {}
    names = {"Success": "pass", "Failure": "fail", "Skipped": "skipped"}
    for suite, body in (load_json(os.path.join(out, "forge.json"), {}) or {}).items():
        contract = suite.split(":")[-1]
        for name, r in body.get("test_results", {}).items():
            # Forge runs every invariant of a contract in one campaign, reported under the first invariant's name.
            predicates = r.get("invariant_predicate_results") or [{"name": name, "status": r["status"]}]
            for p in predicates:
                statuses["forge:%s.%s" % (contract, p["name"].split("(")[0])] = names.get(p["status"], p["status"])
            kind = r.get("kind") or {}
            if "Invariant" in kind:
                invariant[contract] = dict({k: kind["Invariant"].get(k) for k in ("runs", "calls", "reverts")},
                                           invariants=[p["name"] for p in predicates], duration=r.get("duration"),
                                           reason=r.get("reason"))
    return statuses, invariant


HALMOS_EXIT = {0: "pass", 1: "fail", 2: "timeout", 3: "stuck", 4: "all paths reverted", 5: "error"}


def halmos_status(out):
    statuses, detail = {}, {}
    for path in glob.glob(os.path.join(out, "halmos-check_*.json")):
        data = load_json(path, {}) or {}
        for contract, tests in data.get("test_results", {}).items():
            for t in tests:
                key = "halmos:%s.%s" % (contract.split(":")[-1], t["name"].split("(")[0])
                statuses[key] = HALMOS_EXIT.get(t["exitcode"], "exit %s" % t["exitcode"])
                detail[key] = {"status": statuses[key], "paths": t["num_paths"][0], "time_s": round(t["time"][0], 2),
                               "counterexamples": t["num_models"]}
    for path in glob.glob(os.path.join(out, "halmos-check_*.exit")):
        name = os.path.basename(path)[len("halmos-"):-len(".exit")]
        code = open(path).read().strip()
        known = {c for claim in CLAIMS for c in claim["evidence"] if c.startswith("halmos:")}
        for key in [k for k in known if k.endswith("." + name)]:
            if code == "124" or key not in statuses:
                statuses[key] = "timeout" if code == "124" else "error"
                detail[key] = {"status": statuses[key] + " (exit %s)" % code}
    return statuses, detail


def mutant_status(out):
    statuses = {}
    for m in load_json(os.path.join(out, "mutants.json"), []) or []:
        statuses["mutant:" + m["mutant"]] = "pass" if m["killed"] else "fail"
    return statuses


def verdict(claim, status, counters):
    states = {c: status.get(c, "missing") for c in claim["evidence"] + claim["counterexamples"]}
    if any(states[c] == "pass" for c in claim["counterexamples"]):
        return "NOT VERIFIED", states
    if any(states[c] == "fail" for c in claim["evidence"]):
        return "NOT VERIFIED", states
    if claim["counterexamples"] and not claim["evidence"]:
        return "INCONCLUSIVE", states
    if any(states[c] != "pass" for c in claim["evidence"]):
        return "INCONCLUSIVE", states
    if any(counters.get(c, 0) == 0 for c in claim["coverage"]):
        return "INCONCLUSIVE", states
    return "VERIFIED", states


def main(out, runs, depth):
    forge, invariant = forge_status(out)
    halmos, halmos_detail = halmos_status(out)
    status = dict(forge, **halmos, **mutant_status(out))
    cov_path = os.path.join(out, "coverage.jsonl")
    cov_runs, counts = counters.load(cov_path) if os.path.exists(cov_path) else (0, {})

    claims = []
    for c in CLAIMS:
        v, states = verdict(c, status, counts)
        claims.append(dict(c, verdict=v, checks=states, coverage={k: counts.get(k, 0) for k in c["coverage"]}))

    slither = load_json(os.path.join(out, "slither.json"), {}) or {}
    raw = [{"check": r["check"], "impact": r["impact"], "confidence": r["confidence"]}
           for r in slither.get("results", {}).get("detectors", [])]
    nesp_commit = open(".nesp/commit").read().strip() if os.path.exists(".nesp/commit") else None
    versions = os.path.join(out, "versions.txt")

    print(json.dumps({
        "generated_by": "experiments/composed-invariants/run.sh",
        "reproduce": "script/build-nesp.sh <nesp-checkout> 9fadae7 && experiments/composed-invariants/run.sh",
        "nesp_commit": nesp_commit,
        "tools": [l.strip() for l in open(versions)] if os.path.exists(versions) else [],
        "fork_block": 67112655,
        "method": METHOD,
        "claims": claims,
        "findings": FINDINGS,
        "invariant_campaign": {"configured_runs": int(runs), "configured_depth": int(depth), "result": invariant,
                               "runs_recorded": cov_runs, "counters": counts,
                               "reproduce": REPRO_INVARIANT},
        "halmos": {k: dict(v, reproduce=REPRO_HALMOS.format(c=k.split(":")[1].split(".")[0], t=k.split(".")[-1]))
                   for k, v in sorted(halmos_detail.items())},
        "mutants": load_json(os.path.join(out, "mutants.json"), []),
        "slither": {"raw": raw, "triage": load_json(os.path.join(HERE, "slither-triage.json"))},
        "forge_status": dict(sorted(forge.items())),
    }, indent=1))


if __name__ == "__main__":
    main(sys.argv[1], sys.argv[2], sys.argv[3])
