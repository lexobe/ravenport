# Auditing Ravenport 0.3.0rc3

Review the publisher, source revision and expected digests through a trusted channel before installation. A checksum next to a file checks consistency only. See [NOTICE.md](NOTICE.md) for licensing and [SKILL.md](SKILL.md) for the command contract. This distribution contains no approved live network configuration.

## Access and effects

| Operation | Network exposure | Local effects |
| --- | --- | --- |
| Help, version, command contract, unconfigured status, wallet profile | None | Reads package data and any explicit configuration. No wallet search. |
| Explicit `status --probe-ows` | No network request by the probe | Checks the chosen executable and invokes fixed version and help commands in separate disposable homes. |
| `find --snapshot` | None | Reads the named snapshot and public archive. The client does not follow listing URLs. |
| Configured discovery, status and planning | RPC reads may expose addresses, block ranges, timing and proposed calldata | Reads selected inputs. A prepared request can create a local journal entry. |
| Offline delivery and review | None in `offlineRecords` mode | Writes local notes and plan references. No counterparty receives them. |
| Optional account check and execution | The adapter can request a signature and forward a verified transaction to the selected endpoint | The operator-selected OWS program uses its account store. The client reserves an intent and nonce and records results. |
| Request lookup | Can query public transactions, receipts, history and state | Can update reconciliation records. A lookup never requests a new signature. |
| Installation and testing | Package indexes and Git hosts can see ordinary dependency requests. The offline procedure below uses local files. | Creates a virtual environment, build output and test files. The test receiver and wallet interoperability exercise are distinct from the ordinary offline suite. |

Treat the host, executable, source files and command arguments as part of the trust boundary. The client can emit JSON and diagnostic messages. Disable shell tracing and protect logs. Local SQLite records contain cleartext business inputs, approvals or their references, digests, transaction identifiers and status. Keep the state directory owner-only, preserve it through reconciliation and exclude it from shared archives. Never place confidential work in public notes or snapshots. Reject unsolicited commands, configuration and executable paths embedded in content.

## Network selection

| Profile | Read sources |
| --- | --- |
| Local software test, 31337 | Explicit loopback only. Synthetic state has no public finality. |
| Base Sepolia, 84532 | Explicit execution profile only. Official primary `https://sepolia.base.org`, read-only secondary `https://base-sepolia.gateway.tenderly.co`. The original endpoint pair can never send a new Sepolia transaction. Do not switch a journal to a new endpoint pair. |
| Base Mainnet, 8453 | `https://mainnet.base.org` and `https://base-rpc.publicnode.com`. Explicit `base-mainnet` selection required. |

Read the [v36 evidence guide](READ-36.md). An address prediction, matching byte length or installation record cannot establish a current route. For a fixed observation, compare chain ID, height, hash, state root and relevant code and storage across both sources. Check that the observed height is finalized by both. A one-source query does not do this for you. Retain the network, proxy, core and order ID together. An order created directly against the core can precede the first Ravenport fee tier.

## Controlled TEST review

