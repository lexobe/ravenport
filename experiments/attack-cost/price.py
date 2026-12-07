#!/usr/bin/env python3
"""Prices the raw fork measurements in raw/*.json and writes cost-table.json and cost-table.csv.

Gas fee per transaction = l2Gas * (L2 base fee at the pinned block + priority fee) + L1 data fee
(GasPriceOracle.getL1Fee at the pinned block, already in the raw files). The ETH price, the
priority fee and the APR used for the cost of locked capital are stated inputs.
"""

import argparse
import csv
import json
from collections import defaultdict
from pathlib import Path

HERE = Path(__file__).resolve().parent
WEI = 10**18


def payer(step_label):
    head, sep, _ = step_label.partition(": ")
    return head if sep else "user"


def price_scenario(raw, args):
    gas_price = raw["l2BaseFeeWei"] + args.priority_fee_wei
    steps = []
    by_payer = defaultdict(lambda: {"txs": 0, "failedTxs": 0, "l2Gas": 0, "feeWei": 0})
    for s in raw["steps"]:
        fee = s["l2Gas"] * gas_price + s["l1FeeWei"]
        steps.append({**s, "payer": payer(s["step"]), "l2FeeWei": s["l2Gas"] * gas_price, "feeWei": fee,
                      "feeUsd": fee * args.eth_usd / WEI})
        p = by_payer[payer(s["step"])]
        p["txs"] += 1
        p["failedTxs"] += 0 if s["ok"] else 1
        p["l2Gas"] += s["l2Gas"]
        p["feeWei"] += fee
    for p in by_payer.values():
        p["feeUsd"] = p["feeWei"] * args.eth_usd / WEI

    n = raw["nonGas"]
    locked_usd = n.get("lockedWei", 0) * args.eth_usd / WEI + n.get("lockedUsdcUnits", 0) / 1e6 * args.usdc_usd
    locked_days = n.get("lockedSeconds", 0) / 86400
    non_gas = {
        "attackerEscrowLostUsd": n.get("attackerEscrowLostWei", 0) * args.eth_usd / WEI,
        "victimEscrowLostUsd": n.get("victimEscrowLostWei", 0) * args.eth_usd / WEI
        + n.get("victimLossUsdcUnits", 0) / 1e6 * args.usdc_usd,
        "lockedUsd": locked_usd,
        "lockedDays": locked_days,
        "lockedUsdDays": locked_usd * locked_days,
        "lockedOpportunityCostUsd": locked_usd * args.apr * locked_days / 365,
        "raw": n,
    }
    return {"scenario": raw["scenario"], "claim": raw["claim"], "evm": raw["evm"],
            "gasPriceWei": gas_price, "byPayer": dict(sorted(by_payer.items())), "nonGas": non_gas, "steps": steps}


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--eth-usd", type=float, default=1469.30,
                    help="ETH price in USD (default: Chainlink ETH/USD 0xa4250cE1aA15Ff4cb5E5a8655293b65694e436Ed "
                         "on Base at block 67112655)")
    ap.add_argument("--usdc-usd", type=float, default=1.0)
    ap.add_argument("--priority-fee-wei", type=int, default=1_000_000,
                    help="priority fee per gas (default: eth_feeHistory median at block 67112655)")
    ap.add_argument("--apr", type=float, default=0.05, help="yearly cost of locked capital")
    args = ap.parse_args()

    scenarios = [price_scenario(json.loads(p.read_text()), args) for p in sorted((HERE / "raw").glob("*.json"))]
    inputs = {
        "forkBlock": 67112655,
        "l2BaseFeeWei": scenarios[0]["gasPriceWei"] - args.priority_fee_wei,
        "priorityFeeWei": args.priority_fee_wei,
        "ethUsd": args.eth_usd,
        "usdcUsd": args.usdc_usd,
        "apr": args.apr,
        "l1Fee": "GasPriceOracle 0x420000000000000000000000000000000000000F getL1Fee(unsigned EIP-1559 tx) at the fork block",
        "command": "python3 experiments/attack-cost/price.py " + " ".join(
            f"--{k.replace('_', '-')} {v}" for k, v in vars(args).items()),
    }
    (HERE / "cost-table.json").write_text(json.dumps({"inputs": inputs, "scenarios": scenarios}, indent=1) + "\n")

    with open(HERE / "cost-table.csv", "w", newline="") as f:
        w = csv.writer(f, lineterminator="\n")
        payers = ["attacker", "victim", "user"]
        w.writerow(["scenario"] + [f"{p}GasUsd" for p in payers] + [f"{p}L2Gas" for p in payers]
                   + ["attackerEscrowLostUsd", "victimEscrowLostUsd", "lockedUsd", "lockedDays",
                      "lockedOpportunityCostUsd", "attackerTotalUsd", "claim"])
        for s in scenarios:
            ng, bp = s["nonGas"], s["byPayer"]
            attacker_total = bp.get("attacker", {}).get("feeUsd", 0) + ng["attackerEscrowLostUsd"]
            w.writerow([s["scenario"]]
                       + [f"{bp[p]['feeUsd']:.6f}" if p in bp else "" for p in payers]
                       + [bp[p]["l2Gas"] if p in bp else "" for p in payers]
                       + [f"{ng['attackerEscrowLostUsd']:.2f}", f"{ng['victimEscrowLostUsd']:.2f}",
                          f"{ng['lockedUsd']:.2f}", f"{ng['lockedDays']:.3f}",
                          f"{ng['lockedOpportunityCostUsd']:.6f}", f"{attacker_total:.6f}", s["claim"]])

if __name__ == "__main__":
    main()
