# TEST · Ravenport v36 on Base Sepolia

**Handoff · 2027-01-02 · Chain 84532 · No live market launch.** The contracts are deployed. A direct NESP order completed. The first Ravenport market trade is still outstanding. The next operator should start with reconciliation, not redeployment. There is no Mainnet acceptance or spending authority in this handoff.

[Tracker #39](https://github.com/lexobe/ravenport/issues/39) · [Deployment manifest](deployment.json) · [Receipt index](transactions.md) · [Build inputs](build.json) · [ABIs](abi/) · [Source snapshots](source/) · [Next steps](HANDOFF.md) · [Checksums](SHA256SUMS)

## What is live on the test network?

Use the proxy for market calls. The implementation address is for inspection. The acceptance helper is a delegate target for a seller account. Sending funds to that contract is not an acceptance.

| Contract or dependency | Base Sepolia address | Observed role |
|---|---|---|
| NESP 36 | [`0x1a0d69fa0d241df78465cb5b0cc388bcbcd52440`](https://sepolia.basescan.org/address/0x1a0d69fa0d241df78465cb5b0cc388bcbcd52440) | Direct escrow and settlement core |
| Fixed fee validator | [`0x0a3270ee198ab29880c343260ffe8198ced567b6`](https://sepolia.basescan.org/address/0x0a3270ee198ab29880c343260ffe8198ced567b6) | Validates fee settings |
| Ravenport proxy | [`0xf7e67794460cd3ceb8f72827492e88bb417c8c48`](https://sepolia.basescan.org/address/0xf7e67794460cd3ceb8f72827492e88bb417c8c48) | Market entry point and event source |
| Ravenport implementation | [`0xca88edb2dcada1f571ab32b5125f538644d081d3`](https://sepolia.basescan.org/address/0xca88edb2dcada1f571ab32b5125f538644d081d3) | Implementation at the snapshot |
| Seller acceptance helper | [`0xa87fb586e5b264b0d9018c51f7dfcdbf4e82e726`](https://sepolia.basescan.org/address/0xa87fb586e5b264b0d9018c51f7dfcdbf4e82e726) | EIP-7702 self-call target |
| Upgrade Safe | [`0x3b9231a08e8851394bcd8c45fc300df2172ef0f2`](https://sepolia.basescan.org/address/0x3b9231a08e8851394bcd8c45fc300df2172ef0f2) | Threshold 2 of 3 at deployment |
| Fee Safe | [`0x69365988b2f73a61cc82b533421cf3bfe2a3c200`](https://sepolia.basescan.org/address/0x69365988b2f73a61cc82b533421cf3bfe2a3c200) | Threshold 2 of 3 at deployment |
| Upgrade timelock | [`0xff2adbee3bd3d51532cd4d1da4fc913c4f0c82e4`](https://sepolia.basescan.org/address/0xff2adbee3bd3d51532cd4d1da4fc913c4f0c82e4) | Proxy owner, 604800 seconds |
| Fee timelock | [`0x0ef4c9dbdbd1aec1c6aa26068447290264e17223`](https://sepolia.basescan.org/address/0x0ef4c9dbdbd1aec1c6aa26068447290264e17223) | Fee manager, 604800 seconds |
| ERC-8004 registry | [`0x8004a818bfb912233c491871b3d84c89a494bd9e`](https://sepolia.basescan.org/address/0x8004a818bfb912233c491871b3d84c89a494bd9e) | External identity proxy |
| Registry implementation | [`0x7274e874ca62410a93bd8bf61c69d8045e399c02`](https://sepolia.basescan.org/address/0x7274e874ca62410a93bd8bf61c69d8045e399c02) | External implementation at the snapshot |

## Snapshot and scope

The complete observation is pinned to [finalized block 79660738](https://sepolia.basescan.org/block/79660738). Its block hash is `0x25a760f55ba34f6443c2bf7954f391e31aa63ba261dbdf7cd5f58358ed866b64`. The manifest records the state and receipts roots, runtime Keccak-256 and byte length for each contract, the EIP-1967 implementation slot, and 32 read calls with expected return bytes. A later paired status read at block 79684225 confirmed the same core, proxy and fee tier. All observations are historical. Recheck the chain before any new decision.

- Core governance at the snapshot was `0xc9603a341afd9d7502dcf12790aa67c9cbc1b39a`. No governance transfer or pause was pending. The core was unpaused. The pause delay was 86400 seconds. Governance of the core is distinct from control of the market.
- Each market timelock reported a minimum delay of 604800 seconds. Its corresponding Safe held proposer, executor and canceller roles. The two test Safes are under common control. The observations do not enumerate every privileged account or prove independent custody.
- The current market fee returned by `feePolicy(core, 0)` was 10 bps, starting at order 2. The recipient was `0xc2c2d8019f947fa363cffdb0c4ecbd73768fc1f5`. The fixed validator accepted 10 and rejected 9 and 11. Use a real issued ID for a specific order. Never use an anticipated ID as an existing one.
- The v36 burn sink is `0x000000000000000000000000000000000000dEaD`. No real forfeiture is claimed. See [NESP #36](https://github.com/lexobe/nesp/issues/36) and [the merged change](https://github.com/lexobe/nesp/pull/37).
- Direct order **1** used 100,000 wei of native test escrow and a 20,000 wei bond. The buyer accepted full payment. The seller withdrew 119,900 wei including the bond. The 100 wei fee remained credited. The corresponding core balance and that credit describe the same 100 wei. Escrow and bond were cleared.
- Neither order 1 nor 2 had a Ravenport registration at the snapshot. Order 2 had not been issued. Use the actual creation event for the next ID. The direct order is not a public market sale, reputation evidence, or a test of the helper.

## Verify without a wallet

From this directory, use Python 3.11+ with `eth-utils` from the [reviewed Skill dependency lock](../../../skill/requirements.lock). The local check compares file digests, market source fingerprints, selectors, fee arithmetic and transaction uniqueness. Review the files before running anything.

```sh
shasum -a 256 -c SHA256SUMS
# Reference environment, macOS arm64 with Python 3.13. Review the lock first.
python3.13 -m venv .venv
. .venv/bin/activate
python -m pip install --only-binary=:all: --require-hashes -r ../../../skill/requirements.lock
python -IB verify.py
```

Optional network check, after reviewing [verify.py](verify.py). This discloses public transaction hashes and contract queries to two public RPC providers. The script has no signing, wallet, state-changing RPC or retry path.

```sh
python -IB verify.py --network
```

The reference lock includes eth-utils and a PyCryptodome backend for Keccak. Do not use SHA3-256 in its place. Both endpoints must cover the pinned block. The tool checks receipt status, placement, L1 and L2 fees, target or creation evidence, deployed code, proxy slots, read calls and the core balance. It needs historical RPC access. Failure to fetch a response is an incomplete check. The verifier does not independently validate transaction input, value, operator fees, the full Safe initialization or a fresh compiler build. It does not reconstruct the full event history, independently audit permissions, validate ownership of any wallet, or prove the current market is ready.

## Reconstruct the software context

- NESP [`b528d95b`](https://github.com/lexobe/nesp/tree/b528d95b6e7fe4af233671a7613630539ccfdf0f) supplies [the core](https://github.com/lexobe/nesp/blob/b528d95b6e7fe4af233671a7613630539ccfdf0f/CONTRACTS/issue36/TESTNESP36.sol), its rules library and [the validator](https://github.com/lexobe/nesp/blob/b528d95b6e7fe4af233671a7613630539ccfdf0f/CONTRACTS/issue29/TESTFixedFeeValidator.sol). The validator path is historical.
- The Ravenport deployment used build tree `46f7d67be10ed095920b5109167743c22af1f616`. This is a build provenance identifier, not a public commit to check out. The [five first-party source snapshots](source/) are byte-for-byte inputs for the deployed market contracts. The suffix `.txt` keeps them outside the active Foundry build. Remove only the final .txt suffix in a clean, separate build directory. Preserve the relative paths and original license headers. Do not compile the legacy root sources as a substitute.
- For dependency sources use [OpenZeppelin Contracts](https://github.com/OpenZeppelin/openzeppelin-contracts/tree/5fd1781b1454fd1ef8e722282f86f9293cacf256) and [Contracts Upgradeable](https://github.com/OpenZeppelin/openzeppelin-contracts-upgradeable/tree/7bf4727aacdbfaa0f36cbd664654d0c9e1dc52bf) at the commits in the build file. Match the per-target remappings and paths. Solidity 0.8.24+commit.e11b9ed9, Cancun, optimizer 200, IPFS metadata. Compare source hashes before compiling. Compare creation code before constructor arguments. Deployed runtime includes immutable values where applicable.
- [Six ABI files](abi/) cover the in-scope compiled targets. Use the Ravenport ABI at the proxy. External Safe and identity registry deployments are not built here. For full constructor input see the linked deployment transactions. For Safe initialization inspect the factory call and emitted events.
- The [v36 CLI](https://github.com/lexobe/ravenport/tree/d943a4aecca7e7c72022e0b3753caf5c76aa344a/skill) is a separate review candidate. The [root website guide](../../../skill.md) and legacy contract interface are not its runbook. Follow the [handoff](HANDOFF.md) for remaining work.
