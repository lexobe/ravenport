# Experiment: can a pure SQL mirror build the fact graph?

SPEC §7.5 says a public mirror such as Dune "用纯 SQL 即可实现，无须调用外部服务". This experiment tests that claim. It builds the §7.1–§7.3 fact graph in DuckDB SQL from a raw log table, then compares the result row by row with an independent Python indexer. Verdicts are in [results.json](results.json).

## Run

```sh
script/build-nesp.sh <nesp-checkout> 9fadae7          # writes the gitignored .nesp/
pip install -r experiments/sql-mirror/requirements.txt
NESP_REPO=<nesp-checkout> python experiments/sql-mirror/market.py   # local anvil only
python experiments/sql-mirror/run.py                  # writes results.json
```

`market.py` builds the contracts, starts anvil, runs the market, and writes `out/logs.json` (raw `eth_getLogs`), `out/config.json`, and `out/expected.json` (the graph the script meant to produce). `out/` is gitignored, because the logs carry NESP's topic hashes. NESP's ABI is read at runtime from `.nesp/`, and the NESP decoding SQL is generated from it into `out/nesp_events.sql`.

## What runs

| File | Role |
|---|---|
| `market.py` | Deploys NESPCore ×2, the Ravenport proxy behind a 7-day timelock, mock 8004 registries, an ERC-1271 wallet, a batch wallet, and an unofficial proxy. Then it runs the scenarios below. |
| `contracts/MarketHelpers.sol` | `Batch` (several calls in one transaction) and `ForgingRavenport` (a malicious implementation that can call anything and emit any log from the proxy). |
| `load.sql` | Shapes `eth_getLogs` JSON into a table shaped like Dune's `logs`. This step does no decoding. |
| `decode.sql`, `mirror.sql` | All ABI decoding, the edge rule, implementation tags, bindings, nodes, owner changes, and lifecycle facts. |
| `reference.py` | The independent indexer. It is imperative Python with eth_abi, reads the raw JSON, and shares no code with the SQL. |
| `run.py` | Runs both, compares them, checks both against `expected.json`, runs 9 mutations of the SQL, and writes `results.json`. |

The scenarios cover these cases:
- both listing kinds;
- empty and filled slots, including agentId 0, agentId 2^255+7, and a forged empty slot that carries an agentId and an owner;
- two registries;
- ERC-1271 owners;
- one agent that changes hands twice between orders;
- `revokeAuth`;
- two orders in one transaction;
- direct NESP orders, a third party's `createOrderFor`, and an unofficial proxy;
- every §7.2 event: client and third-party deposits, extensions, disputes by either side, settlement by client, by timeout and by negotiation, forfeit, and cancel by either side;
- an upgrade to V2 that rebinds to a second NESP, where orderIds restart at 1;
- an upgrade to the forging implementation, with forgeries F1–F7, then a downgrade back to V2.

## Result

SQL and reference agree on all 9 output tables (248 lifecycle rows, 15 edges, 22 bindings), and both match the market's intent. Every mutation of the SQL is caught. The mutations drop the creator, same-tx or emitter condition, join lifecycle facts on orderId alone, tag from the first upgrade, decide slot emptiness by agentId, truncate uint256, assume a canonical string offset, or decode leniently.

| Part | Verdict |
|---|---|
| Fact graph: nodes, edges, bindings | VERIFIED |
| Lifecycle facts (§7.2) | VERIFIED |
| Edge rule (§7.3) | VERIFIED |
| Owner-change detection | VERIFIED |
| Per-implementation tagging (§7.3) | VERIFIED, if the logs start at the proxy's deployment block |
| Strict ABI decoding of malformed logs | VERIFIED as expressible. SPEC does not require it. |
| Listing check (§7.3) | NOT VERIFIED. It needs off-chain document bytes. |
| Finality (§7.4) | INCONCLUSIVE. The SQL inherits its platform's ingestion. |

The SQL ran on DuckDB only. It was not run on Dune.

**Divergence found.** The first SQL decoded leniently. On four forged OrderPlaced logs (F7: a dirty address word, a uint8 above 255, dirty string padding, a string pointer into the head), each beside a real NESP order, it produced four edges that eth_abi rejects. Both readings are defensible, and SPEC §7.4 requires identical graphs without fixing a decoding rule. The SQL is now strict. The `lenient_abi_decoding` mutation reproduces the divergence in 50 rows.

**Finding.** Forgery F6 emits two OrderPlaced for one NESP order in one transaction. Both satisfy the §7.3 rule, so both implementations output two edges with the same `(chainId, nesp, orderId)`.

## SQL features and Dune equivalents

The Dune column comes from docs.dune.com, read 2026-12-08. None of it was executed on Dune.

| Need | DuckDB, as used | DuneSQL |
|---|---|---|
| Bytes | 0x-hex `VARCHAR`, `substr` | native `varbinary`, `varbinary_substring` (alias `bytearray_substring`) |
| uint256 | `UHUGEINT` below 2^128. Above it, a `BIGNUM` sum over a `WITH RECURSIVE` table of powers of two, because `BIGNUM` multiplication falls back to `DOUBLE`. | native `UINT256` via `varbinary_to_uint256`, which throws on input longer than 32 bytes |
| Offsets, small ints | hex cast `('0x'||s)::UBIGINT` | `varbinary_to_bigint` |
| UTF-8 text | `try(decode(unhex(x)))`, NULL if invalid | `from_utf8` replaces invalid bytes with U+FFFD. Matching the NULL needs an extra round-trip check. |
| Implementation tag | `last_value(x IGNORE NULLS) OVER (…)` | `last_value(x) IGNORE NULLS OVER (…)` (documented) |
| Owner change | `lag() OVER` | `lag` (documented) |
| Edge rule, lifecycle join | correlated `EXISTS` | not in Dune's docs (Trino has it), or rewrite as a semi-join |
| Helpers | `CREATE MACRO` | none. Inline the expressions or use query views. |
| Reader configuration | `params`, `cfg_proxies` tables | `{{parameter}}` or a `VALUES` CTE |
| Topic hashes | constants. NESP's are generated at runtime. | constants, or `keccak(varbinary)` |
| Block time | `blockTimestamp` from anvil's `eth_getLogs` | `logs.block_time` |
