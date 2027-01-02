# Ravenport Skill and CLI licensing

Copyright (c) 2027 Ravenport contributors

| Material in this distribution | Terms |
| --- | --- |
| All Ravenport-owned software, including the existing market, order, indexer and earlier client code carried into this package, plus adapters, scripts, tools, software tests and machine-readable program data | [MIT](LICENSES/MIT.txt) |
| All Ravenport-owned documentation, including the Skill guide, README, audit, execution and build guides | [CC0 1.0 Universal](LICENSES/CC0-1.0.txt) |
| Third-party material, quotations and dependencies | Their respective terms and notices |

The distribution contains both code and documentation. Its SPDX expression is `MIT AND CC0-1.0`. The table identifies which terms apply to each part. Include the MIT copyright and permission notices with copies or substantial portions of the software. Existing grants remain in effect. Neither this inventory nor the documentation dedication changes the terms of third-party works or separately distributed protocols, contracts and tools.

## Components

- `src/ravenport/market`, `port` and `indexer` implement discovery, v36 previews and evidence checks. `legacy` retains historical read functions. The installed command is `ravenport`.
- `cli.py`, `common.py`, `contract.py`, `planning.py` and `journal.py` handle commands, plans, local records and recovery. `public_receipt.py` compares independent observations.
- `profiles.py`, `probe.py`, `wallet.py`, `release_guard.py` `admission.py` and `ows_live.py` support the optional wallet interface. `ows_bridge.py` is an in-memory test model. The OWS implementation and binary are separate.
- `tools/generate.py` produces the packaged Skill and command reference. The source package also includes tests and fictional examples.

- `paired.py`, `read_budget.py` and `history.py` implement the opt-in read profile, shared process budget and independently reviewed log coverage.
- The source-only `audit/limited` subtree contains a non-executing review of a separate two-step adapter. The code, including software listings inside Markdown, is MIT. Explanatory prose is CC0. It contains no operational grant or active host and is excluded from the wheel.

## External software and evidence

The Python runtime, packages in `requirements.lock` and tools in `tools.lock` are distributed separately. Consult the licenses and notices in the exact distributions selected for your platform. The version and hash lists identify dependencies. They do not replace those notices.

OWS, NESP, the registry, Safe and network providers are independent dependencies or integration targets. No rights to their names, services or externally supplied content are granted here. The Ravenport wheel includes neither a wallet binary nor the contract deployment toolchain. The names of public interfaces identify interoperability targets. Keep any applicable upstream notices with separately distributed copies. The licensing of this package grants no authority over accounts, user content, private data or transactions.
