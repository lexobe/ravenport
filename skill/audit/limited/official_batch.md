<!-- SPDX-License-Identifier: MIT AND CC0-1.0 -->
# Source review · official_batch.py

The following MIT software listing is for inspection only. It has no import path or installed command. See [policy, scope and substitutions](README.md). The reviewed policy object, live host, account registration, input and approvals are deliberately absent. Never execute code copied from this document.

~~~python
"""One-use, two-source receipt prefetch for Base Sepolia. No writer or fallback."""

from collections import defaultdict, deque
from concurrent.futures import ThreadPoolExecutor
import http.client
import time
from .common import canonical
from .market.listings import address, hexdata, parse, uint
from .official_receipt import _plan, _record, observe
from .port import call
from .public_receipt import _ORACLE, _Pair, _check, _number, _cost

HOSTS = ("sepolia.base.org", "base-sepolia.gateway.tenderly.co")
_CHAIN = ("eth_chainId", [])
_TX = "eth_getTransactionByHash"
_RC = "eth_getTransactionReceipt"
_BLOCK = "eth_getBlockByNumber"
_STATE = ("eth_getTransactionCount", "eth_getCode", "eth_getBalance")


def _block(t):
    return _BLOCK, [hex(t) if type(t) is int else t, False]


def _oracle(gas, h):
    return "eth_call", [call(_ORACLE, "getOperatorFee", ["uint256"], [gas]), hex(h)]


def _fetch(host, items):
    _check(host in HOSTS and 0 < len(items) <= 9)
    req = []
    for i, (method, params) in enumerate(items):
        _check(method in (_TX, _RC, _BLOCK, "eth_chainId", "eth_call", *_STATE))
        if method == "eth_call":
            tx, tag = params
            _check(
                tx["to"] == _ORACLE
                and tx["value"] == "0x0"
                and tx["data"].startswith("0x275aedd2")
                and len(tx["data"]) == 74
            )
        req.append(dict(jsonrpc="2.0", method=method, params=params, id=i + 1))
    conn = http.client.HTTPSConnection(host, timeout=5)
    try:
        conn.request(
            "POST", "/", canonical(req).encode(), {"Content-Type": "application/json"}
        )
        response = conn.getresponse()
        _check(response.status == 200)
        buf = response.read(8388609)
        _check(len(buf) <= 8388608)
        rows = parse(buf)
        _check(type(rows) is list and len(rows) == len(req))
        out = {}
        for row in rows:
            i = uint(row["id"])
            _check(
                1 <= i <= len(items)
                and i not in out
                and row["jsonrpc"] == "2.0"
                and "error" not in row
            )
            out[i] = row["result"]
            _check(out[i] is not None or items[i - 1][0] in (_TX, _RC))
        return [out[i + 1] for i in range(len(items))]
    finally:
        conn.close()


def _parallel(items):
    with ThreadPoolExecutor(max_workers=2) as pool:
        values = tuple(pool.map(lambda host: _fetch(host, items), HOSTS))
    _check(len(values) == 2 and all(len(v) == len(items) for v in values))
    return values


def check_chain():
    _check(all(_number(v[0]) == 84532 for v in _parallel([_CHAIN])))


class _Frame:
    def __init__(self):
        self.queues = defaultdict(deque)

    def push(self, items, rows):
        for query, value in zip(items, rows, strict=True):
            self.queues[canonical(query)].append(value)

    def __call__(self, method, *params):
        # A repeated query consumes a distinct observation in the original order.
        return self.queues[canonical([method, params])].popleft()


