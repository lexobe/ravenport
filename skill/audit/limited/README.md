<!-- SPDX-License-Identifier: CC0-1.0 -->
# V4 two-step adapter · offline source review

This directory is an **audit model** of the restricted funding and creation path. It has no command, provider, network access, executable handoff, account lookup or persistent store. The model functions in `review.py` for signing and submission unconditionally raise `PermissionError`. There is no enable switch. Nothing here demonstrates a deployment, account control, a current quote or permission to trade.

These files add no installed code, entry point or command. This source lives outside `src` and the default test tree. Run the audit explicitly from the repository root using Python 3.11 or later with the project's locked dependencies already available.

```sh
cd skill/audit
python -IB -c 'import sys, unittest; sys.path.insert(0, "."); from limited import test_limited; unittest.main(module=test_limited)'
```

The tests use only invented labels, prices, counters and records. Their byte strings stand for inert inputs. Do not supply private data, wallet material, signatures, transaction packets or real operating policies.

## Read the adapter source

The executable files in this review directory are a pure, manually composed evidence model. The four linked Markdown documents contain the actual control flow of the restricted adapter with policy substitutions. They are software listings for review, outside the Python import tree. Review both layers. The listing for `submit` shows the actual conditional control flow. Its host, pacing, policy inputs and account approvals are external. The limited path does not use the new paired market reader or its limiter. The ordinary market wallet backend is separate.

| Inspect | Source |
| --- | --- |
| Rebuilding the two business calls, checking limits and the earlier receipt, reserving a nonce, inspecting the binary, submitting to the wallet, decoding and binding the signed envelope, persisting its hash, one handoff | [Operation and signing](official.md) |
| Per-source request digests, immutable block and account evidence and fresh head comparisons | [Fixed observations](official_prefetch.md) |
| Independent read batches, new observations at the end of an interval and timing-only measurements | [Read batches](official_batch.md) |
| Finalized transaction placement, effective fees, actual balances, nonce and runtime checks | [Receipt verification](official_receipt.md) |

The listings refer to package siblings. Follow the executable checks in [program identity](../../src/ravenport/probe.py), [provider identities](../../src/ravenport/profiles.py), [journal and transaction fields](../../src/ravenport/journal.py), [durable stores and read scope](../../src/ravenport/common.py), [envelope recovery, persistent locks and single submission](../../src/ravenport/ows_live.py) and [dual-source and fee checks](../../src/ravenport/public_receipt.py). The externally built CLI is described in [BUILD-OWS.md](../../BUILD-OWS.md). The ordinary execution guide does not authorize the exceptional workflow.

In the software listings, `reviewed` denotes immutable external settings shaped like `review.Policy` in [review.py](review.py). Operational participant commitments, derivation indices, nonces, amount and fee limits, bytecode hashes and lengths, gas bounds, timing settings and deployment-specific labels have been replaced by policy fields or neutral names. `openingBuilderWei` means the opening balance before a top-up. The source-only model uses normalized input field names and computes its own review identifiers. Neither identifiers nor observations can be exchanged with a live system.

The operator independently verifies control of each public address at its exact index, approval scope, available balance, fee evidence and sole authority to deliver. A previous challenge, a digest or an echoed response cannot establish those facts. The caller must authenticate each outgoing phase under its own reviewed custody, verify both readers and limit the combined workload. No operator, approval files, account material, logs, deployment artifacts or operational limits are distributed. There is no public launch path through this directory.

## What to check

1. A reviewer needs an independently authenticated policy and the exact public input. The model accepts a frozen `Policy` value with no defaults. It checks its participant commitment and binds the entire policy, action and quote to a review reference. It cannot establish who authorized those inputs.
2. The expected network cost uses measured gas times base fee plus priority fee per gas, then one L1 estimate and the operator estimate. The gas limit rounds six fifths of gas upward. Reserve the smaller of the rounded 150% cost and the policy ceiling. For an already funded creation, also take the smaller amount left after protecting the exit reserve. The maximum network debit uses the gas limit times the common fee rate, twice the L1 estimate and the operator ceiling. Equality fits. Any excess fails. Neither the transferred principal nor the exit reserve receives a fee multiplier.
3. The first step moves exactly the shortfall. Both unsigned identities must match. The creation has zero value and an empty destination. Its prediction uses the builder and the reserved builder nonce. A later quote must fit the existing funding. The original transfer must be finalized under the same policy before creation. A lower requirement never calls for a second transfer.
4. Compare two ordered observations of the same fixed block. Check canonical block aliases, equal roots and pinned request digests. Compare all three account positions at the quote block, latest and pending. Only fixed-height values may be reused within the same reviewed intent. Require fresh latest, pending and header observations at every phase. The seal binds bytes. It cannot prove independent operators or an authenticated time source.
5. Keep a request key, a chain/sender/nonce slot and a plan reference. Reserve before any attempt. A stored hash does not establish transmission. Missing, conflicting or ambiguous evidence never grants a retry. A failed transaction still consumes fees and a nonce. A receipt comparison does not discharge old obligations.