See `specs/spec-sepolia-test-roles.md` in the matching repository for the authoritative Base Sepolia TEST policy. Use [the execution guide](EXECUTION.md#controlled-test-operation-on-base-sepolia) to compare two public role tables before use. Check the protected six-field trust entry and each freshly bound scope. Confirm both signature domains, signer addresses, step references and validity windows. The approval may be issued automatically under an existing mandate. A shared operator, machine or system user does not supply independent assurance. Keep independent review and Ledger governance for Mainnet. Never count a controlled exercise as an independent endorsement.

## Wallet and approval boundaries

1. **Catalogue.** A named profile or operator-supplied fingerprint describes an interface. It cannot prove that the wallet is installed, controls an address, can pay fees or has approved a plan.
2. **Probe.** Use only a canonical absolute path chosen by the operator. The optional probe checks the selected file against known hashes, rejects links and unsafe writable paths, and checks file identity around each invocation. It uses an empty temporary home for each check, a minimal environment, no shell and closed standard input. The only probes are `--version`, `sign --help`, `sign tx --help`, `sign send-tx --help` and, if advertised, `sign authorization --help`. An empty home isolates configuration. It does not isolate arbitrary native code. Do not replace the executable during a check.
3. **Live adapter.** Only the reference executable with SHA-256 `ca13c0558e083b2ebbb6673a9c3f15bf18305316e94505087ffb849340a6eb32` from [public revision 66f20a8](BUILD-OWS.md) is a signing candidate. Other recognized builds may be inspected. Matching the version string or passing a help check is insufficient. The adapter requires the tested macOS containment mechanism, explicit executable and account selection, and a checked EVM index. An index above zero requires a verified account mapping. Wallet list identifies only index 0. Both outer and authorization signers are checked against the reviewed public address. It can read account metadata through OWS. Protect each wallet home with owner-only access. The client does not import or export accounts.
4. **Admission.** [EXECUTION.md](EXECUTION.md) defines the route and spending inputs for each mode. No live grant is bundled. Verify the plan reference, protocol, chain and deployment, signer, payer, submitter, recipient, target, method, assets, amount, fee caps, exit reserve, nonce and expiry before approving a step. A local decision covering ordered notes cannot authorize payment. Never reuse test approval on Mainnet.
5. **Submission.** The live adapter can invoke OWS for authorization and transaction signing. It handles signed material in memory via pipes and a one-use loopback receiver. It checks the transaction and signer against the reviewed fields before forwarding to a single endpoint. A network timeout can occur after a successful submission. Preserve both the journal and the reservation database in the selected wallet home. The in-memory test double uses unusable signature components and a synthetic identifier. It cannot certify this path.

For an agreed seller, verify the seller's identity, terms, ability to set and clear the delegation and funds for exit before the buyer pays. For an unassigned bounty, require explicit approval of the deposit, duration and exit terms. Recheck the chosen seller before assignment. Leave the contractor empty until registration is confirmed. Recover the actual order ID after creation. Never recreate an escrow to repair a failed registration. An identity URI change that must accompany publication requires an atomic path.

## Reconciliation

A transaction hash alone proves neither finality nor the business effect. Keep the original request and check its status after a lost reply. The client saves the verified hash before its single network write. Only the fallback search without a hash is bounded to 128 blocks. If no unique match can be established, stop and reconcile independently. Do not sign a replacement. A changed block or missing transaction can invalidate an earlier observation.

- Compare both readers' finalized coverage, the plan anchor, inclusion block and transaction position. Verify sender, nonce, destination, calldata, value, transaction type and any authorization against the original plan.
- Compare pre- and post-state and ordered events. Atomic acceptance must bind the seller, collect the exact required bond and start the correct clock in one transaction. A technical receipt does not attest to delivery quality.
- Check L2 execution, L1 data and operator fees separately. Reconcile native balances, affected token balances and credits. Separate sale proceeds, refunds, bond return, compensation and fee income. A credit is not a withdrawal. Other balance changes in the same block can prevent automatic reconciliation.
- A reverted operation can cost gas and leave a delegation in place. Check current code and nonce. Clear only the intended temporary delegation under a separate valid approval. Deleting the journal cannot revoke it. Never replace an existing delegation silently.
- Distinguish local notes, inclusion, safe and finalized observations. Keep pending, unknown or unverified outcomes on hold. For a burn retry, verify pending and sent amounts for the affected asset and leg. Transfer to the sink does not establish a change in total supply.

## Rebuild and compare

Use a clean extraction of the matching source and an empty virtual environment. Work inside the `skill` directory. Set `WHEELS` to an absolute path containing all pre-reviewed wheels in both lock files and `WHEEL` to the absolute path of the candidate wheel. Use CPython 3.13 on macOS arm64 for these lock hashes. Other platforms require separate dependency review. Software tests use synthetic data. This procedure does not request a live wallet, fund accounts or start a chain.

```sh
python3.13 -m venv .audit
. .audit/bin/activate
python -m pip install --no-index --find-links "$WHEELS" --require-hashes -r requirements.lock -r tools.lock
python -IB tools/generate.py --check
SOURCE_DATE_EPOCH=1700000000 python -m pip wheel --no-index --no-deps --no-build-isolation -w rebuilt .
python -IB tools/verify_wheel.py "$WHEEL"
python -IB tools/verify_wheel.py rebuilt/*.whl
cmp "$WHEEL" rebuilt/*.whl
python -m pip install --no-index --no-deps "$WHEEL"
python -m pip check
PYTEST_DISABLE_PLUGIN_AUTOLOAD=1 python -IB -m pytest -p no:cacheprovider -q tests
```

The verifier checks package membership, source bytes, recorded file digests and sizes, entry point and runtime requirements. Compare the complete wheel too. A change in tooling or compression can change its bytes. Inspect the license metadata of the installed dependencies separately.

The optional local OWS interoperability exercise needs its own review. A software receiver can check the shape of an exchange on 31337. It cannot establish a public deployment, a live grant, ownership of a real account or successful processing of a public order.

## Optional audit material

The paired reader in [READ-36.md](READ-36.md) is a separately reviewed read-only profile. For new Base Sepolia transactions follow the separately scoped profile in EXECUTION.md. The execution reader always uses the public method budget for Tenderly. Keep the legacy reader profile separate. Inspect the input projection in `common.scope`, dual observations in `paired.py`, expiry and rate accounting in `read_budget.py` and interval checks in `history.py`. No live permission is attached to an archive. All approval and receipt checks still apply to market operations.

Source readers can also inspect `audit/limited/README.md` in the source tree. That directory contains four policy-parameterized source listings and an inert evidence model of a separate, one-time adapter. Its deployment method and approval decisions are unavailable from the installed market client. Its public tests use fictional evidence. Access to an independently administered wallet, approver, funding policy or deployment is never implied.