def _snapshot(tid, anchor, plan):
    tid = hexdata(tid, 32)
    _check(int(tid, 16) > 0 and uint(anchor) > 0)
    frames = (_Frame(), _Frame())

    def collect(items):
        values = _parallel(items)
        for reader, rows in zip(frames, values, strict=True):
            reader.push(items, rows)
        return values

    levels = [_CHAIN, *(_block(tag) for tag in ("finalized", "safe", "latest"))]
    first = collect([*levels, (_TX, [tid]), (_RC, [tid])])
    _check(all(_number(v[0]) == 84532 for v in first))
    final = min(_number(v[1]["number"]) for v in first)
    headers = [_block(final), _block(anchor)]
    if any(v[-2] is None or v[-1] is None for v in first):
        _check(plan is not None)
        collect(headers)
        return frames
    tx, rc = first[0][-2:]
    h = _number(rc["blockNumber"])
    gas = _number(rc["gasUsed"])
    _check(
        h > anchor
        and all(
            v[-2]["hash"] == v[-1]["transactionHash"] == tid
            and _number(v[-1]["blockNumber"]) == h
            and _number(v[-1]["gasUsed"]) == gas
            for v in first
        )
    )
    if plan is None:
        _check(
            tx["input"] == "0x"
            and _number(tx["type"]) == 2
            and gas == 21000
            and h <= final
        )
        who, target = address(tx["from"]), address(tx["to"])
        helper = False
    else:
        who = address(plan["step"]["sender"])
        target = _plan(plan)
        helper = plan["action"] == "helper"
    collect([*headers, _block(h - 1), _block(h), _oracle(gas, h)])
    for party in (who, target):
        req = [(m, [party, hex(x)]) for m in _STATE for x in (h - 1, h)]
        if party == target and helper and h <= final and rc["status"] == "0x1":
            req.append(("eth_getCode", [party, hex(final)]))
        collect(req)
    # The final two batches must follow the state reads. Do not reuse initial headers.
    collect(levels)
    collect([_block(x) for x in sorted({anchor, h - 1, h, final})])
    return frames


def observe_batched(plan, txid):
    result = dict(state="unknown", finality="unknown", authority=False, retry=False)
    try:
        result["txHash"] = hexdata(txid, 32)
        _check(
            plan["policy"]["chainId"] == 84532
            and plan["policy"]["endpoint"] == "https://" + HOSTS[0]
        )
        _plan(plan)
        frames = _snapshot(txid, plan["quote"]["number"], plan)
        return observe(plan, txid, frames)
    except Exception:
        return result


def measure_transfer(txid, anchor):
    """Measure the same public read pattern against an old transfer. Never eligible."""
    start = time.monotonic()
    out = dict(
        timingOnly=True,
        eligible=False,
        authority=False,
        dispatch=False,
        retry=False,
        matched=False,
    )
    try:
        check_chain()
        tid = hexdata(txid, 32)
        frames = _snapshot(tid, anchor, None)
        pair = _Pair(frames, 84532)
        levels = pair.heads()
        final = min(v[0] for v in levels)
        pair.block(final)
        pair.block(anchor)
        # Nodes may add timing hints. Use the live receipt projection and canonical fields.
        txs = [r(_TX, tid) for r in frames]
        receipts = [r(_RC, tid) for r in frames]
        tx = txs[0]
        sender, recipient = address(tx["from"]), address(tx["to"])
        step = dict(
            sender=sender,
            to=recipient,
            chainId=84532,
            authorizationTarget=None,
            data="0x",
            nonce=_number(tx["nonce"]),
            valueWei=_number(tx["value"]),
            gasLimit=_number(tx["gas"]),
            maxFeePerGas=_number(tx["maxFeePerGas"]),
            maxPriorityFeePerGas=_number(tx["maxPriorityFeePerGas"]),
        )
        rc, other = (
            _record(t, r, step, tid, 84532) for t, r in zip(txs, receipts, strict=True)
        )
        _check(rc == other and rc["contractAddress"] is None and rc["status"] == "0x1")
        h = _number(rc["blockNumber"])
        _check(anchor < h <= final and _number(rc["gasUsed"]) == 21000)
        pair.block(h - 1)
        blocks = pair.block(h)
        _check(blocks[0]["transactions"] == blocks[1]["transactions"])
        for block in blocks:
            _check(
                block["hash"] == tx["blockHash"] == rc["blockHash"]
                and block["transactions"][_number(rc["transactionIndex"])] == tid
                and block["transactions"].count(tid) == 1
            )
        fees = _cost(pair, step, rc, blocks, receipts)
        value = step["valueWei"]
        for party in (sender, recipient):

            def before_after(m):
                return [_number(pair(m, party, hex(n))) for n in (h - 1, h)]

            previous, current = before_after("eth_getTransactionCount")
            pre, post = before_after("eth_getBalance")
            _check(all(pair("eth_getCode", party, hex(n)) == "0x" for n in (h - 1, h)))
            if party == sender:
                _check(
                    previous == step["nonce"]
                    and current == previous + 1
                    and pre - post == value + fees["feeWei"]
                )
            else:
                _check(current == previous and post - pre == value)
        pair.finish(levels, anchor, h - 1, h, final)
        out.update(
            matched=True,
            height=h,
            transactionIndex=_number(rc["transactionIndex"]),
            nonce=step["nonce"],
            valueWei=value,
            finalizedThrough=final,
            **fees,
        )
    except Exception:
        out["reason"] = "Incomplete historical timing observation"
    out["seconds"] = round(time.monotonic() - start, 3)
    return out
~~~
