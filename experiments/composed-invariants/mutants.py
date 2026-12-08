"""Breaks src/Ravenport.sol one property at a time, in a temporary copy of the repo, and records which checks fail.

A check that still passes on a mutant that violates its property proves nothing. Usage, from the repo root:
    python3 -I experiments/composed-invariants/mutants.py OUT_JSON
Needs forge and halmos on PATH and .nesp/ built.
"""

import json
import os
import re
import shutil
import subprocess
import sys
import tempfile

# (id, property, original fragment, mutated fragment, checks that must fail; a mutant is killed when all do)
MUTANTS = [
    # The invariant flags acceptance of what it judges invalid, so mutants that only make Ravenport reject valid
    # signatures (client-not-bound, hash-unsigned) are listed against the Halmos checks alone.
    ("sig-ignored", "P1/P5",
     "if (!SignatureChecker.isValidSignatureNow(agentOwner, _digest(auth), slot.signature)) revert ErrBadAuth();",
     "if (_digest(auth) == bytes32(0)) revert ErrBadAuth();",
     ["invariant", "halmos:check_placeOrderNeedsOwnerSignatureOverCallParams"]),
    ("client-not-bound", "P1/P5", "auth.client = msg.sender;", "auth.client = order.contractor;",
     ["halmos:check_placeOrderNeedsOwnerSignatureOverCallParams"]),
    ("nonce-not-marked", "P3", "used[nonce] = true;", "",
     ["invariant", "halmos:check_revokedNonceIsNeverUsable"]),
    ("allowance-left", "P2", "token.forceApprove(nesp_, amount);", "token.forceApprove(nesp_, amount + 1);",
     ["invariant", "halmos:check_placeOrderErc20LeavesHoldingsUnchanged"]),
    ("hash-unsigned", "P1/P5", "                        auth.listingHash,\n", "                        bytes32(0),\n",
     ["halmos:check_digestBindsEveryField"]),
    ("unfilled-id-leaks", "P5", "clientAgent.identityRegistry == address(0) ? 0 : clientAgent.agentId",
     "clientAgent.agentId", ["invariant"]),
    ("owner-swapped", "P5", "            clientOwner,\n            contractorOwner,\n",
     "            contractorOwner,\n            clientOwner,\n", ["invariant"]),
    ("fee-recipient-set", "P4", "                    order.disSec,\n                    address(0),\n                    0\n",
     "                    order.disSec,\n                    msg.sender,\n                    0\n", ["invariant"]),
]

IGNORE = shutil.ignore_patterns("out", "cache", "lib", ".venv", ".git", ".nesp", "broadcast")


ANSI = re.compile(r"\x1b\[[0-9;]*m")


def run(cmd, cwd, env, timeout):
    try:
        p = subprocess.run(cmd, cwd=cwd, env=env, capture_output=True, text=True, timeout=timeout)
    except subprocess.TimeoutExpired:
        return None, "", ""
    return p.returncode, p.stdout, ANSI.sub("", p.stdout + p.stderr)


def forge_results(report):
    """(name, result) per test in `forge test --json` output. Forge runs all invariants of a contract in one
    campaign and reports them under the first one, with each invariant in invariant_predicate_results."""
    for suite in report.values():
        for name, result in suite["test_results"].items():
            predicates = result.get("invariant_predicate_results") or []
            for p in predicates:
                yield p["name"], p
            if not predicates:
                yield name, result


def check_fails(check, work, env):
    """A check kills a mutant only when a test reports a failure; a build error or a timeout does not count."""
    if check == "invariant":
        code, stdout, _ = run(["forge", "test", "--match-path", "test/invariant/ComposedInvariants.t.sol", "--json"],
                              work, dict(env, FOUNDRY_INVARIANT_RUNS="64", FOUNDRY_INVARIANT_DEPTH="100"), 1800)
        try:
            tests = {n.split("(")[0]: r["status"] for n, r in forge_results(json.loads(stdout))}
        except (ValueError, KeyError, AttributeError):
            tests = {}
        failed = sorted(n for n, st in tests.items() if st == "Failure")
        passed = sum(st == "Success" for st in tests.values())
    else:
        name = check.split(":", 1)[1]
        cmd = ["halmos", "--match-contract", "RavenportSymbolicTest", "--match-test", "^" + name + r"\(",
               "--solver-timeout-assertion", "60000"]
        code, _, out = run(cmd, work, dict(env, FOUNDRY_DYNAMIC_TEST_LINKING="false"), 900)
        failed = [l.strip()[:200] for l in out.splitlines() if l.lstrip().startswith("[FAIL]")]
        passed = len([l for l in out.splitlines() if l.lstrip().startswith("[PASS]")])
    status = "timeout" if code is None else "failed" if failed else "passed" if passed else "error"
    return status == "failed", {"status": status, "failed_tests": failed, "exit": code}


def main(out_path):
    root = os.getcwd()
    env = dict(os.environ)
    results = []
    for mid, prop, before, after, checks in MUTANTS:
        work = tempfile.mkdtemp(prefix="ravenport-mutant-")
        try:
            shutil.copytree(root, work, ignore=IGNORE, dirs_exist_ok=True)
            for link in ("lib", ".nesp"):
                os.symlink(os.path.join(root, link), os.path.join(work, link))
            src = os.path.join(work, "src/Ravenport.sol")
            text = open(src).read()
            assert text.count(before) == 1, f"{mid}: fragment not unique"
            open(src, "w").write(text.replace(before, after))
            outcome = {}
            for check in checks:
                failed, detail = check_fails(check, work, env)
                outcome[check] = dict(detail, failed=failed)
            results.append({"mutant": mid, "property": prop, "killed": all(o["failed"] for o in outcome.values()),
                            "checks": outcome})
            print(mid, {k: v["failed"] for k, v in outcome.items()}, flush=True)
        finally:
            shutil.rmtree(work, ignore_errors=True)
    json.dump(results, open(out_path, "w"), indent=1)


if __name__ == "__main__":
    main(sys.argv[1])
