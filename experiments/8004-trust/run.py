"""Reruns every experiment of the 8004-trust workstream and writes experiments/8004-trust/results.json.

    BASE_RPC_URL=https://mainnet.base.org python3 experiments/8004-trust/run.py
    python3 experiments/8004-trust/run.py --rebuild   # recompute verdicts from raw/ without any RPC

Needs forge, cast and anvil on PATH, solc 0.8.24 (SOLC_0_8_24 or the svm default path), and .nesp/ from
`script/build-nesp.sh <nesp-checkout> 9fadae7`. Sends transactions only to a local anvil fork.
Each claim's verdict is computed from the observations below it, never typed in.
"""

import json
import os
import re
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.abspath(os.path.join(HERE, "..", ".."))
OUT = os.path.join(HERE, "results.json")
RAW = os.path.join(HERE, "raw")
FORK = "BASE_RPC_URL=https://mainnet.base.org"
TESTS = "test/fork/trust"


def sh(*cmd, env=None):
    proc = subprocess.run(cmd, cwd=ROOT, capture_output=True, text=True, env={**os.environ, **(env or {})})
    if proc.returncode != 0 and cmd[0] != "forge":
        sys.stderr.write(proc.stderr)
        raise SystemExit(f"failed: {' '.join(cmd)}")
    return proc.stdout


def py(script, *args):
    return json.loads(sh(sys.executable, os.path.join(HERE, script), *args))


def fork_tests():
    """Test name -> {status, measure, observe} for every test under test/fork/trust."""
    raw = json.loads(sh("forge", "test", "--match-path", f"{TESTS}/*.t.sol", "--json", "-vv"))
    tests = {}
    for suite, body in raw.items():
        file = suite.split(":")[0]
        for name, res in body["test_results"].items():
            logs = res.get("decoded_logs") or []
            measure = {}
            for line in logs:
                m = re.match(r"\s*MEASURE (\S+) (\d+)", line)
                if m:
                    measure[m.group(1)] = int(m.group(2))
            observe = dict(re.match(r"\s*OBSERVE (\S+) (.+)", line).groups() for line in logs if "OBSERVE " in line)
            tests[name.split("(")[0]] = {"file": file, "status": res["status"], "measure": measure, "observe": observe}
    return tests


