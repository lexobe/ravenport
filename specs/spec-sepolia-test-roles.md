<!-- SPDX-License-Identifier: CC0-1.0 -->
# Controlled TEST roles on Base Sepolia

This is the normative rule for operating a controlled Ravenport v36 TEST market experiment on Base Sepolia (chain ID 84532). It defines who may operate the test roles and how the client distinguishes them. It does not authorize a particular operation or change the contracts, the marketplace protocol, ordinary wallet policy or any other network.

## Four role addresses

One operator MAY manage all four addresses on the same device under the same operating-system user. The test MUST use four distinct, nonzero EVM addresses, one per role.

| Field | Responsibility |
| --- | --- |
| `reviewer` | Verify the exact route and scope and sign the existing route attestation. |
| `authority` | Check the spending mandate and limits and sign the decision for the exact plan. |
| `buyer` | Send buyer transactions and decide whether the work meets the agreed criteria. |
| `seller` | Send seller transactions, accept the agreed terms and deliver the work. |

The two parties MUST use the same four-address mapping. All six pairwise comparisons MUST pass. A role label, account name or derivation index cannot substitute for a verified address. Different addresses establish role separation only. Report the test as controlled activity. It MUST NOT be represented as independent custody, independent review by another person, organic demand, reputation or endorsement.

## Decisions and limits

Within an existing valid mandate, the operator MAY automate verification and both required attestations. The test requires neither a second person, device or operating-system account nor a new human confirmation for each covered step. There is no extra signature for the role table. The route and spending signatures remain distinct, valid and attributable to their designated addresses. Each step MUST be verified against its own authorized plan, purpose, chain, identities, amounts, fees, scope and expiry. A missing, invalid, expired, changed or out-of-scope decision MUST stop that step. Neither old grants nor inspection pins grant this permission.

The configurations MUST bind the role table to the protected trust entry and execution scope. Compare both sides before use. A change to the table requires fresh verification and authorization. The test exception does not apply to a configuration that omits the table. Keep ordinary configurations and existing request histories separate. A change of scope MUST NOT restart a pending request.

Keep the parties' business consent and delivery decision, two-source checks, key protection, recovery, stop controls, spending limits, duplicate prevention, cleanup and exit reserves. Only the designated submitting channel may send an approved step. Reconcile uncertain outcomes by the original request without resubmission. Normal fee accrual continues. Account separately for opening credit and new fees. Do not use the fee recipient to pay gas, withdraw its credits, offset costs, transfer its funds or sweep its balance. This rule grants no permission to publish, disclose information or move funds.

Base Mainnet retains its separate independent review, authorization, governance and Ledger requirements. A controlled TEST result cannot serve as Mainnet authority. The ordinary Base Sepolia inspection profile remains read-only. The legacy `placeOrder` interface is outside this rule. The v36 flow creates an order at the core and registers its actual order ID at the market.
