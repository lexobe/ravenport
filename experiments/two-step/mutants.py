"""Breaks src/Ravenport.sol one rule at a time, in a temporary copy of the repo, and records which checks fail.

A check that still passes on a mutant that breaks its rule proves nothing. Usage, from the repo root:
    python3 -I experiments/two-step/mutants.py OUT_JSON [--dry-run] [--only ID,ID]
Needs forge and halmos on PATH and .nesp/ built from script/nesp.commit (the real-NESP suites skip otherwise,
and the result records whether they ran).
A mutant is killed only when a check reports a failing test; a build error, a timeout or a skip is not a kill.
Halmos runs on the baseline and only on mutants that the unit, invariant and storage-layout checks leave alive; for
the others its status is "not-run", so the record never claims Halmos would also have killed them.
"""

import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time

INIT = "        if (order.state != NESP_INITIALIZED) revert ErrNotInitialized();\n"

# (id, rule broken, original fragment, mutated fragment); each fragment must occur exactly once.
MUTANTS = [
    ("kind-unchecked", "listing kind 0 or 1",
     "        if (listing.kind > KIND_DEMAND) revert ErrBadListingKind();\n", ""),
    ("kind-off-by-one", "listing kind 0 or 1",
     "if (listing.kind > KIND_DEMAND) revert", "if (listing.kind > KIND_DEMAND + 1) revert"),
    ("nesp-unchecked", "only the supported NESP",
     "        if (nesp_ != _getStorage().nesp) revert ErrUnsupportedNesp();\n", ""),
    ("client-unchecked", "only the NESP client registers",
     "        if (order.client != msg.sender) revert ErrNotClient();\n", ""),
    ("register-state-unchecked", "register only while Initialized",
     "revert ErrNotClient();\n" + INIT, "revert ErrNotClient();\n"),
    ("fee-recipient-unchecked", "zero fee",
     "order.feeRecipient != address(0) || order.feeBps != 0", "order.feeBps != 0"),
    ("fee-bps-unchecked", "zero fee",
     "order.feeRecipient != address(0) || order.feeBps != 0", "order.feeRecipient != address(0)"),
    ("register-twice", "one registration per order",
     "        if (reg.listingDigest != bytes32(0)) revert ErrAlreadyRegistered();\n", ""),
    ("demand-agent-optional", "demand listing needs a client agent",
     "        if (listing.kind == KIND_DEMAND && !hasAgent) revert ErrListingOwnerMissing();\n", ""),
    ("service-agent-required", "service client agent stays optional",
     "listing.kind == KIND_DEMAND && !hasAgent", "!hasAgent"),
    ("listing-hash-not-digested", "listing digest covers kind, uri and hash",
     "keccak256(abi.encode(listing.kind, keccak256(bytes(listing.uri)), listing.contentHash))",
     "keccak256(abi.encode(listing.kind, keccak256(bytes(listing.uri))))"),
    ("listing-uri-not-digested", "listing digest covers kind, uri and hash",
     "keccak256(abi.encode(listing.kind, keccak256(bytes(listing.uri)), listing.contentHash))",
     "keccak256(abi.encode(listing.kind, listing.contentHash))"),
    ("client-registry-not-stored", "same agent on both sides is rejected",
     "        reg.clientRegistry = clientAgent.identityRegistry;\n", ""),
    ("client-agent-id-not-stored", "same agent on both sides is rejected",
     "        reg.clientAgentId = clientAgent.agentId;\n", ""),
    ("client-agent-unauthorized", "client agent needs owner consent",
     "        _bind(ROLE_CLIENT, nesp_, orderId, clientAgent, listing);\n", ""),
    ("registered-event-client", "OrderRegistered names the client",
     "emit OrderRegistered(orderId, nesp_, msg.sender,", "emit OrderRegistered(orderId, nesp_, order.contractor,"),
    ("no-agent-unchecked", "contractor binding needs an agent",
     "        if (contractorAgent.identityRegistry == address(0)) revert ErrNoAgent();\n", ""),
    ("contractor-unchecked", "only the NESP contractor binds",
     "        if (order.contractor != msg.sender) revert ErrNotContractor();\n", ""),
    ("bind-state-unchecked", "bind only while Initialized",
     "revert ErrNotContractor();\n" + INIT, "revert ErrNotContractor();\n"),
    ("registration-unchecked", "bind needs a registration",
     "        if (reg.listingDigest == bytes32(0)) revert ErrNotRegistered();\n", ""),
    ("listing-unchecked", "bind names the registered listing",
     "        if (reg.listingDigest != _listingDigest(listing)) revert ErrListingMismatch();\n", ""),
    ("bind-twice", "one contractor binding per order",
     "        if (reg.contractorBound) revert ErrAlreadyBound();\n", ""),
    ("same-agent-allowed", "same agent on both sides is rejected",
     "reg.clientRegistry == contractorAgent.identityRegistry && reg.clientAgentId == contractorAgent.agentId",
     "false"),
    ("same-agent-by-id-only", "same agent means same registry and id",
     "reg.clientRegistry == contractorAgent.identityRegistry && reg.clientAgentId == contractorAgent.agentId",
     "reg.clientAgentId == contractorAgent.agentId"),
    ("bound-not-recorded", "one contractor binding per order",
     "        reg.contractorBound = true;\n", ""),
    ("signature-ignored", "non-owner wallet needs the owner's signature",
     "if (!SignatureChecker.isValidSignatureNow(agentOwner, _digest(binding), slot.signature))",
     "if (slot.signature.length == 1)"),
    ("owner-always-signs", "owner wallet consents by calling",
     "        if (agentOwner != msg.sender) {\n", "        if (true) {\n"),
    ("nonce-not-spent", "signature path spends the nonce",
     "            _useNonce(slot.identityRegistry, slot.agentId, slot.nonce);\n", ""),
    ("self-call-spends-nonce", "self-call leaves the nonce untouched",
     "        emit AgentBound(orderId,",
     "        if (agentOwner == msg.sender) _useNonce(slot.identityRegistry, slot.agentId, slot.nonce);\n"
     "        emit AgentBound(orderId,"),
    ("binding-role", "signature binds the role", "                role: role,\n", "                role: ROLE_CLIENT,\n"),
    ("binding-registry", "signature binds the registry",
     "                identityRegistry: slot.identityRegistry,\n", "                identityRegistry: address(0),\n"),
    ("binding-agent", "signature binds the agent",
     "                agentId: slot.agentId,\n", "                agentId: 0,\n"),
    ("binding-nesp", "signature binds the NESP", "                nesp: nesp_,\n", "                nesp: address(0),\n"),
    ("binding-order", "signature binds the order",
     "                orderId: orderId,\n", "                orderId: 0,\n"),
    ("binding-wallet", "signature binds the wallet",
     "                wallet: msg.sender,\n", "                wallet: address(0),\n"),
    ("binding-kind", "signature binds the listing kind",
     "                listingKind: listing.kind,\n", "                listingKind: 0,\n"),
    ("binding-uri", "signature binds the listing uri",
     "                listingUri: listing.uri,\n", "                listingUri: \"\",\n"),
    ("binding-hash", "signature binds the listing hash",
     "                listingHash: listing.contentHash,\n", "                listingHash: bytes32(0),\n"),
    ("binding-nonce", "signature binds the nonce",
     "                nonce: slot.nonce\n", "                nonce: bytes32(0)\n"),
    ("digest-field-order", "digest follows the brief's type string",
     "b.agentId, b.nesp, b.orderId, b.wallet", "b.agentId, b.nesp, b.wallet, b.orderId"),
    ("domain-version-1", "domain version 2", "        return \"2\";\n", "        return \"1\";\n"),
    ("bound-event-owner", "AgentBound records ownerOf at the call",
     "role, agentOwner, msg.sender);", "role, msg.sender, msg.sender);"),
    ("bound-event-wallet", "AgentBound records the wallet",
     "role, agentOwner, msg.sender);", "role, agentOwner, agentOwner);"),
    ("revoke-anyone", "only the current owner revokes",
     "        if (IERC721(identityRegistry).ownerOf(agentId) != msg.sender) revert ErrNotAgentOwner();\n", ""),
    ("revoke-not-spent", "revokeAuth spends the nonce",
     "        _useNonce(identityRegistry, agentId, nonce);\n", ""),
    ("nonce-not-marked", "a nonce is spent once",
     "        used[nonce] = true;\n", ""),
    ("nonce-reusable", "a nonce is spent once",
     "        if (used[nonce]) revert ErrNonceUsed();\n", ""),
    ("register-payable", "no ETH enters Ravenport",
     "ListingRef calldata listing)\n        external\n    {", "ListingRef calldata listing)\n        external\n        payable\n    {"),
    ("storage-reordered", "storage layout keeps nesp, usedNonce, then registrations",
     "        address nesp;\n        mapping(address identityRegistry", "        uint256 gap;\n        address nesp;\n        mapping(address identityRegistry"),
    ("upgrade-unguarded", "only the owner upgrades",
     "function _authorizeUpgrade(address) internal override onlyOwner { }",
     "function _authorizeUpgrade(address) internal override { }"),
    ("init-not-disabled", "the implementation cannot be initialized", "        _disableInitializers();\n", ""),
    ("init-nesp-not-set", "initialize stores the supported NESP", "        _getStorage().nesp = nesp_;\n", ""),
    ("no-agent-binds-anyway", "registration without a client agent binds nothing",
     "        if (!hasAgent) return;\n", ""),
    ("has-agent-by-id", "a client agent is named by its registry; agentId 0 is a real agent",
     "bool hasAgent = clientAgent.identityRegistry != address(0);", "bool hasAgent = clientAgent.agentId != 0;"),
    ("fee-both-required", "zero fee",
     "order.feeRecipient != address(0) || order.feeBps != 0", "order.feeRecipient != address(0) && order.feeBps != 0"),
    ("register-while-executing", "register only while Initialized",
     "revert ErrNotClient();\n" + INIT, "revert ErrNotClient();\n        if (order.state > 1) revert ErrNotInitialized();\n"),
    ("bind-while-executing", "bind only while Initialized",
     "revert ErrNotContractor();\n" + INIT,
     "revert ErrNotContractor();\n        if (order.state > 1) revert ErrNotInitialized();\n"),
    ("same-agent-by-registry-only", "same agent means same registry and id",
     "reg.clientRegistry == contractorAgent.identityRegistry && reg.clientAgentId == contractorAgent.agentId",
     "reg.clientRegistry == contractorAgent.identityRegistry"),
    ("owner-check-inverted", "a non-owner wallet needs the owner's signature",
     "        if (agentOwner != msg.sender) {\n", "        if (agentOwner == msg.sender) {\n"),
    ("nonce-scope-no-agent", "a nonce is scoped to its registry and agent",
     "_getStorage().usedNonce[identityRegistry][agentId];", "_getStorage().usedNonce[identityRegistry][0];"),
    ("nonce-scope-no-registry", "a nonce is scoped to its registry and agent",
     "_getStorage().usedNonce[identityRegistry][agentId];", "_getStorage().usedNonce[address(0)][agentId];"),
    ("listing-kind-not-digested", "listing digest covers kind, uri and hash",
     "keccak256(abi.encode(listing.kind, keccak256(bytes(listing.uri)), listing.contentHash))",
     "keccak256(abi.encode(uint8(0), keccak256(bytes(listing.uri)), listing.contentHash))"),
    ("typehash-changed", "type string from the brief",
     "uint256 orderId,address wallet,uint8 listingKind", "uint256 orderId,address wallet,uint256 listingKind"),
    ("domain-name", "domain name Ravenport", "        return \"Ravenport\";\n", "        return \"Ravenport2\";\n"),
    ("storage-root-moved", "ERC-7201 root of main's layout",
     "0x7dca00cf40f19622f905bacde35bde907ca43ef04c6c3a573e8e6c2d0828d300",
     "0x7dca00cf40f19622f905bacde35bde907ca43ef04c6c3a573e8e6c2d0828d400"),
    ("bound-event-role", "AgentBound records the role",
     "nesp_, role, agentOwner, msg.sender);", "nesp_, ROLE_CONTRACTOR, agentOwner, msg.sender);"),
    ("registered-event-listing", "OrderRegistered records the listing",
     "listing.kind, listing.uri, listing.contentHash);", "listing.kind, listing.uri, bytes32(0));"),
    ("revoke-silent", "revokeAuth emits AuthRevoked",
     "        emit AuthRevoked(identityRegistry, agentId, nonce);\n", ""),
    ("read-stored-nesp", "expected equivalent: the order is read from the NESP that was just checked equal",
     "        return INESP(nesp_).getOrder(orderId);\n", "        return INESP(_getStorage().nesp).getOrder(orderId);\n"),
]