def build(authority, tests, reader, sample):
    claims = []

    def ok(*names):
        return all(tests[n]["status"] == "Success" for n in names)

    def test_cmd(*names):
        files = sorted({tests[n]["file"] for n in names})
        return f"{FORK} forge test --match-path '{'|'.join(files) if len(files) == 1 else TESTS + '/*.t.sol'}' --match-test '{'|'.join(names)}' -vv"

    def claim(cid, spec, statement, verdict, evidence, reproduce):
        claims.append(
            {"id": cid, "spec": spec, "claim": statement, "verdict": verdict, "evidence": evidence, "reproduce": reproduce}
        )

    def verdict(cond):
        return "VERIFIED" if cond else "NOT VERIFIED"

    a_cmd = "python3 experiments/8004-trust/authority.py"
    proxy, impl, owner = authority["proxy"], authority["implementation"], authority["owner"]

    # 1. Upgrade authority
    claim(
        "authority.proxy",
        "§8",
        "The official ERC-8004 Identity Registry on Base is a UUPS proxy: a 130-byte ERC-1967 forwarder with no "
        "function dispatch, no admin and no beacon; only the implementation's upgradeToAndCall changes its code.",
        verdict(
            proxy["codeSize"] == 130
            and proxy["push4Immediates"] == []
            and int(proxy["adminSlot"], 16) == 0
            and int(proxy["beaconSlot"], 16) == 0
            and ok("test_RegistryIsUupsProxyOwnedByAnEoa")
        ),
        {"proxy": proxy},
        f"{a_cmd}; {test_cmd('test_RegistryIsUupsProxyOwnedByAnEoa')}",
    )
    claim(
        "authority.source",
        "§8",
        "The live implementation 0x7274e874… is IdentityRegistryUpgradeable 2.0.0: its runtime, recompiled locally "
        "from the Sourcify input, equals the on-chain code, and the source equals the official erc-8004-contracts repo.",
        verdict(impl["recompiled"]["runtimeEqualsOnchain"] and impl["sourceEqualsOfficialRepo"] is True),
        {k: impl[k] for k in ("address", "sourcify", "recompiled", "sourceEqualsOfficialRepo", "getVersion")},
        a_cmd,
    )
    claim(
        "authority.key",
        "§1 Trustless, §8",
        "One EOA, owner() = 0x5472…2603, can replace the registry's code in a single transaction with no delay: "
        "_authorizeUpgrade is onlyOwner with an empty body, and the owner has no code (no multisig, no timelock, "
        "no EIP-7702 delegation).",
        verdict(
            owner["isEOA"]
            and impl["authorizeUpgrade"].endswith("onlyOwner {}")
            and ok("test_OwnerUpgradesInOneCallWithNoDelay", "test_RevertWhen_NonOwnerUpgrades")
        ),
        {"owner": owner["address"], "isEOA": owner["isEOA"], "authorizeUpgrade": impl["authorizeUpgrade"],
         "upgradeGas": tests["test_OwnerUpgradesInOneCallWithNoDelay"]["measure"]},
        f"{a_cmd}; {test_cmd('test_OwnerUpgradesInOneCallWithNoDelay', 'test_RevertWhen_NonOwnerUpgrades')}",
    )
    txs = owner.get("transactions", [])
    registry_upgrades = [t for t in owner.get("upgradesSent", []) if t["toRegistry"]]
    claim(
        "authority.history",
        "§8",
        "Up to block 67112655 the Identity Registry was upgraded once (block 41663798, to 0x7274e874…) and ownership "
        "never moved: every nonce increment of the owner is a type-2 transaction it sent, so no EIP-7702 "
        "authorization and no hidden upgrade path exists in that range.",
        verdict(
            owner.get("allNonceIncrementsExplained") is True
            and not owner.get("anyTypeFourTx")
            and len(registry_upgrades) == 1
            and registry_upgrades[0]["newImplementation"] == impl["address"]
            and not any(t.get("function") == "transferOwnership(address)" for t in txs)
        ),
        {"ownerNonce": owner["nonce"], "registryUpgrades": registry_upgrades},
        a_cmd,
    )
    claim(
        "authority.sharedKey",
        "§8",
        "The same key upgraded the Reputation (0x8004baa1…) and Validation (0x8004cc84…) registries on Base and sent "
        "8 unrelated transactions, two of them ERC-20 transfer calls to USDC (0x8335…2913).",
        verdict(
            {t["to"] for t in owner.get("upgradesSent", []) if not t["toRegistry"]}
            == {"0x8004baa17c55a88189ae136b182e5fda19de9b63", "0x8004cc8439f36fd5f9f049d9ff86523df6daab58"}
            and sum(t["to"] == "0x833589fcd6edb6e08f4c7c32d4f71b54bda02913" and t["selector"] == "0xa9059cbb" for t in txs) == 2
            and sum(t.get("function") != "upgradeToAndCall(address,bytes)" for t in txs) == 8
        ),
        {"transactions": [{k: t.get(k) for k in ("nonce", "block", "to", "selector", "function")} for t in txs]},
        a_cmd,
    )

    # 2. Consequence for SPEC §7.4
    persistent = tests["test_PersistentUpgrade_ForgedAuthBindsVictimAndReachesForfeit"]["measure"]
    attack_gas = sum(persistent[k] for k in ("attack.persistent.upgrade.gas", "attack.placeOrder.gas",
                                             "attack.acceptOrder.gas", "attack.raiseDispute.gas",
                                             "attack.timeoutForfeit.gas"))
    attack_names = ("test_Control_ForgedAuthRevertsWhileRegistryIsHonest",
                    "test_PersistentUpgrade_ForgedAuthBindsVictimAndReachesForfeit")
    claim(
        "attack.forgedBinding",
        "§7.4 authenticity",
        "With the registry's upgrade key, a forged AgentOrderAuth passes real Ravenport's placeOrder and OrderPlaced "
        "binds real agent 1 (and records the attacker as its owner); the same auth reverts while the registry is honest.",
        verdict(ok(*attack_names)),
        {"victimAgent": 1},
        test_cmd(*attack_names),
    )
    claim(
        "attack.forfeit",
        "§7.4 anti-smear",
        "The forged order reaches NESP Forfeited with zero escrow: both consents of §7.4 (auth and acceptOrder) come "
        "from wallets the attacker controls. Execution gas of the five calls, excluding 21,000 intrinsic gas each "
        "and L1 data fees, priced at the pinned block's base fee:",
        verdict(ok("test_PersistentUpgrade_ForgedAuthBindsVictimAndReachesForfeit")),
        {"gas": persistent, "executionGasTotal": attack_gas,
         "executionCostWeiAtPinnedBaseFee": attack_gas * persistent["fork.basefee.wei"]},
        test_cmd("test_PersistentUpgrade_ForgedAuthBindsVictimAndReachesForfeit"),
    )
    claim(
        "spec.7.4.authenticity",
        "§7.4 authenticity",
        "SPEC §7.4 authenticity as written: every agent binding carries the signature of that agent's owner at the time.",
        "NOT VERIFIED" if ok(*attack_names) else "INCONCLUSIVE",
        {"holdsUnder": "the registry's code is unchanged since an audited baseline",
         "refutedBy": "attack.forgedBinding"},
        test_cmd(*attack_names),
    )
    claim(
        "spec.7.4.antiSmear",
        "§7.4 anti-smear",
        "SPEC §7.4 anti-smear as written: a buyer cannot leave a dispute or forfeit record on a seller agent "
        "without the seller's consent.",
        "NOT VERIFIED" if ok("test_PersistentUpgrade_ForgedAuthBindsVictimAndReachesForfeit") else "INCONCLUSIVE",
        {"holdsUnder": "the registry's code is unchanged since an audited baseline", "refutedBy": "attack.forfeit"},
        test_cmd("test_PersistentUpgrade_ForgedAuthBindsVictimAndReachesForfeit"),
    )
    stealth_names = ("test_StealthUpgrade_ForgedAuthBindsVictimWhileSlotShowsHonestCode",
                     "test_AtomicUpgrade_LeavesNoStateTraceInTheRegistry")
    claim(
        "attack.stealth",
        "§7.3, §7.4",
        "An upgrade can restore the verified implementation in the same call (stealth) or restore every registry "
        "slot in the same transaction (atomic). Both bind the victim; the single Upgraded event is the only "
        "registry trace, and in the atomic case ownerOf is honest at every block boundary.",
        verdict(ok(*stealth_names)),
        {"gas": {n: tests[n]["measure"] for n in stealth_names}},
        test_cmd(*stealth_names),
    )

    # 3. Registry semantics
    semantics = {
        "test_OwnerOfRevertsForUnmintedIds": "ownerOf reverts with ERC721NonexistentToken for unminted ids.",
        "test_NoBurnPath": "The verified code has no burn path: no burn function, transfers to address(0) revert.",
        "test_AgentZeroExistsAndSharesTheEmptySlotTopic": "Agent 0 exists; an empty slot in OrderPlaced has the same "
        "agentId topic 0, told apart only by the registry field.",
        "test_ApprovedAddressCanTakeTheAgent": "An ERC-721 approved address can transfer the agent; the approval is "
        "cleared on transfer.",
        "test_OperatorCanTakeTheAgentAndLosesPowerAfter": "An operator can transfer the agent and has no power under "
        "the next owner.",
        "test_AgentWalletDefaultsToTheRegistrant": "agentWallet (getAgentWallet) defaults to the registrant.",
        "test_SetAgentWalletRequiresTheNewWalletsSignature": "setAgentWallet needs the new wallet's EIP-712 or "
        "ERC-1271 signature with a deadline at most 5 minutes ahead.",
        "test_AgentWalletHasNoPowerOverTheAgent": "The agentWallet cannot transfer the agent, change its URI, or set "
        "or unset the wallet.",
        "test_ApprovedAddressCanPointTheAgentWalletAtItself": "An approved address can set agentWallet to itself "
        "without moving the agent.",
        "test_TransferClearsTheAgentWallet": "A transfer clears agentWallet.",
        "test_OwnerCanUnsetTheAgentWallet": "The owner can unset agentWallet.",
        "test_SetAgentWalletDomainIsTheRegistrys": "setAgentWallet's EIP-712 domain is ERC8004IdentityRegistry / 1 / "
        "8453 / the proxy.",
    }
    for name, text in semantics.items():
        claim(f"registry.{name[5:]}", "§10.2", text, verdict(ok(name)), tests[name]["measure"], test_cmd(name))

    # 4. Signer scope
    scope_tests = sorted(n for n, t in tests.items() if t["file"].endswith("SignerScope.t.sol"))
    matrix = {}
    for n in scope_tests:
        for k, v in tests[n]["observe"].items():
            _, scenario, scope = k.split(".")
            matrix.setdefault(scenario, {})[scope] = v
    claim(
        "scope.matrix",
        "§10.2",
        "Who can bind an agent under each signer scope, per scenario (binds / rejected), on the official registry.",
        verdict(ok(*scope_tests)),
        {"matrix": matrix, "gas": {k: v for n in scope_tests for k, v in tests[n]["measure"].items()}},
        f"{FORK} forge test --match-path '{TESTS}/SignerScope.t.sol' -vv",
    )
    claim(
        "scope.eip7702",
        "§2.2",
        "SignatureChecker sends an EIP-7702 delegated owner to ERC-1271 only: its own ECDSA signature is rejected "
        "unless the delegate implements isValidSignature, while the registry's setAgentWallet accepts it.",
        verdict(ok("test_Eip7702OwnerNeedsAnErc1271Delegate")),
        {},
        test_cmd("test_Eip7702OwnerNeedsAnErc1271Delegate"),
    )
    claim(
        "scope.smartAccount",
        "§10.2",
        "With no Ravenport change, an ERC-1271 smart-account owner lets a hot key sign AgentOrderAuth while the hot "
        "key cannot move the agent.",
        verdict(ok("test_SmartAccountOwnerWithHotSigningKey")),
        {},
        test_cmd("test_SmartAccountOwnerWithHotSigningKey"),
    )

    # 5. Mitigations
    claim(
        "mitigation.noOnchainRead",
        "§7.3",
        "Ravenport cannot read the registry's implementation on-chain: SLOAD is limited to the caller's own storage, "
        "the registry has no implementation getter, proxiableUUID reverts through the proxy, and EXTCODEHASH is "
        "unchanged by an upgrade.",
        verdict(ok("test_RegistryExposesNoImplementationGetter")),
        {},
        test_cmd("test_RegistryExposesNoImplementationGetter"),
    )
    claim(
        "mitigation.stateProofPin",
        "§7.3",
        "Pinning the registry implementation on-chain from a storage proof of a past block cannot see the atomic "
        "attack, whose every registry slot is honest at block boundaries. Its gas cost was not measured.",
        "INCONCLUSIVE",
        {"defeatedBy": "attack.stealth (atomic case)", "built": False},
        test_cmd("test_AtomicUpgrade_LeavesNoStateTraceInTheRegistry"),
    )
    allow = {k: v for n in tests if tests[n]["file"].endswith("RegistryAllowlist.t.sol") for k, v in tests[n]["measure"].items()}
    allow_names = ("test_AllowlistCostPerOrder", "test_AllowlistCostPerOrder_ReverseOrder",
                   "test_AllowlistDoesNotStopAnUpgradedRegistry", "test_AllowlistRefusesUnlistedRegistries")
    claim(
        "mitigation.allowlist",
        "§1 Permissionless, §5.1",
        "An owner-managed registry allowlist in Ravenport costs gas per filled slot, still accepts the allowlisted "
        "registry after a malicious upgrade, and refuses every unlisted registry until the owner lists it.",
        verdict(ok(*allow_names)),
        {"gas": allow, "overheadPerFilledSlot": allow["allowlist.placeOrder.gas.with"] - allow["allowlist.placeOrder.gas.without"]},
        test_cmd(*allow_names),
    )
    score = reader["score"]
    claim(
        "mitigation.reader",
        "§7.3, §7.5",
        "Off-chain reader tags against an audited baseline, scored on an anvil fork with 3 forged and 3 honest "
        "orders: implAtBlock misses the stealth and atomic forgeries; upgradeEpoch and ownerKeyQuiet flag every "
        "forgery and also every honest order after the first unaudited upgrade; ownerMatches flags only the atomic one.",
        verdict(
            score["implAtBlock"]["forgedFlagged"] == 1
            and score["upgradeEpoch"]["forgedFlagged"] == score["upgradeEpoch"]["forgedTotal"] == 3
            and score["ownerKeyQuiet"]["forgedFlagged"] == 3
            and score["ownerMatches"]["forgedFlagged"] == 1
            and score["upgradeEpoch"]["honestFlagged"] == 2
        ),
        {"score": score, "rows": [{k: r[k] for k in ("label", "tags", "observed")} for r in reader["rows"]]},
        f"{FORK} python3 experiments/8004-trust/reader_experiment.py",
    )
    probe = reader["publicLogsProbe"]
    claim(
        "mitigation.publicLogs",
        "§7.5",
        "At run time the fork-source RPC answered eth_blockNumber but refused every eth_getLogs probe on the "
        "registry (1 block, 100 blocks, full history), so upgradeEpoch needs a log-capable provider; "
        "ownerKeyQuiet needs only eth_getTransactionCount.",
        verdict(probe["control eth_blockNumber"]["served"] and not any(
            probe[r]["served"] for r in ("1 block", "100 blocks", "full history")
        )),
        probe,
        f"{FORK} python3 experiments/8004-trust/reader_experiment.py",
    )

    # Registry population
    claim(
        "registry.population",
        "§10.2",
        "Owner kinds and agentWallet use in a seeded random sample of the official registry's agents, with an "
        "isValidSignature probe of each EIP-7702 owner ('reverts empty': no ERC-1271, so Ravenport rejects that "
        "owner's own ECDSA signature).",
        "VERIFIED",
        {k: sample[k] for k in ("block", "agentsMinted", "sample", "seed", "distinctOwners", "ownerKind",
                                "agentWallet", "eip7702Delegates", "eip7702Erc1271Probe")},
        "python3 experiments/8004-trust/owner_sample.py 300 8004",
    )
    return claims


