<!-- SPDX-License-Identifier: MIT AND CC0-1.0 -->
# Source review · official_prefetch.py

The following MIT software listing is for inspection only. It has no import path or installed command. See [policy, scope and substitutions](README.md). The reviewed policy object, live host, account registration, input and approvals are deliberately absent. Never execute code copied from this document.

~~~python
"""One operation's fixed-height observations. The trusted host captures both sources.

No RPC transport, persisted cache or grant. An integrity digest cannot authenticate
the source. The host must independently pin both original captures for this plan.
"""

import json
from hashlib import sha256
import rlp
from eth_utils import keccak
from .common import canonical, digest
from .market.listings import hexdata, uint
from .official_batch import HOSTS
from .public_receipt import _check, _number

_METHODS = ("eth_getBalance", "eth_getTransactionCount", "eth_getCode")
_HEADER = ("number", "hash", "timestamp", "stateRoot", "baseFeePerGas")


def _page(rows, requests):
    _check(type(rows) is list and len(rows) == len(requests))
    values = []
    for i, (row, (method, params)) in enumerate(zip(rows, requests, strict=True), 1):
        _check(
            set(row) == {"id", "method", "requestSHA256", "result"}
            and uint(row["id"]) == i
            and row["method"] == method
        )
        packet = dict(id=i, jsonrpc="2.0", method=method, params=params)
        expected = sha256(
            json.dumps(packet, sort_keys=True, allow_nan=False).encode()
        ).hexdigest()
        _check(expected == row["requestSHA256"] and row["result"] is not None)
        values.append(row["result"])
    return values


def _header(block):
    result = {k: block[k] for k in _HEADER}
    for k in ("number", "timestamp", "baseFeePerGas"):
        _number(result[k])
    for k in ("hash", "stateRoot"):
        _check(int(hexdata(result[k], 32), 16) > 0)
    return result


def _projection(plan, sources):
    q, p = plan["quote"], plan["policy"]
    _check(
        type(sources) is list
        and len(sources) == 2
        and p["chainId"] == 84532
        and p["endpoint"] == "https://" + HOSTS[0]
    )
    predicted = (
        "0x" + keccak(rlp.encode([bytes.fromhex(p["deployer"][2:]), reviewed.builder_nonce]))[-20:].hex()
    )
    accounts = (p["source"], p["deployer"], predicted)
    tag = hex(q["number"])
    query = [("eth_getBlockByNumber", [tag, False])]
    output = {}
    heads = []
    seen_headers = {}
    for host, lane in zip(HOSTS, sources, strict=True):
        _check(
            set(lane) == {"host", "anchor", "end", "start", "accounts"}
            and lane["host"] == host
        )
        chain, tip, final = _page(
            lane["start"],
            [
                ("eth_chainId", []),
                ("eth_getBlockByNumber", ["latest", False]),
                ("eth_getBlockByNumber", ["finalized", False]),
            ],
        )
        _check(_number(chain) == 84532)
        tip, final = _header(tip), _header(final)
        (header,) = _page(lane["anchor"], query)
        (end,) = _page(lane["end"], query)
        header = _header(header)
        _check(
            _header(end) == header
            and header["number"] == tag
            and header["hash"] == q["hash"]
            and _number(header["baseFeePerGas"]) == q["baseFeePerGas"]
        )
        _check(
            _number(final["number"]) <= _number(tip["number"])
            and q["expiresAt"] <= _number(header["timestamp"]) + reviewed.valid_seconds
        )
        # Any shared height must describe the same block, even below the quote.
        for observed in (tip, final, header):
            height = _number(observed["number"])
            stamp = dict(observed, number=hex(height))
            _check(seen_headers.setdefault(height, stamp) == stamp)
        heads.append(_number(tip["number"]))
        fixed = {}
        _check(type(lane["accounts"]) is list and len(lane["accounts"]) == 3)
        for who, rows in zip(accounts, lane["accounts"], strict=True):
            requests = [
                (method, [who, t])
                for t in (tag, "latest", "pending")
                for method in _METHODS
            ]
            values = _page(rows, requests)
            _check(values[:3] == values[3:6] == values[6:])
            _number(values[0])
            _number(values[1])
            _check(values[2] == "0x")
            for key, value in zip(requests[:3], values[:3], strict=True):
                fixed[canonical(key)] = value
        _check(len(fixed) == 9)
        output[host] = (header, fixed)
    _check(min(heads) == q["number"] and output[HOSTS[0]] == output[HOSTS[1]])
    return output


def seal(plan, raw):
    sources = json.loads(canonical(raw))
    _projection(plan, sources)
    receipt = dict(planRef=digest(plan), sources=sources)
    return dict(**receipt, sha256=digest(receipt))


def open_once(plan, receipt):
    _check(set(receipt) == {"planRef", "sources", "sha256"})
    _check(
        receipt["planRef"] == digest(plan)
        and receipt["sha256"]
        == digest(dict(planRef=receipt["planRef"], sources=receipt["sources"]))
    )
    return _projection(plan, receipt["sources"])


def match(header, chain, block):
    _check(_number(chain) == 84532 and _header(block) == header)
~~~