IGNORE = shutil.ignore_patterns("out", "cache", "lib", ".venv", ".git", ".nesp", "broadcast", "experiments")
ANSI = re.compile(r"\x1b\[[0-9;]*m")


def run(cmd, cwd, env, timeout):
    start = time.time()
    try:
        p = subprocess.run(cmd, cwd=cwd, env=env, capture_output=True, text=True, timeout=timeout)
    except subprocess.TimeoutExpired:
        return None, "", "", time.time() - start
    return p.returncode, p.stdout, ANSI.sub("", p.stdout + p.stderr), time.time() - start


def forge_results(report):
    """(suite, name, status) per test of `forge test --json`; invariant campaigns report each predicate."""
    for suite_name, suite in report.items():
        for name, result in suite["test_results"].items():
            predicates = result.get("invariant_predicate_results") or []
            for p in predicates:
                yield suite_name, p["name"], p["status"]
            if not predicates:
                yield suite_name, name.split("(")[0], result["status"]


def forge_check(args, work, env, timeout):
    code, stdout, out, secs = run(["forge", "test", "--json"] + args, work, env, timeout)
    if code is None:
        return {"status": "timeout", "secs": round(secs)}
    try:
        rows = list(forge_results(json.loads(stdout)))
    except (ValueError, KeyError, AttributeError):
        return {"status": "error", "exit": code, "tail": out[-600:], "secs": round(secs)}
    failed = sorted({f"{s.split(':')[-1]}.{n}" for s, n, st in rows if st == "Failure"})
    counts = {st: sum(1 for *_, x in rows if x == st) for st in ("Success", "Failure", "Skipped")}
    status = "failed" if failed else "passed" if counts["Success"] else "skipped"
    return {"status": status, "exit": code, "counts": counts, "failed": failed, "secs": round(secs)}


