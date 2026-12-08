# Pilot harness contract (two-step flow)

How the pilot runner starts and drives the two parties. This file fixes only what the Ravenport spec
leaves to the deployment: process layout, ports, keys, the transport binding, the CLI, and the control
calls the runner uses to play each scenario. Everything about protocol behaviour comes from the spec:
SPEC.md §2.2, §4 and §6, specs/spec-negotiation.md, and the sections those passages point to.

## Processes

- `seller/` serves two roles: `seller` (agent 1, whose 8004 NFT is owned by a separate owner key; owns
  three service listings) and `bidder` (no agent; bids on the buyer's demand). `buyer/` serves the
  role `buyer` (agent 0, owned by the buyer wallet itself; owns one demand listing).
- Start, from `experiments/a2a-pilot/`: `PY -m seller --env ENV --role seller|bidder` or
  `PY -m buyer --env ENV --role buyer`, where `PY` is the Python in `ENV.cli.argv[0]`. The process
  serves on `parties[role].port` and runs until killed. The runner may kill it at any moment and start
  it again with the same arguments.
- `ENV` is the JSON that `harness/setup.py` writes:
  - `rpcUrl`, `chainId`, `startTime`;
  - `contracts.{ravenport, nesp, identityRegistry, token}` (`token` is an ERC-20 with 18 decimals);
  - `nespArtifact`: the path of the NESPCore build artifact. Its `abi` key is the only NESP interface
    beyond SPEC §9. Any NESP function or event outside SPEC §9 that you call or decode (for example
    `cancelOrder`) MUST be looked up by name in that ABI at run time. Never write its signature,
    selector or topic into your code: it is not public and must not enter git;
  - `cli.argv` and `cli.cwd`: run the Ravenport CLI as `cli.argv + [subcommand ...]` in `cli.cwd`;
  - `parties.{seller,bidder,buyer}.{port, baseUrl, ownerKey, walletKey, agentId, stateDir}`. `ownerKey`
    owns the agent's 8004 NFT (null for `bidder`); `walletKey` is the party's NESP wallet. For `buyer`
    the two keys are the same. `agentId` is a decimal string, or null for `bidder`;
  - `stranger.key`: the runner's own account, never given to a party.
  Addresses in ENV are EIP-55 checksummed.
- Keep everything you need to survive a restart under `stateDir`, and give the CLI a directory under it
  (`--state-dir`). The runner deletes nothing there between a kill and a restart.
- The 8004 stand-in at `identityRegistry` is an ERC-721 with `tokenURI(uint256)` (the agentURI),
  `ownerOf(uint256)` and `getAgentWallet(uint256) returns (address)`. Setup registered each agent with
  agentURI `{baseUrl}/registration.json` and agentWallet = the party's wallet. Agents are numbered from 0.

## What each party publishes

Each party with an agent serves, on its own port, its 8004 registration file at `/registration.json`
(SPEC §3), an A2A Agent Card (A2A 0.3.0) whose `url` is its `message/send` endpoint, and its listing
documents (SPEC §4.1) at `/listings/<name>.json`, each entered in the registration file and signed as
SPEC §3 requires. Paths other than these are yours to choose; the counterparty finds them through the
registration file.

Fixed listings (prices are decimal strings in the token's smallest unit):

| party | name | kind | price | token | dueSec | revSec | disSec |
|---|---|---|---|---|---|---|---|
| seller | `svc-eth` | service | `1000000000000000` | ETH | 3600 | 3600 | 600 |
| seller | `svc-erc20` | service | `5000000000000000000` | `contracts.token` | 0 | 0 | 0 |
| seller | `svc-erc20-timed` | service | `5000000000000000000` | `contracts.token` | 7200 | 7200 | 1200 |
| seller | `svc-long` | service | `1000000000000000` | ETH | 140737488355328 | 140737488355328 | 140737488355328 |
| buyer | `demand-eth` | demand | `3000000000000000` (budget) | ETH | 3600 | 3600 | 600 |

`demand-eth` has `expiresAt` one day after `ENV.startTime`. All listings settle on `contracts.nesp`.
`svc-erc20` keeps its 0 windows on purpose: SPEC §4.1 allows them in a listing, but a seller here
accepts only terms that match a listing, and negotiation §3.2 requires terms windows greater than 0,
so no deal can be made on it.
`svc-erc20-timed` is the ERC-20 listing a deal can be made on.
Write `registrations[].agentRegistry` in registration files and listing documents with the registry
address EIP-55 checksummed, as 8004 tooling does.

## Transport

- All HTTP goes through `transport.py` (`request` and `serve`), so the runner can log and measure it.
  Pass `sender=<your role>`. Chain JSON-RPC does not go through it.
- A2A binding: A2A 0.3.0 JSON-RPC 2.0 over HTTP POST, method `message/send`, `params.message` an A2A
  Message. A party without an agent has no endpoint.
- A reply travels only in the JSON-RPC `result` of the request it answers (a Message). When there is
  nothing to answer, the result is a Message with no Ravenport DataPart.
- Each party answers at once from its configured policy; nothing waits for a human. A seller accepts a
  valid offer whose terms match one of its listings at or above `minPrice`; the order self-checks of
  SPEC §6.3 run on the order, before bind and accept, not at negotiation.

## Chain actions

- Every chain action of the two-step flow goes through the Ravenport CLI, run with `transport.cli`
  (`sender=<your role>`): `client create`, `client register`, `owner sign-binding`, `contractor bind`,
  `contractor accept`, `status`, `resume`. Its help is `cli.argv + ["--help"]` and each subcommand's
  `--help`; its exit codes are in the top-level help. Pass keys only through environment variables.
- Reads (`getOrder`, `registration`, logs, `ownerOf`, `tokenURI`, balances) and any NESP call the CLI
  does not offer (such as `cancelOrder`) are your own JSON-RPC code against `rpcUrl`.
- Crash points. Where a control call below takes `crash`, its value is a CLI fault point such as
  `after-send:create` or `after-send:bind`. Run every CLI command with `RAVENPORT_FAULT=<crash>` in its
  environment until one exits with code 86 (the CLI's simulated crash at that point). Then exit your own
  process at once with `os._exit(86)`, writing nothing more, as if the machine had died there.

## Control calls

`POST {baseUrl}/control/<op>` with a JSON body; the answer is JSON with `"ok": true|false` and, when
false, `"error"`. Amounts and order ids are decimal strings, message ids are 0x hex. An op that sends a
Ravenport message returns it, and returns as `reply` the Ravenport message found in the answer (or
null). `agent` in a body is `{"agentRegistry", "agentId"}` in the form of negotiation §3.1.

### Both parties

| op | body | does |
|---|---|---|
| `state` (GET) | | The party's record, see below. |
| `digest` | `{"offer"}` or `{"decline", "replyType"}` | The EIP-712 digest your code computes for the `RavenportDeal` of that offer object, or for the `RavenportDecline` of that decline object with the given `replyType` (0 declines an offer, 1 an accept; the message does not carry it). Returns `{"digest"}`. Used only to cross-check the two implementations. |
| `resume` | `{}` | After a restart: finish whatever your persisted state and the chain say is unfinished (CLI `resume` included). Returns `{"done": [...]}`, one entry per thing finished or found finished. |
| `accept` | `{"offerId", "force"?: false}` | Accept a received offer. Returns `{"accept", "reply", "deal"}`; `deal` is your conclusion whether it became a deal. `force` sends the accept even if you judge the offer no longer acceptable (to test the receiver). |
| `decline` | `{"offerId", "reason"?}` | Decline a received offer. Returns `{"decline", "reply"}`. |

### seller (role seller) and bidder (role bidder)

| op | body | does |
|---|---|---|
| `policy` | `{"minPrice"?, "onLow"?, "counterExpiresIn"?, "crash"?}` | How to answer offers: at or above `minPrice` (default: the listing's price) accept; below it, `onLow` `"counter"` (the default: counter at the listing price, expiring in `counterExpiresIn` seconds, default 60) or `"decline"`. `crash` applies to the next order you process (see Crash points), then clears. Not persisted across a restart. |
| `bid` | `{"agent", "price", "expiresIn", "withAgent"?: true}` | Discover that agent's demand listing, verify it, send a `ravenport.offer` on it. `withAgent` false (always false for `bidder`) bids without your agent. Returns `{"offer", "reply", "deal"}`. |
| `check` | `{"orderId"}` | Run your pre-bind and pre-accept checks on that order; if they pass, bind (when your side of the deal has an agent) and accept. Returns `{"accepted", "reasons", "offerId"}`. On receiving `ravenport.registered` you do this by yourself. |
| `scan` | `{}` | Find orders naming your wallet as contractor that you have not judged yet, from chain events; `check` each. Returns `{"orders": [{"orderId", "accepted", "reasons"}]}`. |

### buyer (role buyer)

| op | body | does |
|---|---|---|
| `policy` | `{"maxPrice"?, "counterPrice"?}` | Bids on your demand at or below `maxPrice` (default: the budget) are accepted; above it, counter at `counterPrice` if given, else decline. |
| `offer` | `{"agent", "listingUri", "price", "expiresIn", "withAgent"?: true, "send"?: true}` | Discover that agent's service listing at `listingUri`, verify it, build a signed `ravenport.offer`. `withAgent` false offers without your agent. With `send` true, deliver it and return `{"offer", "reply", "deal"}`; a valid counter-offer in the reply is stored as received. With `send` false, return `{"offer", "envelope", "endpoint"}` (the JSON-RPC body you would POST, and where) without sending. |
| `place` | `{"offerId", "notify"?: true, "force"?: false, "amount"?, "listing"?, "dueSec"?, "revSec"?, "disSec"?, "crash"?}` | For the deal made on that offer: create the order on NESP, register it on Ravenport, then (with `notify`) send `ravenport.registered` if the seller has an endpoint. `amount` is the escrow to deposit at creation (default: the price). `force` places even when you would refuse to (for example a second order for one deal). `listing` (`{"kind", "uri", "contentHash"}`) registers that ListingRef instead of the deal's, and `dueSec`/`revSec`/`disSec` create with those windows instead of the deal's: both only to test the seller. Returns `{"orderId", "notified", "reply"}`. |
| `notify` | `{"orderId"}` | Send `ravenport.registered` for an order you registered. Returns `{"notified", "reply"}`. |
| `cancel` | `{"orderId"}` | Cancel the order on NESP from your wallet. Returns `{"txHash", "state"}`. |

### The state record

`GET {baseUrl}/control/state` returns at least:

```json
{
  "role": "seller",
  "offers": [{"id": "0x…", "sentByMe": true, "state": "valid|deal|declined|expired", "listingUri": "…", "price": "…", "replyTo": "0x…|null"}],
  "orders": [{"orderId": "7", "offerId": "0x…", "status": "…", "reasons": ["…"]}],
  "log": [{"t": 1700000000.0, "event": "…", "id": "0x…", "detail": "…"}]
}
```

`offers` lists every offer you sent or received and did not treat as not received; `state` follows the
table in negotiation §2 (superseded counts as `expired`). `log` has one entry per message received or
acted on, with the reason whenever you treat a message as not received or refuse an order.

## Spec questions

Each party keeps `ambiguities.json` in its own folder: a JSON list of
`{"id", "spec", "question", "choice", "alternatives", "couldDiffer", "where"}`, one entry per point
where the spec let the party choose. `spec` is the section (for example `SPEC §6.3` or
`negotiation §5`) and quotes the text that left the choice open, `couldDiffer` is `likely`, `possible`
or `unlikely`, and `where` is the file and function that encodes the choice. When a later spec commit
settles an entry, keep it and add `"resolvedBy": "<commit>"` with the choice the code now makes.
