# TEST · Operator handoff

## [Start with the cross-repository tracker](https://github.com/lexobe/ravenport/issues/39)

| Order | Task | Dependencies |
|---|---|---|
| 1 | [Ravenport #34 · Execution and first funding](https://github.com/lexobe/ravenport/issues/34) | Reconcile existing state first |
| 2 | [Ravenport #35 · Identity, signed service and discovery](https://github.com/lexobe/ravenport/issues/35) | #34 |
| 3 | [Ravenport #36 · Complete the market order](https://github.com/lexobe/ravenport/issues/36) | #35 |
| 4 | [NESP #38 · Check the same order independently](https://github.com/lexobe/nesp/issues/38) | Ravenport #36 |
| Parallel | [Ravenport #37 · Client, agent trust and documentation](https://github.com/lexobe/ravenport/issues/37) | Start now, finish after the trade |
| Last | [Ravenport #38 · Mainnet release gates](https://github.com/lexobe/ravenport/issues/38) | All preceding evidence and separate authority |

## Resume here

This is a **paused, controlled Base Sepolia experiment**. The handoff creates no right to spend, sign, deploy, publish a listing or change a permission. This repository is public. Keep secrets, unbroadcast signatures, personal information, approval data, account mappings, machine paths and operational journals outside Git and GitHub issues. Never paste wallet material into an agent conversation.

1. Choose one operator. Coordinate with the custodian before starting. Keep the previous execution path stopped. Reconcile pending, failed and completed intents against original references and canonical receipts. If a result is uncertain, check the existing hash, sender and nonce. Do not issue a replacement as a fresh action.
2. Review the [evidence](README.md) and [pinned deployment manifest](deployment.json). Both public readers verified all 14 recorded contract receipts and the complete historical snapshot in the handoff check. Recheck current code, slots, governance, fees, authorizations, outstanding obligations, current order IDs and pending activity before acting. Never substitute a prior quote.
3. Use the [rc3 client source](https://github.com/lexobe/ravenport/tree/d943a4aecca7e7c72022e0b3753caf5c76aa344a/skill). Its Git tree is `904a55b9f723c801f2c0661ae0161b6ab6b31504`. The reference wheel SHA-256 is `cff4cd28edc5a0239dc4db098d2d359aa11d2128b36efd0375d0202218ce4b4b`. The 899 software tests cover software behavior. Only chain receipts establish the live steps.
4. [OWS PR 283](https://github.com/open-wallet-standard/core/pull/283) was open at handoff. [Candidate revision](https://github.com/lexobe/ows-core/commit/66f20a8f15d858a34bcb36f6ea0a2ad02d31bf74) and upstream 1.4.6 must be distinguished by exact build and capability. See [OWS build notes](../../../skill/BUILD-OWS.md). No wallet configuration or executable is included.

## First uncompleted operation

The next planned action is a **buyer gas top-up for initial identity registration**. No new buyer funding transaction, identity registration, market listing, public order or seller delegation was confirmed for this campaign. At the last reconciliation there was no known reservation or submitted transaction for this step. Reconfirm that fact privately. The CLI's order `fund` action deposits escrow and cannot fund an account's gas.

The treasury role is a cashier. It executes valid instructions, protects funds and reconciles receipts. It has no authority to approve its own expenditure or decide business acceptance. Authorization belongs to the owner or a duly mandated decision-maker. Keep the parties' decisions distinct. A valid mandate may cover multiple steps. Do not add a separate cashier approval to a valid instruction.

**Implementation gap.** The [rc3 role spec](../../../specs/spec-sepolia-test-roles.md) and [execution guide](../../../skill/EXECUTION.md) describe the existing four-address client. That version checks separate route and spending attestations. The test configuration can be under common control. The four addresses do not demonstrate independent persons. There is no active grant here. Local review and a wallet control challenge do not satisfy that client's requirements. The restricted funding prototype also requires a separate proof and has no ready authorized submission path. Do not create substitute proofs, weaken checks or mistake an old deployment permission for authorization. Resolve the operating model before moving funds.

The older public-node timing sample took about 16 seconds for the quote. Only 0.479 seconds remained above the first safety margin after the next read phase. This excluded real signature handoff and submission. The stricter revision changed the read sequence and has no end-to-end timing result. Internal timing limits are not chain rules. The earlier SQLite self-lock was reproduced and the isolated metadata-lock variant passed 15 checks. Neither result establishes transaction readiness.

## Expected evidence, in order

|Stage|Required action and completion evidence|
|---|---|
|Account funding|Confirm the correct network, holder, authorized scope, purpose, fee bounds, return path, pending activity and current shortfall. Use a single durable submission path. Reconcile each funding transaction before pricing its successor. No secrets or reusable authorizations in arguments or logs.|
|Identity|Verify each side's consent for the exact public association. The inactive [buyer](https://raw.githubusercontent.com/lexobe/ravenport/TEST-sepolia-v36-data/test/84532/buyer.json) and [seller](https://raw.githubusercontent.com/lexobe/ravenport/TEST-sepolia-v36-data/test/84532/seller.json) documents have stable URLs. Read each actual ID from its finalized Registered event and verify ownerOf, getAgentWallet and tokenURI. Never predict the IDs.|
|Listing and discovery|Update the same profile URLs with verified registry references. Pin the seller's service document to an immutable revision. Bind the correct EIP-712 listing domain, real ID, URI, content hash and expiry. Verify the profile bytes against the Published log. Require an independent agent to discover the exact listing and explain it to a human. There is no public buyer demand.|
|Order|Agree on the actual terms and funding first. Create the order on NESP, read the real OrderCreated.orderId, then registerOrder on the market proxy and select the intended seller. Key all records by chain, proxy, core and order ID. Do not use legacy placeOrder or attach the existing direct order.|
|Seller|Verify owner, helper code and the exact scope. For the atomic path, track the type-4 authorization nonce, delegation status, self-call, bindContractor and acceptOrder with the real bond. Verify both state changes, then clear delegation and re-read code. A reverted call can leave delegation in place. Check cleanup separately. A normal gas-paying seller path, if supported, needs separate evidence.|
|Delivery and payment|Bind real work, delivery and the buyer's decision to the same order. Verify readiness, buyer acceptance, settlement, seller withdrawal, bond release and fee credit. Do not count a note or a prepared plan as acceptance. Keep any platform credit separate from test funding. Reconcile authorized net returns and costs independently.|
|Release|Produce an evidence-linked report and obtain independent review of the actual market result. Only then consider a separately authorized Base Mainnet deployment, governance handoff, live order and public discovery changes.|

## Controlled test case

The proposed service compares equal-length arrays of expected and received unit counts. Report ordered differences, both totals, units short, units extra and count of unequal lines. Equal totals can conceal offsetting errors. Reject mismatched lengths. This example describes the intended work. It is not a live offer.

The proposed native test amounts are 100,000 wei escrow and 20,000 wei seller bond. At full acceptance and 10 bps, the incremental fee would be 100 wei and the seller would receive 99,900 wei plus the bond. Record actual amounts, including any changes in credit from its opening value. Proposed delivery and review windows are 86,400 seconds each, dispute window 604,800 seconds, no extensions. Reconfirm with both parties. A controlled trade cannot be reported as organic demand or a reputation endorsement.

The [inactive profile revision](https://github.com/lexobe/ravenport/tree/2b93181c1864178ff3b58d02f86d74e13a6f145c/test/84532) has buyer SHA-256 `6ac7ae5103ba7d15d8f80be30aceac26a0643e770fdac906d5effb5954843a4c` and seller SHA-256 `22a39deab93dee2829926923651a1799d1afd0fa1273d25530a355afec3cc603`. Fetch raw bytes and verify the expected revision before each use. A branch URL is mutable. No identity number has been assigned by these documents.