def halmos_check(work, env, timeout):
    code, _, out, secs = run(["halmos", "--match-contract", "RavenportSymbolicTest",
                              "--solver-timeout-assertion", "60000"], work,
                             dict(env, FOUNDRY_DYNAMIC_TEST_LINKING="false"), timeout)
    if code is None:
        return {"status": "timeout", "secs": round(secs)}
    failed = sorted({m.group(1) for m in re.finditer(r"\[(?:FAIL|ERROR)\]\s+(\w+)\(", out)})
    passed = len(re.findall(r"\[PASS\]", out))
    status = "failed" if failed else "passed" if passed else "error"
    return {"status": status, "exit": code, "passed": passed, "failed": failed, "secs": round(secs)}


def layout_check(work, env):
    code, _, out, secs = run(["script/storage-layout.sh"], work, env, 600)
    return {"status": "failed" if code else "passed", "exit": code, "secs": round(secs)}


def main(out_path, dry_run, only):
    root = os.getcwd()
    env = dict(os.environ)
    src = open(os.path.join(root, "src/Ravenport.sol")).read()
    for mid, _, before, after in MUTANTS:
        assert src.count(before) == 1, f"{mid}: fragment occurs {src.count(before)} times"
        assert before != after, mid
    if dry_run:
        print(f"{len(MUTANTS)} mutants, every fragment unique")
        return
    results = []
    inv_env = dict(env, FOUNDRY_INVARIANT_RUNS=env.get("MUTANT_INVARIANT_RUNS", "32"),
                   FOUNDRY_INVARIANT_DEPTH=env.get("MUTANT_INVARIANT_DEPTH", "128"))
    # The unmutated source runs first: every check must pass on it, or a "kill" would mean nothing.
    for mid, rule, before, after in [("baseline", "none", "", "")] + MUTANTS:
        if only and mid not in only and mid != "baseline":
            continue
        work = tempfile.mkdtemp(prefix="ravenport-mutant-")
        try:
            shutil.copytree(root, work, ignore=IGNORE, dirs_exist_ok=True)
            for link in ("lib", ".nesp"):
                if os.path.exists(os.path.join(root, link)):
                    os.symlink(os.path.join(root, link), os.path.join(work, link))
            path = os.path.join(work, "src/Ravenport.sol")
            open(path, "w").write(src.replace(before, after) if before else src)
            code, _, out, build_secs = run(["forge", "build"], work, env, 3600)
            if code != 0:
                results.append({"mutant": mid, "rule": rule, "killed": False, "stillborn": True,
                                "build": out[-800:], "build_secs": round(build_secs)})
                print(mid, "STILLBORN", flush=True)
                continue
            checks = {
                "unit+integration": forge_check(["--no-match-path", "test/invariant/*"], work, env, 1800),
                "invariants": forge_check(["--match-path", "test/invariant/*"], work, inv_env, 3600),
                "storage-layout": layout_check(work, env),
            }
            # Halmos is most of the cost, so it runs on the baseline and on mutants the other checks leave alive.
            if mid == "baseline" or not any(c["status"] == "failed" for c in checks.values()):
                checks["halmos"] = halmos_check(work, env, 1800)
            else:
                checks["halmos"] = {"status": "not-run", "reason": "an earlier check already killed the mutant"}
            killed_by = [k for k, c in checks.items() if c["status"] == "failed"]
            results.append({"mutant": mid, "rule": rule, "killed": bool(killed_by), "killed_by": killed_by,
                            "build_secs": round(build_secs), "checks": checks})
            print(mid, "KILLED" if killed_by else "SURVIVED", {k: v["status"] for k, v in checks.items()}, flush=True)
            json.dump(results, open(out_path, "w"), indent=1)
            if mid == "baseline" and not all(c["status"] == "passed" for c in checks.values()):
                print("baseline does not pass every check; stopping", flush=True)
                break
        finally:
            shutil.rmtree(work, ignore_errors=True)
    json.dump(results, open(out_path, "w"), indent=1)


if __name__ == "__main__":
    args = sys.argv[1:]
    only = set()
    if "--only" in args:
        only = set(args[args.index("--only") + 1].split(","))
    main(args[0], "--dry-run" in args, only)
