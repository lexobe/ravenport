# Pilot harness contract

How the pilot runner starts and drives the two parties. This file fixes only what the Ravenport spec
leaves to the deployment: process layout, ports, the transport binding, and the control calls the
runner uses to play each scenario. Everything about protocol behaviour comes from SPEC.md and specs/.

## Processes

- `seller/` serves two roles: `seller` (has agent 1, owns a service listing) and `bidder` (no agent,
  bids on the buyer's demand). `buyer/` serves the role `buyer` (has agent 0, owns a demand listing).
- Start: from `experiments/a2a-pilot/`, `.venv/bin/python -m seller --env ENV --role seller|bidder`
  or `.venv/bin/python -m buyer --env ENV --role buyer`. The process serves on
  `parties[role].port` and runs until killed.
- `ENV` is the JSON that `harness/setup.py` writes: `rpcUrl`, `chainId`, `contracts.{ravenport, nesp,
  identityRegistry}`, `nespAbi` (path of the NESPCore artifact; its `abi` key is the only NESP
  interface you get), and `parties.{seller,bidder,buyer}.{port, baseUrl, ownerKey, walletKey, agentId}`.
  `ownerKey` signs for the agent (it owns the 8004 NFT); `walletKey` is the NESP party.
  Addresses in ENV are EIP-55 checksummed. `agentId` is a decimal string, or null for `bidder`.
- The 8004 stand-in at `identityRegistry` is an ERC-721 with `tokenURI(uint256)` (the agentURI),
  `ownerOf(uint256)`, `getAgentWallet(uint256) returns (address)`. setup registered each agent with
  agentURI `{baseUrl}/registration.json` and agentWallet = the party's wallet.
- NESP order states (`getOrder(...).state`): 0 Initialized, 1 Executing, 2 Reviewing, 3 Disputing,
  4 Settled, 5 Forfeited, 6 Cancelled. NESP `9fadae7` replaces a 0 time window with its default
  (dueSec 86400, revSec 86400, disSec 604800).

## Transport

- All HTTP goes through `transport.py` (`request` and `serve`), so the runner can log and measure it.
  Pass `sender=<your role>`. Chain JSON-RPC to anvil does not go through it.
- A2A binding: A2A 0.3.0 JSON-RPC 2.0 over HTTP POST, method `message/send`, `params.message` is
  an A2A Message. The endpoint is the `url` in the agent card the registration file points to.
- A reply travels only in the JSON-RPC `result` of the request it answers (a Message). A party never
  pushes a message to a counterparty that has no A2A endpoint. When there is nothing to answer, the
  result is a Message with no Ravenport DataPart.
- Each party answers at once from its configured policy; nothing waits for a human.

## Fixed listings

- seller publishes one service in `services`: price `"1000000000000000"`, settlement with token
  `0x0000000000000000000000000000000000000000` (ETH), dueSec 3600, revSec 3600, disSec 600.
- buyer publishes one demand in `demands`: price (budget) `"3000000000000000"`, same settlement
  values, `expiresAt` one day after start.
- In `registrations[]` of registration files and listing documents, write `agentRegistry` with the
  registry address EIP-55 checksummed, as 8004 tooling does (exercises SPEC §2.1).

## Control calls

`POST {baseUrl}/control/<op>` with a JSON body; the answer is JSON with `"ok": true|false` and, when
false, `"error"`. Amounts are decimal strings, offer ids are 0x hex. `GET {baseUrl}/control/state`
returns the party's whole record: offers sent and received with their state, deals, orders with every
self-check result and reason, and a decision log (one entry per message received or acted on, with
the reason when a message is treated as not received).

seller (role seller):

| op | body | does |
|---|---|---|
| `policy` | `{"minPrice", "counterPrice"?, "counterExpiresIn"?}` | Offers at or above `minPrice` are accepted; below it, counter at `counterPrice` (if given) or decline. Default `minPrice` = listing price, counter at listing price, `counterExpiresIn` 60. |
| `check` | `{"orderId"}` | Run the pre-accept self-checks; call `acceptOrder` if they pass. Returns `{"accepted", "reasons"}`. On receiving `ravenport.placed` the seller does this by itself. |
| `scan` | `{}` | Find orders placed for this party's wallet that it has not judged yet (from chain events), run `check` on each. Returns `{"orders": [{"orderId", "accepted", "reasons"}]}`. |
| `deliver` | `{"orderId"}` | `markReady` on NESP. |
| `dispute` | `{"orderId"}` | `raiseDispute` on NESP. |
| `withdraw` | `{"token"}` | `withdraw` on NESP. Returns `{"amount"}`. |

bidder (role bidder) has `check`, `scan`, `deliver`, `dispute`, `withdraw` as above, plus:

| op | body | does |
|---|---|---|
| `bid` | `{"agent": {"agentRegistry", "agentId"}, "price", "expiresIn"}` | Discover the agent's demand listing, verify it, send a `ravenport.offer`, return `{"offer", "reply"}` (`reply` is the Ravenport message in the answer, or null). A valid accept makes a deal. |

buyer (role buyer):

| op | body | does |
|---|---|---|
| `policy` | `{"maxPrice"}` | Bids on the demand at or below `maxPrice` are accepted, others declined. Default: the budget. |
| `offer` | `{"agent", "price", "expiresIn", "send"?: true}` | Discover the agent's service listing, verify it, build a signed `ravenport.offer`. With `send` true, deliver it and return `{"offer", "reply"}`; a valid accept makes a deal, a valid counter-offer is stored as received. With `send` false, return `{"offer", "envelope", "endpoint"}` (the JSON-RPC body it would POST, and where) without sending. `expiresIn` may be negative. |
| `accept` | `{"offerId", "force"?: false}` | Accept a received offer; return `{"accept", "reply"}`. `force` sends it even if this party judges the offer no longer acceptable (to test the receiver). |
| `decline` | `{"offerId", "reason"?}` | Decline a received offer. |
| `place` | `{"offerId", "amount"?, "withClientAgent"?, "force"?: false}` | `placeOrder` for the deal made on that offer, then send `ravenport.placed` if the seller has an endpoint. `amount` defaults to the deal price; `withClientAgent` defaults to the deal's `clientAgent` being non-null. `force` places even without a deal for that offer, using the seller `auth` the offer carried (to test the seller). Returns `{"orderId", "txHash", "placed", "reply"}`. |
| `approve` | `{"orderId"}` | `approveReceipt` on NESP. |
| `dispute` | `{"orderId"}` | `raiseDispute` on NESP. |
| `forfeit` | `{"orderId"}` | `timeoutForfeit` on NESP. |
| `withdraw` | `{"token"}` | `withdraw` on NESP. Returns `{"amount"}`. |

## Spec questions

Each party keeps `ambiguities.json` in its own folder: a JSON list of
`{"id", "spec", "question", "choice", "alternatives", "couldDiffer", "where"}`, one entry per point
where the spec alone did not decide what the party should do. `spec` is the section (for example
`SPEC §6.3` or `negotiation §5`), `couldDiffer` is `likely`, `possible` or `unlikely`, and `where` is
the file and function that encodes the choice.
