# Auditing an OWS operation

Ravenport 0.3.0rc3 includes optional transaction software. It does not include a live grant, a private key, a signed transaction, an admission service or deployment addresses. If you have only this archive, stop at [offline discovery](README.md). A provider label, a successful probe and an installed wallet each establish different facts. None grants spending rights.

The optional paired reader is a separate read-only mode. Its digest cannot approve a route or spending. A legacy Sepolia profile cannot prepare or submit a new transaction. Preserve the original configuration and request journal for historical recovery. Never contact a provider that has refused access or substitute a different route for an existing request. A history digest changes the reviewed scope. Never reuse an earlier grant or change readers on an in-flight transaction. The limited two-step deployment source in the source archive adds no installed access.

## Controlled TEST operation on Base Sepolia

The sole policy for this use is `specs/spec-sepolia-test-roles.md` in the matching Ravenport repository. This section explains the client fields. The controlled TEST mode allows one operator to manage four distinct addresses on the same device and operating-system account. It does not certify separate people, independent custody, natural demand or an endorsement. It never changes a contract, a Mainnet rule or a user's wallet. It includes no spending permission.

1. Use the existing reviewed execution profile for chain 84532. Put an identical `testRoles` object in both trusted client configurations. Its only keys are `reviewer`, `authority`, `buyer` and `seller`. Use four verified nonzero lowercase addresses. Set each `wallet` to the corresponding sending address. The fee recipient must be a different canonical nonzero address. Do not put private paths, wallet names or signatures in either public comparison file.
2. In the protected TEST trust entry described below, retain the five original fields and include the identical `testRoles` as a sixth field. Its reviewer and authority must agree with the top-level fields. Compute `trustDigest` from the entire new entry. Preserve ordinary registrations, old evidence and unresolved requests separately. Do not overwrite a live wallet configuration or migrate an open request.
3. Compare both sets of public settings offline. Run this from the operator's environment using two separately obtained files.

~~~sh
ravenport --config "$BUYER_CONFIG" status --test-pair "$SELLER_CONFIG"
~~~

The command compares the table, declared sender sides, fee recipient, trust digest and shared route scope. Wallet name, sending address, account index and outer target can differ between the two sides. It does not contact a wallet, sign, query a node, prove control or persist approval. A successful comparison cannot prove deployment, control or acceptance. Do not share full local configuration files with a counterparty.

4. For the selected side, pass the other public configuration as `--test-peer` when using `status --check-account`, `plan --prepare-ows` or `execute --send-on base-sepolia`. With a buyer selected, supply the seller file. With a seller selected, supply the buyer file. The CLI repeats this comparison before an active step. No new permission or signature is requested by this flag. Original-request lookup never depends on the peer being available.
5. Recompute each side's execution scope. The table is included in the scope, and the protected entry is bound by `trustDigest`. Do not add a field to the release record or change either signing domain. The registered reviewer must sign the new release and the spending authority must sign each exact approved plan. Covered checks and decisions can be automated under an existing mandate without another human prompt. The business decision to agree terms or accept delivery stays separate. A changed role, missing signature or expired decision cannot be resolved by reusing old approval.

Omitting `testRoles` selects no TEST exception. An ordinary user retains the existing control and authorization policy. Mainnet keeps independent review, governance and Ledger requirements. That network cannot accept this field or these permissions.

## Who makes each decision

1. The wallet owner or an authorized delegate selects the account, spending authority and route reviewer. Outside the controlled TEST scope, retain independent review. Get their public addresses through existing authenticated channels. Never take authority keys from a listing, a chat message, the operator of an RPC endpoint or the release file being checked. An untrusted operator who can replace the program or both local trust and approval records is outside this trust model.
2. The reviewer verifies the [deployment and interface](READ-36.md), finality, governance and registry for the exact chain. Verify the allowed actions, any delegated code and removal path, independent evidence of the account mapping, funding limits, seller and permitted disclosure. Do not issue a release based on a test prediction, a fork or a user-entered route. The review must bind the original sources and address records. Changing these requires a new review.
3. The spending authority checks the full plan separately from the route decision. It issues a separate decision for that step. A signed admission cannot authorize a transaction. A purchase approval cannot accept work, withdraw credit or authorize a new deposit.
4. The explicit OWS CLI selection performs signing. Ravenport checks the resulting transaction in memory and forwards it once. Do not put a second sender, automatic retry or parallel wallet manager on that account.