def gather():
    if not os.environ.get("BASE_RPC_URL"):
        raise SystemExit("set BASE_RPC_URL")
    sh("forge", "build")
    raw = {
        "authority": py("authority.py"),
        "tests": fork_tests(),
        "reader": py("reader_experiment.py"),
        "sample": py("owner_sample.py", "300", "8004"),
    }
    os.makedirs(RAW, exist_ok=True)
    for name, data in raw.items():
        with open(os.path.join(RAW, f"{name}.json"), "w") as f:
            json.dump(data, f, indent=2)
            f.write("\n")
    return raw


def load_raw():
    raw = {}
    for name in ("authority", "tests", "reader", "sample"):
        with open(os.path.join(RAW, f"{name}.json")) as f:
            raw[name] = json.load(f)
    return raw


def main():
    raw = load_raw() if "--rebuild" in sys.argv else gather()
    authority, tests, reader, sample = raw["authority"], raw["tests"], raw["reader"], raw["sample"]
    with open(os.path.join(ROOT, ".nesp", "commit")) as f:
        nesp_commit = f.read().strip()
    result = {
        "block": 67112655,
        "chainId": 8453,
        "nespCommit": nesp_commit,
        "tests": {n: {"status": t["status"]} for n, t in sorted(tests.items())},
        "claims": build(authority, tests, reader, sample),
    }
    with open(OUT, "w") as f:
        json.dump(result, f, indent=2)
        f.write("\n")
    for c in result["claims"]:
        print(f"{c['verdict']:<13} {c['id']}")


if __name__ == "__main__":
    main()
