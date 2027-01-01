"""Offline #36 single-order comparison. No endpoint, credential, route trust or execution.

Import two JSON files with {source, scope, headers, receipts, states}. Source is
an opaque public label, never an authorization. The reader requires the full
pinned interval and raw read observations accepted by ravenport.indexer.issue36.report_logs.
For sealed historical examples only, explicitly pass the evidence directory as
both inputs and local_example=True. A historical replay counts as one source.
"""

import json
import re
from pathlib import Path

from eth_abi.exceptions import DecodingError
from ravenport.indexer.issue36 import report_logs
from ravenport.indexer.issue36.archive import load
from ravenport.indexer.logs import number
from ravenport.market.listings import address, hexdata


def _check(ok, why):
    if not ok:
        raise ValueError(why)


def _canonical(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False)


def _single(data, key):
    chain, proxy, core, oid = key
    scope = data["scope"]
    _check(
        scope["chainId"] == chain
        and address(scope["proxy"]) == proxy
        and address(scope["core"]) == core,
        "Chain, proxy or core mismatch",
    )
    ids = scope["orderIds"]
    _check(
        type(ids) is list
        and all(type(i) is int and 0 < i < 2**256 for i in ids)
        and oid in ids
        and len(ids) == len(set(ids)),
        "Order outside capture selection",
    )
    _check(hexdata(scope["blockHash"], 32) != "0x" + "00" * 32, "Missing cutoff hash")
    for field in ("headers", "receipts", "states"):
        _check(type(data[field]) is list and data[field], "Missing capture data")
    return report_logs(
        dict(scope, orderIds=[oid]), data["headers"], data["receipts"], data["states"]
    )


def _local(root, key):
    # Optional private adapter. No embedded fixtures or fallback to an old deployment.
    from .receipts import _Snapshot
    from ravenport.indexer.issue36.archive import replay_directory

    chain, _, _, oid = key
    sealed = _Snapshot(root, chain)
    full = replay_directory(sealed, compare=True)
    result = load(sealed / "TEST-result.json")
    scope = result["scope"]
    single = _single(
        dict(
            scope=scope,
            headers=load(sealed / "TEST-headers.json"),
            states=load(sealed / "TEST-reads.json"),
            receipts=[
                x["receipt"]
                for x in result["calls"]
                if number(scope["fromBlock"])
                <= number(x["receipt"]["blockNumber"])
                <= number(scope["toBlock"])
            ],
        ),
        key,
    )
    expected = [o for o in full["orders"] if o["orderId"] == oid]
    _check(single["orders"] == expected, "Single-order and archive projections differ")
    return single


def _capture(path):
    _check(path.is_file() and not path.is_symlink(), "Expected local capture file")
    doc = load(path)
    _check(
        type(doc) is dict
        and set(doc) == {"source", "scope", "headers", "receipts", "states"},
        "Unknown or missing capture fields",
    )
    label = doc.pop("source")
    _check(
        type(label) is str and re.fullmatch("[a-zA-Z0-9][a-zA-Z0-9._-]{0,99}", label),
        "Invalid source label",
    )
    return label.casefold(), doc


def _comparison(first, second, key):
    left, a = _capture(first)
    right, b = _capture(second)
    _check(not first.samefile(second), "Same source")
    return _pair(left, a, right, b, key)


def _pair(left, a, right, b, key):
    _check(left != right, "Same source")
    ra, rb = _single(a, key), _single(b, key)
    for field in ("headers", "receipts"):
        _check(
            sorted(map(_canonical, a[field])) == sorted(map(_canonical, b[field])),
            "Block or receipt evidence differs",
        )
    _check(_canonical(ra) == _canonical(rb), "Order projections differ")

    # Re-labelling, reformatting or reordering one capture does not add a source.
    # Even differences in unused observations cannot establish independence.
    def observations(doc):
        return {
            _canonical([row["method"], row["params"]]): row["result"]
            for row in doc["states"]
        }

    x, y = observations(a), observations(b)
    _check(
        all(x[k] == y[k] for k in x.keys() & y.keys()), "Conflicting state observations"
    )
    _check(x != y, "Indistinguishable captures. Independent origin is unproven")
    return ra


def _summary(report, local):
    (row,) = report["orders"]
    events = report["events"]
    initial = {"OrderCreated", "EscrowDeposited", "OrderRegistered", "ContractorSet"}
    accepting = {"BondDeposited", "Accepted"}
    groups = {
        "creation": [],
        "acceptance": [],
        "closure": [],
        "delivery": [],
        "changes": [],
    }
    for ev in events:
        name = ev["event"]
        if name == "AgentBound":
            group = "acceptance" if ev["args"]["role"] else "creation"
        elif name in initial:
            group = "creation"
        elif name in accepting:
            group = "acceptance"
        elif name in ("Closed", "Settlement", "BalanceCredited", "PoolCredited"):
            group = "closure"
        elif name in ("BurnPending", "BurnDelivered"):
            group = "delivery"
        else:
            group = "changes"
        groups[group].append(ev)
    scope = report["scope"]
    return dict(
        status="LOCAL" if local else "HOLD",
        network="LOCAL_FORK" if local else "UNVERIFIED",
        notice=(
            "Single-source historical local example. No live order or authority."
            if local
            else "Untrusted captures. No approved route, source attestation or official receipts."
        ),
        version=36,
        chainId=scope["chainId"],
        proxy=scope["proxy"],
        core=scope["core"],
        orderId=row["orderId"],
        cutoff=scope["toBlock"],
        blockHash=scope["blockHash"],
        timestamp=report["timestamp"],
        state=row["order"]["state"],
        phase=row["phase"],
        price=row["price"],
        bond=row["bond"],
        termsHash=row["termsHash"],
        policyChanges=row["policyChanges"],
        burnLegs=row["burnLegs"],
        receiptGroups=groups,
        events=events,
        walletAccountsAcrossOrders=report["accounts"],
        sourceCount=1 if local else None,
        independentSourcesVerified=False,
        organic=False,
        reputationEligible=False,
        authorized=False,
        productionAuthorized=False,
        official=False,
        verified=False,
        officialRoute=None,
        liveOrderVerified=False,
        finalized=None,
        trading=False,
        signing=False,
        broadcast=False,
        disclosure=False,
        calls=[],
    )


def lookup(
    first: Path,
    second: Path,
    *,
    chain_id: int,
    proxy: str,
    core: str,
    order_id: int,
    local_example: bool = False,
) -> dict:
    """Compare one exact order in two local recordings. Always LOCAL or HOLD, never authorization."""
    _check(type(chain_id) is int and chain_id in (84532, 8453), "Invalid chain")
    _check(type(order_id) is int and 0 < order_id < 2**256, "Invalid order ID")
    _check(type(local_example) is bool, "Explicit mode required")
    key = chain_id, address(proxy), address(core), order_id
    a, b = Path(first), Path(second)
    try:
        if local_example:
            _check(
                a.is_dir() and b.is_dir() and a.samefile(b),
                "Expected one sealed local example",
            )
            report = _local(a, key)
        else:
            report = _comparison(a, b, key)
        return _summary(report, local_example)
    except (
        DecodingError,
        KeyError,
        OSError,
        TypeError,
        IndexError,
        AttributeError,
        OverflowError,
    ) as exc:
        raise ValueError("Incomplete or invalid recording") from exc