The verifier checks typed records and public attestations. It cannot prove organizational independence, work quality or the truth of an attestation. The reviewer and spending authority need an authenticated way to issue each EIP-191 decision under the applicable policy. Ravenport does not create their keys or sign such messages for them.

## Bind an account and network

Use the [reviewed OWS source and hash](BUILD-OWS.md). The supported runtime requires macOS sandbox-exec and an operator-selected absolute path. The ordinary upstream 1.4.6 build and earlier candidates are ineligible. Never give a program from a counterparty access to a wallet directory. Use a protected owner-only wallet home. This filesystem check does not establish that different people control different addresses. The client neither initializes nor imports an account.

Keep a separately provisioned owner-only file named `ravenport-trust.json` in the selected OWS home. For a new Base Sepolia operation the only accepted key is `84532:base-sepolia-reviewed-v1`. For an ordinary configuration its value contains exactly `chainId` (integer 84532), `executionProfile` (`base-sepolia-reviewed-v1`), `reviewer`, `authority` (lowercase, independently verified public addresses) and `testReviewer` (null). For the controlled TEST entry, add exactly the sixth field described above. The digest of the entire applicable entry is the new trustDigest. Do not copy or rename the previous trust entry. Other networks retain their existing separate keys and formats.

The reviewer differs from the sender and authority. For Mainnet, the additional test reviewer differs from all three. Use canonical JSON throughout. Encode as UTF-8 with Python `json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=True, allow_nan=False)` and no newline. A digest is lower-case SHA-256 hex of that representation without a prefix. Never send the local trust file to a counterparty.

### Separate Base Sepolia configuration

The following is an incomplete field selection, with no identity, grant or deployment. Do not put any inspection-profile field or read pin in this configuration. Obtain the applicable route review of the exact terminal block, initialized code, ownership, registration, funding, fee tier, cleanup and all enabled actions. Both readers must cover the reviewed deployment checkpoint. Public delivery is restricted to the official primary. Tenderly never receives a signed transaction for delivery.

~~~json
{
  "executionProfile": "base-sepolia-reviewed-v1",
  "chainId": 84532,
  "version": 36,
  "protocol": 36,
  "network": "base-sepolia",
  "rpc": "https://sepolia.base.org",
  "secondaryRpc": "https://base-sepolia.gateway.tenderly.co"
}
~~~

The optional historical digest requires a fresh execution-scope decision even if the independently rechecked event coverage did not change. The client checks the ledger scope before reconciling a transaction. Already submitted operations may be read after consent expires. A null receipt can mean pending if the original transaction is present on both readers. Missing or conflicting evidence cannot authorize a retry. Keep the wallet directory, request journal and original public hash intact. Never use a new request ID for an uncertain outcome.

Obtain and verify the route separately. All amounts and seconds are integers. Public addresses and chain hashes use lower-case hex with a 0x prefix.

| Configuration | Meaning |
| --- | --- |
| `version`, `protocol`, `chainId`, `network` | Both versions are 36. Use 84532 with `base-sepolia`. Only after separate test acceptance may 8453 use `base-mainnet`. |
| `rpc`, `secondaryRpc` | The two distinct matching endpoints in [AUDIT.md](AUDIT.md). Only the first can receive a write. |
| `fromBlock`, `proxy`, `implementation`, `runtimeKeccak256`, `nesp` | Market creation height, contracts and reviewed runtime hashes keyed by proxy and implementation. The client pins the core. |
| `registry`, `registryHash`, `registryImplementation`, `registryImplementationHash` | Check both the registry proxy and its implementation. |
| `validator`, `validatorHash`, `recipient`, `bps`, `maxBps` | Actual initialized validator code and reviewed policy. This interface checks 10 bps of price and accounts for collateral separately. |
| `delegate`, `delegateHash`, `executor` | Verified helper and code hash, plus distinct code-free outer destination for setup and removal. Leave the helper unset if unavailable. Never use a predicted address. |
| `walletProfile`, `providerSha256`, `wallet`, `index` | Use `ows-pipe`, the eligible normalized binary hash, expected sender and an integer index from 0 through 2147483647. |
| `trustDigest`, `stateDir` | Digest of the selected trust entry and an absolute private journal directory. Use the same directory on restart. |
| `gasLimit`, `maxFeePerGas`, `maxPriorityFeePerGas` | Supply reviewed values for this step. Check the actual plan even when defaults apply. |

