<!-- Follows SPEC.md §7, §8, §9, §10 and specs/spec-contract.md §9 @ c162e25. The rules live there; change them in the spec. -->
# Fact-graph indexer and SQL mirror

This directory holds the reference indexer that SPEC §7.5 requires and a pure-SQL mirror of it. Both read raw logs and compute the SPEC §7 fact graph. A market generator produces the logs on a local anvil, and `run.py` compares the two implementations.

The rules are in SPEC §7.3 and §7.4. Both implementations read the reader's SPEC §8 list from `config.json`: each official proxy with its deployment transaction and the NESP deployments and official timelocks listed for it. SPEC §10 item 15 leaves duplicate events from a malicious implementation open, so both implementations take the rule as a parameter: `reject_all` or `keep_first`.

## Run the comparison

You need Foundry (`forge`, `anvil`), Python 3.14, and a NESP checkout. Run the commands from the repository root.

1. Build NESPCore into the git-ignored `.nesp/`.
   `script/build-nesp.sh <nesp-checkout> 9a3fd0406b0d03ea94f9bfb0954b64b31dec80c0`
2. Install the pinned packages.
   `pip install -r indexer/requirements.txt`
3. Generate both datasets. Each run starts its own anvil and writes `indexer/out/<dataset>/`.
   `python indexer/market.py honest`
   `python indexer/market.py adversarial`
4. Compare. The script writes `indexer/results.json` and exits 0 when every check passes.
   `python indexer/run.py`

To index one dataset with one implementation, run `python indexer/reference.py indexer/out/adversarial keep_first <outdir>`. The SQL mirror takes the same arguments: `python indexer/mirror.py indexer/out/adversarial keep_first <outdir>`.

## Files

| File | Role |
| --- | --- |
| `schema.py` | The output tables and their canonical form: JSON lines, rows sorted. Two outputs agree when their files are byte-identical. |
| `reference.py` | The reference indexer, in Python with eth_abi. |
| `sql/load.sql`, `sql/decode.sql`, `sql/mirror.sql`, `mirror.py` | The mirror, in DuckDB SQL over a table shaped like Dune's `logs`. It shares no logic with `reference.py`. |
| `market.py`, `contracts/MarketHelpers.sol` | The market generator. It runs NESPCore and Ravenport on anvil, then installs a malicious implementation through the timelock. It records the expected verdict of every Ravenport log in `expected.json`, and the implementation slot for the SPEC §7.4 residual. |
| `run.py` | Runs both implementations on both datasets under both rules. It compares their files, checks them against `expected.json`, runs 38 SQL mutations, and runs `leakcheck.py`. |
| `leakcheck.py` | Fails when a file under `indexer/` names part of NESP's non-public interface. |
| `results.json` | Counts, the verdict of every adversarial case, and mutation results from the last run of `run.py`. |

## NESP's non-public interface stays out of git

SPEC §9 makes four NESP functions and four events public. No other part of NESP's ABI is written under `indexer/`.

- `mirror.py` generates the SQL that decodes the other SPEC §7.2 events from `.nesp/NESPCore.json` at run time. The SQL goes to `out/<dataset>/generated/`.
- `reference.py` reads the same layouts from the artifact.
- `market.py` names every other NESP call by the SPEC §7.2 event that the call must emit. It finds the function by trying each candidate in the ABI on an anvil snapshot.
- `out/` is git-ignored, because its logs and outputs carry those layouts.

## Results

`python indexer/run.py` on NESPCore 9a3fd04 and DuckDB 2.0.1 gave these results.

- The two implementations wrote byte-identical files for all 9 tables, on both datasets, under both rules.
- On the honest dataset, every table matches the generator's ground truth: 14 edges, 19 bindings, 11 listing nodes, and 65 lifecycle facts.
- On the adversarial dataset, the verdict and implementation tag of 112 Ravenport logs match the generator's expectations, and so do the 24 malformed logs. The other 2 tagged logs are the disclosed residual below.
- Each of the 38 mutations changes the output. A mutation breaks one rule in the SQL, such as dropping the client check or placing a timelock upgrade at its `CallExecuted`.

Limits:

- SPEC §7.4 discloses a residual that log readers cannot check. An implementation that is being upgraded away can emit `Upgraded` without writing the implementation slot. The adversarial market runs this case once. `results.json` lists it under `disclosed_residuals` with the tag the spec requires and the implementation in the slot. It is not counted as a pass.

- The mirror ran on DuckDB only, not on Dune.
- The listing check (SPEC §7.3) is a stub that marks every listing node `unchecked`.
- The market does not produce `AmountSettled`. Its signature type is not in the ABI artifact.
- Finality: the logs come from a local anvil with automine, so every exported block is final. SPEC §10 item 9 leaves the reference indexer's standard open.