## Source correspondence and differences

The executable evidence model works on normalized observations. The non-executing source listings preserve the operator algorithms with the substitutions described above. The model cannot attest to the exact bytes of a deployed process. No signer identity, private limit, account mapping, ledger, approval or deployment input is included. In the installed client, common.scope additionally binds readerProfile and historyDigest when present. These optional fields require a new review and confer no authority for this adapter.

| V4 source | Review source | Difference and limit |
| --- | --- | --- |
| `official.py` pair, wire, leg and build | `review.Policy.check`, `unsigned_identity`, `ceilings`, `review` | The chain, participants, index selections, nonces, input and runtime digests and sizes, limits and endpoint labels are required values. Only the input digest and unsigned size and hash are compared. The model does not return an unsigned transaction. |
| Original-plan reconstruction and predecessor lookup | `Review.ref`, `predecessor`, `evidence.reconcile` | The reference covers the normalized fields. Pass the result of reconciling the original transfer, never an unverified status label. The later quote omits the inactive transfer leg. |
| `official_prefetch.py` projection, seal and reopen | `ordered_page`, `header`, `consistent`, `seal`, `recheck` | Public raw page binding and normalized snapshot checks are separate. The caller supplies normalized observations. These routines do not authenticate a capture or obtain fresh reads. |
| `official_batch.py` response ordering and final recheck | `batch`, `pair`, `consistent`, `reconcile` | Responses are grouped in memory. No fetcher, cache, live timing probe or transport is included. Missing receipts return unknown. The model requires matching final snapshots, even where the original allows advancing heads. |
| `official_receipt.py` plan, record, fees and state | `_receipt`, `reconcile` | Compare normalized receipt, position, fees, sender and target balances, nonces, retained cash and runtime digest. Runtime and operator observations are supplied evidence. No bytecode or fee-oracle access occurs. The model does not reverify signatures or establish the canonical chain. |
| Request and signer journals, lock and remember | `Journal`, `check_trace` | In-memory uniqueness and order checks only. No durability, cross-process exclusivity, challenge, trusted host or crash recovery is provided. A hash must match both journal observations before a handoff can appear in the trace. |
| Sign, verify envelope and submit | [Source listing](official.md) and outline below | The review model cannot execute a process or grant approval. Its `sign` and `submit` always refuse. |

### Operator boundary in the original design

This outline summarizes the parameterized signing source above. For the actual approval, signing, verification and submission sequence, inspect the code in [the operation listing](official.md). The operator must establish independent control, immutable policy, protected storage and the exact binary identity outside the review package.

```text
Rebuild and bind the original plan. Reject a duplicate request or slot.
Require the finalized predecessor when creating.
Recheck observations and the independent decision for reservation.
Persist the request and reserve its intent and nonce in the operator store.
Recheck observations and the independent decision for signing.
Require the remaining time window and unchanged approved program identity.
At the isolated provider boundary, the original system requests a type-2
signature for the exact public unsigned fields. No network for that child.
Require only the expected two response fields. Decode exactly 65 bytes
from 130 hex digits with an optional hex prefix. Normalize the parity
and compare both reported recovery values.
Compare the canonical envelope with the original reviewed bytes.
Recover and compare the payer. Derive the transaction hash locally.
Commit that hash to the request and reservation journals before handoff.
Recheck observations and the independent decision for posting.
At most one handoff to the designated primary. No automatic retry.
Treat even a matching acknowledgment as pending until reconciled.
After a lost reply, compare the stored hash with two fresh observations.
```

Public transaction facts may be reconciled after quote expiry. The issuance window remains closed. The tests cover policy and amount mismatches, clipping and rounding, two-source disagreement, stale or changed observations, predecessor conflicts, duplicate reservations, a lost acknowledgment, residual checks and phase ordering. They do not exercise the operator boundary.

Ravenport-owned code and software tests use [MIT](../../LICENSES/MIT.txt). This guide uses [CC0 1.0](../../LICENSES/CC0-1.0.txt). See [the project notice](../../NOTICE.md) for scope and dependency terms.