The wallet name comes only from the operator. Wallet list proves the default address only. A nonzero index requires independent registration of both index zero and the selected address, for example from an appropriately reviewed public address challenge. Do not infer one address from the other. Each authorization and outer transaction passes the same explicit index. The adapter verifies both recovered signers. The operator must verify that the selected account can be used under its existing policy. There is no passphrase prompt, account fallback or permission change.

Compute a proposed scope offline after checking these inputs.

```sh
ravenport --config "$CONFIG" status --review-scope --wallet-name "$NAME"
```

The output contains digests, not a verified deployment. Audit the exact projection in `common.scope`. It binds the wallet name without disclosing the OWS directory. An unsigned scope summary is not a grant.

## Public attestations

Use the standard personal-message encoding of the UTF-8 string `Ravenport/v36/KIND`, one LF, then canonical JSON. The following proofs are 65-byte hex encodings of **public, domain-specific attestations**. Never supply a transaction signature, a reusable authorization, wallet credentials or a raw transaction.

- For Base Sepolia use `execution-release` and include `executionProfile` in the record. For other networks retain the original `release` domain without that field. The reviewer signs the record in a file with exactly `record` and `proof`. The record fields are `scope`, `chainId`, `validFrom`, `expiresAt`, `actions` (array), `defaultAccount`, `checkpoint` (height, blockHash, stateRoot), `testAcceptance`, `sellerDigest` and `authority`. Time values are Unix seconds. The checkpoint must be finalized on both readers. The reviewer must verify the actual deployment independently. The seller digest covers the trusted seller object or JSON null.
- On Sepolia, `testAcceptance` is null. On Mainnet it contains `chainId` 84532, `acceptedAt` no later than the new release, `evidenceSha256` for the completed public test report, `releaseScope` of the new target and `proof`. The separate test reviewer signs the first four fields as `test-acceptance`. This is an attestation, not automatic inspection of that report. Independently check the original report, Mainnet budget, addresses, fee policy, actual governance acceptance and the two seven-day locks before admitting a Mainnet route.
- The spending authority uses `execution-approve` on Base Sepolia and the original `approve` domain elsewhere. It signs exactly `approved` true, `planRef`, `expiresAt` and `releaseDigest` (digest of the record). The approval file contains the first three fields and `consentProof`. The client recomputes the fourth signed field. Only the registered spending authority may attest. One exact public step is consumed per invocation. An ordered group of local notes cannot authorize money movement.

On Base Sepolia the complete domain strings are `Ravenport/v36/execution-release` and `Ravenport/v36/execution-approve`, respectively. The reader profile, an old decision, an appointment or a terminal name cannot authenticate the new authority. Verify control, recovery and revocation out of band. Where independent control is required, the spending party must not be able to replace the reviewer. A controlled TEST must never be cited as satisfying such a requirement. No signature is created by the review command.

See `admission.py` for executable checks and `tests/test_join_public.py` for fictional shapes. The latter substitutes proof checking and submission for software testing. Its values cannot authorize a live operation.

## Review and delivery

Prepare the following Bash array only from operator-selected values. The route reviewer and spending authority must have completed their respective checks before their decisions are used. Neither planning command below sends a transaction. `--prepare-ows` checks the selected wallet and records a plan locally. Only the later `execute --send-on` step can submit a transaction and spend funds.

```bash
selection=(--ows-cli "$OWS" --ows-home "$OWS_HOME" --wallet-name "$NAME"
           --release "$RELEASE" --reviewer "$REVIEWER")
# For a controlled TEST, set OTHER_CONFIG and uncomment the next line.
# selection+=(--test-peer "$OTHER_CONFIG")
# The --test-reviewer option is required only for separately admitted Mainnet.
# Do not use it on Base Sepolia.
ravenport --config "$CONFIG" plan "$ACTION" --preview-only < "$INTENT"
ravenport --config "$CONFIG" plan "$ACTION" --prepare-ows "${selection[@]}" < "$INTENT"
```

An intent comes from an authenticated agreement, the original listing bytes, current public state and a reviewed budget. Each prepared transaction needs `requestId`, `expiresAt` within the next hour, `maxFeeWei`, `l1MaxWei`, `operatorMaxWei` and positive `exitReserveWei`. Use the exact business fields for the action. For example a withdrawal adds `token` and `expectedCredit` for the full public credit. Never supply calldata. Review the business projection in `planning.prepare` and the independent decoding in `release_guard.review_plan`. Do not give the wallet any value that was supplied only by a listing.

