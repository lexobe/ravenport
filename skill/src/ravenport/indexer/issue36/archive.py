"""TEST #36 offline receipt projection. No RPC transport, keys or network."""

import json

from ..logs import number
from . import report_logs
from .abi import require


def load(path):
    def fields(items):
        data = dict(items)
        require(len(data) == len(items), "duplicate JSON key")
        return data

    def invalid(_):
        raise ValueError("noninteger or nonfinite number")

    return json.loads(
        path.read_bytes(),
        object_pairs_hook=fields,
        parse_float=invalid,
        parse_constant=invalid,
    )


def replay_directory(root, *, compare=False):
    result = load(root / "TEST-result.json")
    scope = result["scope"]
    require(
        result["version"] == 36
        and result["chainId"] == scope["chainId"]
        and result["network"] == "LOCAL_FORK"
        and result["real"] is False
        and result["dispatch"] is False
        and result["actualSigned"] is False,
        "expected local TEST #36",
    )
    lo, hi = number(scope["fromBlock"]), number(scope["toBlock"])
    receipts = [
        call["receipt"]
        for call in result["calls"]
        if lo <= number(call["receipt"]["blockNumber"]) <= hi
    ]
    report = report_logs(
        scope,
        load(root / "TEST-headers.json"),
        receipts,
        load(root / "TEST-reads.json"),
    )
    if compare:
        expected = load(root / "TEST-index.json")
        actual = {k: v for k, v in report.items() if k != "evidence"}
        require(
            json.dumps(actual, sort_keys=True) == json.dumps(expected, sort_keys=True),
            "projection mismatch",
        )
    return report
