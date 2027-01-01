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