Show the human the chain, selected index, signer, counterparty, agent IDs, order ID, action, request and plan references, destination, calldata, assets, amounts, bond, acceptance criteria, deadlines, extensions, exit terms and every cost. Verify the gas payer and positive exit reserve separately. The L2 limit is gas limit times price cap. The L1 upper bound and operator fee are checked at a common block on both readers using the Base fee oracle before sending. Their approved maxima are software guards, not hard caps imposed by the transaction format. Actual fees may change before inclusion. Stop on missing evidence. A revocation cannot reverse payment.

- Before selected-seller funding or assignment, the seller can use `status --agent-id ID --check-account` with its own selection. The reviewed `trustedSeller` and matching `sellerProof` must include the capability result, agreement ID, bondToken, bondRequired, setupMaxWei, acceptMaxWei, clearMaxWei and exitReserveWei. Include any token-approval cost. Use a fresh review within ten minutes. A capability report alone does not express the seller's consent. Confirm the agreement independently.
- For an unassigned bounty, explicitly approve prefunding, limits and exit terms. Keep the seller unset, recover the real order number from the creation event and register before assignment. Never fund a replacement order to repair a failed registration.
- Approve any exact token bond before delegation. Use `delegate`, one seller self-call `accept` that binds identity and posts the bond, then `clearDelegate`. Check code and nonce after each. A type-4 authorization uses outer nonce plus one. The authorization itself does not expire when local approval expires. Verify the original delegation provenance before approving removal. Removal applies to the account, not just one order. A changed identity URI requiring atomic replacement and publication is unsupported. Do not split that operation.

After the exact step is approved under the applicable mandate, use the same authenticated inputs. Recheck the plan immediately before execution. The following `execute --send-on base-sepolia` command can spend funds. The following `status` command only reconciles the original request. Covered controlled TEST steps need no separate manual confirmation. Preserve any ordinary wallet or Mainnet confirmation requirements.

```bash
ravenport --config "$CONFIG" execute "$REF" --approval "$APPROVAL" --send-on base-sepolia "${selection[@]}"
ravenport --config "$CONFIG" status --request "$REQUEST_ID" --wallet-name "$NAME"
```

The client reserves the business intent and nonce, including the authorization nonce. The verified transaction hash is committed in both local databases before the only remote write. A saved hash does not establish delivery. Do not move, reset or share the journal or wallet home. If either database is missing or inconsistent, stop. An unknown outcome permits readback only. Keep the original hash, including after a lost acknowledgement. Missing history can require independent manual reconciliation.

Check both receipts, finality, exact fee components, event sources, credit and balances. Check `needsClear` and `needsAllowanceClear` separately. A pending token allowance may support a planned action. Any remaining approval or delegation at exit requires separate reviewed cleanup. A successful transaction can leave a burn pending. A buyer decides whether to accept delivered work. No technical receipt grants that decision.

## Isolated software exercise

Regular pytest runs use controlled inputs. A separate opt-in integration exercise requires the reviewed binary, a disposable temporary parent and an isolated host. It creates a temporary encrypted test wallet and a loopback receiver, signs only fixed valueless software cases on chain ID 31337, drops a response, checks the original hash and removes the temporary directory. It never runs a contract or attests to a public order. Use only after explicit permission for this exercise.

```sh
python -IB tests/test_ows_loopback.py --software-only --ows "$OWS" --temp-parent "$EMPTY_TEST_PARENT" --package "$(pwd -P)/src"
```

### Direct buyer and seller checks on Base Sepolia

Before delegating, include the independently agreed buyer ID and the full listing kind, URI and digest when available. If any part of the listing reference is provided, all three must match the registration. Do not approve a preview that names an unexpected buyer, seller or listing. The client binds the observed buyer owner to this plan for delegation and acceptance. It rechecks that owner at the common decision block. This comparison cannot establish continuous ownership before the plan. A changed holder, listing commitment, assigned seller, bond or fee tier requires a new review. Removal of an existing delegation remains a separately authorized cleanup step.

The secondary reader budgets calls across the process. Do not run other clients on the same address space to work around limits. The history prefix can be reviewed again as evidence, but the inspection pin and old signatures confer no rights. Do not send anything unless all required checks fit the original validity windows. No acceptance timing on a live market has been established for this candidate.
