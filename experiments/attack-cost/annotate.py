#!/usr/bin/env python3
"""Checks threats.json and wallets.json against the measurements and fills their `measured` fields.

For every threat and wallet claim it checks the verdict value, that each cost scenario exists in
cost-table.json, that each cited test function exists, and that every gas figure of five or more
digits in `observed` is a measured l2Gas of a cited scenario or a sum or difference of up to three
of them. Then it writes each item's `measured` costs from cost-table.json. Exits non-zero on a
failed check.
"""

import itertools
import json
import re
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent.parent
VERDICTS = {"VERIFIED", "NOT VERIFIED", "INCONCLUSIVE"}


def cited_tests(test_field):
    for part in test_field.split(";"):
        path, _, names = part.strip().partition(":")
        for name in names.split(","):
            yield path.strip(), name.strip()


def gas_figures_ok(text, gases):
    allowed = set(gases)
    for r in (2, 3):
        for combo in itertools.combinations(gases, r):
            for signs in itertools.product((1, -1), repeat=r - 1):
                allowed.add(abs(combo[0] + sum(s * g for s, g in zip(signs, combo[1:]))))
    return [int(n) for n in re.findall(r"\b\d{5,}\b", text) if int(n) not in allowed]


def annotate(item, scenarios, errors):
    where = item["id"]
    if item["verdict"] not in VERDICTS:
        errors.append(f"{where}: verdict {item['verdict']!r}")
    test = item["evidence"].get("test")
    if test:
        for path, name in cited_tests(test):
            if f"function {name}(" not in (ROOT / path).read_text():
                errors.append(f"{where}: {path} has no {name}")
    measured, gases = [], []
    for sid in item["costScenarios"]:
        if sid not in scenarios:
            errors.append(f"{where}: no scenario {sid}")
            continue
        s = scenarios[sid]
        gases += [step["l2Gas"] for step in s["steps"]]
        non_gas = {k: round(v, 6) for k, v in s["nonGas"].items() if k != "raw" and v}
        measured.append({
            "scenario": sid,
            "byPayer": {p: {"txs": v["txs"], "failedTxs": v["failedTxs"], "l2Gas": v["l2Gas"],
                            "feeUsd": round(v["feeUsd"], 6)} for p, v in s["byPayer"].items()},
            "nonGas": non_gas,
        })
    bad = gas_figures_ok(item.get("observed", ""), gases)
    if bad:
        errors.append(f"{where}: observed figures {bad} not found in the measurements")
    item["measured"] = measured


def main():
    table = json.loads((HERE / "cost-table.json").read_text())
    scenarios = {s["scenario"]: s for s in table["scenarios"]}
    errors = []
    for name, key in (("threats.json", "threats"), ("wallets.json", "claims")):
        path = HERE / name
        doc = json.loads(path.read_text())
        doc["pricingInputs"] = table["inputs"]
        for item in doc[key]:
            annotate(item, scenarios, errors)
        path.write_text(json.dumps(doc, indent=1, ensure_ascii=False) + "\n")
        for item in doc[key]:
            print(f"{name:13} {item['id']:40} {item['verdict']}")
    if errors:
        print("\n".join(errors), file=sys.stderr)
        sys.exit(1)


if __name__ == "__main__":
    main()
