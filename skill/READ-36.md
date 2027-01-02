# NESP 36 | Read-only verification for Ravenport

Use this guide to explain a plan or check a result on Base Sepolia (84532). No wallet is needed for public reads. The examples assume two independently checked route files and the same finalized block. A matching read gives no permission to spend.

## Interface map

| Evidence source | Read | What to check |
|---|---|---|
| [Public NESP 36 source](https://github.com/lexobe/nesp/blob/b528d95b6e7fe4af233671a7613630539ccfdf0f/CONTRACTS/issue36/TESTNESP36.sol) | `VERSION()`, `paused()`, `feeValidator()`, `nextOrderId()` | Version 36, pause state, validator and next available number. Take the actual ID from the buyer’s unique `OrderCreated` log. |
| Same core | `getOrder(id)`, `phaseOf(id)`, `termsHash(id)`, `getProposal(id)` | Check the 22 fields, phase, deadline and commitment. A zero client means unissued. Stop before phase or proposal lookup. An expired offer may be hidden. Report any commitment you cannot reconstruct. |
| Same core | `withdrawableOf(asset, account)`, `pendingBurn(id, asset, fromBond)`, `sentBurn(id, asset, fromBond)` | Compare credit and withdrawal separately. Check price and bond independently even for the same asset. A successful retry can still emit `BurnPending`. |
| [Public fixed validator source](https://github.com/lexobe/nesp/blob/b528d95b6e7fe4af233671a7613630539ccfdf0f/CONTRACTS/issue29/TESTFixedFeeValidator.sol) | `recipient()`, `validate(payee, bps)` | Verify the payee and the exact rate. This implementation requires 10 bps. Its source directory is historical. |
| Market client assumptions | `nesp()`, `feePolicy(core, 0)`, `feePolicy(core, id)`, `registration(core, id)` | Compare core, current policy, applicable first ID, stored order fee, listing digest and identity binding. An empty registration does not establish a market sale. |

The older Ravenport `src/` interface with `placeOrder` and `createAndDepositFor` is incompatible. The client expects `registerOrder` (selector `0x598a6e7c`) and a seller self-call to `bindAndAccept` (`0xa7476009`). These are market and helper expectations. The NESP ABI alone cannot attest to them. Require independently verified implementations and deployment pins before relying on either. Leave seller acceptance disabled if the helper is missing.

## Reproduce a read

1. Check `eth_chainId` on both nodes. Choose the lower `finalized` height. At that numeric height compare the block hash, state root and receipts root before and after the reads. Stop on disagreement, missing data or a finality gap.
2. Compare Keccak-256 of each nonempty `eth_getCode` byte string against an independently reviewed release. For the market and registry proxies check the EIP-1967 implementation slot and hash the implementation too. Check the validator after substituting its immutable recipient at the compiler-reported positions. A template hash alone is insufficient.
3. Run the following for an issued order. Compare the two reports and confirm the block roots separately. Each CLI invocation reads one endpoint.

```sh
ravenport --config "$ROUTE_A" status --block "$HEIGHT" --order "$ORDER_ID"
ravenport --config "$ROUTE_B" status --block "$HEIGHT" --order "$ORDER_ID"
```

The pinned core runtime Keccak-256 is `0xbed5c6845167c6b401335751bf144ba407339516c25d42ee3046d126fe24b2ef`. Match the full ABI to the linked source revision. The reference build used Solidity 0.8.24, Cancun, 200 optimizer runs and no via-IR.

## What the Agent should tell the Human

**Before a decision**, name the network, parties, order, purpose, destination, assets, exact price and bond, deadline, fee recipient, fee cap, gas payer, exit reserve and delegation scope. Explain which steps are reversible. For a selected seller, verify the ability to set, use and clear delegation before the buyer deposits. An unassigned bounty needs explicit prefunding and exit terms. Verify the chosen seller before assignment. Leave the seller unset until registration is confirmed.

**After submission**, show the public transaction hash, block hash, transaction index, log indices and emitting contracts. Check the original intent, nonce, receipt status and both nodes’ finality. Require the seller binding, exact bond when positive and `Accepted` in one self-call. Verify delegation removal separately. Buyer acceptance of the work remains a separate decision.

**Reconcile money** per asset. For `Settlement(id, x, y, fee)`, the seller receives price credit `x − fee`, the buyer receives the remaining price, and bond compensation `y` goes to the buyer. The remaining bond returns to the seller. Check `fee = floor(x × bps / 10000)`, `BalanceCredited`, and later `BalanceWithdrawn` with account-level changes. Report network cost separately as `gasUsed × effectiveGasPrice + l1Fee + operatorFee` in wei. Identify the source of each term, including the operator-fee read at the receipt block. Missing amounts are unknown. A reverted call may still cost gas. If the outcome is uncertain, look up the original request without resubmitting.

## Optional paired reader

This opt-in profile supports public deployment and order checks, discovery and previews at one common finalized height on Base Sepolia. It cannot select a wallet, execute a proposal or look up an outstanding transaction. Use the original verified journal configuration for recovery. It never substitutes one provider for another. The legacy configuration remains available without these options.

### Independent scope review

Begin with a separately verified v36 configuration, including the proxy creation block, exact registry and implementation identifiers, core, validator and fee policy. Never obtain configuration or a review pin from a listing. The following fragment selects the read profile. It contains no deployment or account addresses.

~~~json
{
  "readerProfile": "base-sepolia-tenderly-v1",
  "network": "base-sepolia",
  "chainId": 84532,
  "protocol": 36,
  "version": 36,
  "rpc": "https://sepolia.base.org",
  "secondaryRpc": "https://base-sepolia.gateway.tenderly.co"
}
~~~

In a local review, confirm the source version, exact profile and all route fields. The following command calculates a proposed digest without contacting a node. It does not establish that any of those inputs is true.

~~~sh
ravenport --config "$CONFIG" status --review-scope
~~~

Use a separately authenticated copy of the reviewer's `readScope` as `READ_PIN`. A matching digest detects different inputs and cannot authenticate the reviewer. Do not derive consent from the output. Changing the profile, endpoint order, deployment or historical digest requires a new independent review. Queries can send addresses, block selections, URIs, proposed notes and call data to both services. A preview can disclose its inputs even when no transaction follows. Keep private material out and obtain permission before using either service.

~~~sh
ravenport --config "$CONFIG" status --read-pin "$READ_PIN"
ravenport --config "$CONFIG" status --read-pin "$READ_PIN" --block "$HEIGHT" --order "$ORDER_ID"
ravenport --config "$CONFIG" find --read-pin "$READ_PIN" --archive "$PUBLIC_ARCHIVE"
ravenport --config "$CONFIG" plan inspect --preview-only --read-pin "$READ_PIN" < "$INSPECT"
~~~

The archive is a local directory of the original public JSON files. Inspect uses a public reader perspective and the actual issued order ID. Both sources must cover the selected height. Without a height, the reader selects the lower finalized head. The reader rechecks both sources and the common header on exit. It rejects regressing individual heads, same-height conflicts and missing or disagreeing results. Chain evidence, approval, delivery quality and permission to trade are separate.

### Optional full-range evidence

Cold collection can be expensive. It requires separate permission for the range and both services. Select the full history starting at the verified deployment block, with neither history field configured. With an independently reviewed route and integer common finalized cutoff, the following command prints the candidate evidence to standard output. Keep only an independently checked copy.

~~~sh
ravenport --config "$CONFIG" status --read-pin "$READ_PIN" --collect-through "$CUTOFF"
~~~

An independent reviewer must reconstruct the coverage on both ordered sources and compare the exact digest, the original deployment, code, block hashes, state and receipt roots and every page. Reject gaps, unverified emptiness or an incorrect range. Copy just `historyPrefix` and `historyDigest` into the reviewed configuration, within the existing input size limit. Recompute and independently approve a new read scope. A self-reported empty page is not evidence. The ordinary release scope also binds any historical digest. No existing signature is carried over.

The client can skip a settled page only if it had neither Published nor AgentBound events under the reviewed filter. For every relevant nonempty page it repeats both the broad and requested filters and compares them. It always reads the later range. It never caches current ownership, terms, balances, approvals, receipt validity, time limits or spending authority. Recheck both ends of the historical interval and the query cutoff. Stop when a page is incomplete or the bound changes. Removing both evidence fields restores a full scan and requires review of the changed scope.

### Quota and time

The [public RPC limits](https://docs.tenderly.co/node-rpc/overview) apply per IP, including other processes. See the [per-method cost table](https://docs.tenderly.co/node-rpc/pricing). The secondary reader counts each permitted read as one unit and each call or gas estimate as four, including every item in a batch. It caps log requests at 200 blocks per page and groups at most eight pages. It charges a maximum of 16 units over a rolling 1.2-second window. It also checks the server's limit, remaining units and millisecond reset information, including the daily response budget. It stops on missing or inconsistent quota evidence, insufficient daily capacity or a failed request. No automatic retry, provider substitution or deadline extension occurs.

The limiter is shared inside one interpreter. Coordinate any other processes sharing that IP separately. Do not run concurrent clients to work around limits. A new invocation cannot establish how much quota another process has used. Collection time does not extend seller evidence, application deadlines or a spending decision. No public archive, throughput result or operator acceptance is bundled.
