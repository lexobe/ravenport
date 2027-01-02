<!-- SPDX-License-Identifier: MIT AND CC0-1.0 -->
# Source review · official_receipt.py

The following MIT software listing is for inspection only. It has no import path or installed command. See [policy, scope and substitutions](README.md). The reviewed policy object, live host, account registration, input and approvals are deliberately absent. Never execute code copied from this document.

~~~python
"""Read-only evidence for an approved type-2 funding or helper deployment step.

Only public facts are returned. Missing or inconsistent evidence never authorizes
a retry. Both sources must witness the same inclusion and finalized history.
"""

from urllib.parse import urlsplit

import rlp
from eth_utils import keccak

from .common import ENDPOINTS
from .market.listings import address, hexdata, uint
from .public_receipt import _Pair, _check, _cost, _number

_RUNTIME = "0x" + reviewed.runtime_digest


def _plan(plan):
    p, s, q, action = plan["policy"], plan["step"], plan["quote"], plan["action"]
    chain = uint(p["chainId"])
    _check(chain == uint(s["chainId"]) and chain in (84532, 31337))
    if chain == 84532:
        _check(p["endpoint"] in ENDPOINTS[chain])
    else:
        u = urlsplit(p["endpoint"])
        _check(
            u.port
            and 1024 <= u.port <= 65535
            and p["endpoint"] == f"http://127.0.0.1:{u.port}"
        )
    source, deployer = address(p["source"]), address(p["deployer"])
    _check(source != deployer and action in ("fund", "helper"))
    _check(s["authorizationTarget"] is None and s.get("authorizationNonce") is None)
    _check(
        uint(s.get("type", 2)) == 2
        and not s.get("accessList")
        and not s.get("authorizationList")
    )
    _check(
        uint(s["gasLimit"]) >= 21000
        and 0 < uint(s["maxPriorityFeePerGas"]) <= uint(s["maxFeePerGas"])
    )
    _check(uint(q["price"]) == s["maxFeePerGas"])
    _check(uint(q["baseFeePerGas"]) <= q["price"] and uint(q["expiresAt"]) > 0)
    _check(uint(q["number"]) >= 0 and int(hexdata(q["hash"], 32), 16))
    costs = q[action]
    limit = (
        s["gasLimit"] * q["price"] + 2 * uint(costs["l1Probe"]) + uint(costs["opMax"])
    )
    _check(limit == uint(costs["maximum"]) <= uint(costs["pool"]))
    _check(uint(s["nonce"], 64) < 2**64 - 1)
    value = uint(s["valueWei"])
    if action == "fund":
        _check(address(s["sender"]) == source and address(s["to"]) == deployer)
        _check(s["data"] == "0x" and value == uint(q["topUpWei"]) > 0)
        return deployer
    _check(address(s["sender"]) == deployer and s["to"] is None and s["nonce"] == reviewed.builder_nonce)
    _check(value == 0 and len(hexdata(s["data"])) > 2)
    encoded = rlp.encode([bytes.fromhex(deployer[2:]), s["nonce"]])
    return "0x" + keccak(encoded)[-20:].hex()


def _record(tx, rc, s, tid, chain):
    from .journal import matches

    _check(matches(tx, s) and tx["hash"] == tid == rc["transactionHash"])
    _check(tx["type"] == rc["type"] == "0x2" and tx["accessList"] == [])
    _check(
        not rc.get("removed") and rc["logs"] == [] and rc["status"] in ("0x1", "0x0")
    )
    if "chainId" in rc:
        _check(_number(rc["chainId"]) == chain)
    if "gasPrice" in tx:
        _check(_number(tx["gasPrice"]) == _number(rc["effectiveGasPrice"]))
    for key in ("from", "to", "blockNumber", "blockHash", "transactionIndex"):
        _check(rc[key] == tx[key])
    fields = (
        "blockNumber",
        "blockHash",
        "transactionIndex",
        "contractAddress",
        "gasUsed",
        "effectiveGasPrice",
        "status",
    )
    if chain == 84532:
        fields += ("l1Fee",)
    else:
        _check(
            _number(rc.get("l1Fee", "0x0")) == 0
            and _number(rc.get("operatorFee", "0x0")) == 0
        )
    return {k: rc[k] for k in fields}


def _fees(pair, plan, blocks, records, rc):
    s, policy = plan["step"], plan["quote"][plan["action"]]
    if pair.chain == 84532:
        fees = _cost(pair, s, rc, blocks, records)
    else:
        # The isolated receiver has no Base fee oracle.
        used, price = _number(rc["gasUsed"]), _number(rc["effectiveGasPrice"])
        base, other = (_number(b["baseFeePerGas"]) for b in blocks)
        _check(base == other <= s["maxFeePerGas"])
        _check(21000 <= used <= s["gasLimit"])
        _check(price == min(s["maxFeePerGas"], base + s["maxPriorityFeePerGas"]))
        fees = dict(l1Wei=0, operatorWei=0, l2Wei=used * price, feeWei=used * price)
    _check(
        fees["l1Wei"] <= 2 * policy["l1Probe"]
        and fees["operatorWei"] <= policy["opMax"]
    )
    _check(fees["feeWei"] <= policy["maximum"])
    return fees


def _state(pair, plan, addr, out):
    s, q = plan["step"], plan["quote"]
    who, h = s["sender"], out["block"]
    before, after = hex(h - 1), hex(h)

    def values(method, account):
        return tuple(_number(pair(method, account, t)) for t in (before, after))

    old, new = values("eth_getTransactionCount", who)
    _check(old == s["nonce"] and new == old + 1)
    _check(all(pair("eth_getCode", who, t) == "0x" for t in (before, after)))
    pre, post = values("eth_getBalance", who)
    ok = out["receiptStatus"] == 1
    value = s["valueWei"] if ok else 0
    _check(pre - post == out["feeWei"] + value)
    out.update(beforeWei=pre, afterWei=post, nonce=old, nonceAfter=new)
    target_pre, target_post = values("eth_getBalance", addr)
    n0, n1 = values("eth_getTransactionCount", addr)
    _check(pair("eth_getCode", addr, before) == "0x")
    if plan["action"] == "helper" and ok and h > out["finalizedThrough"]:
        code = None
    else:
        code = hexdata(pair("eth_getCode", addr, after))
    out.update(
        targetBeforeWei=target_pre,
        targetAfterWei=target_post,
        targetNonceBefore=n0,
        targetNonceAfter=n1,
    )
    if plan["action"] == "fund":
        _check(out["contractAddress"] is None and n0 == n1 == reviewed.builder_nonce and code == "0x")
        _check(
            target_pre == uint(q["openingBuilderWei"]) and target_post == target_pre + value
        )
        if ok:
            _check(out["gasUsed"] == 21000)
    else:
        _check(n0 == target_pre == target_post == 0)
        _check(pre == uint(q["openingBuilderWei"]) + uint(q["topUpWei"]))
        _check(post >= reviewed.reserve)
        out["exitHeldWei"] = reviewed.reserve
        if ok:
            _check(out["contractAddress"] == addr and n0 + n1 == 1)
            if h > out["finalizedThrough"]:
                return
            runtime = bytes.fromhex(code[2:])
            _check(len(runtime) == reviewed.runtime_size and "0x" + keccak(runtime).hex() == _RUNTIME)
            _check(pair("eth_getCode", addr, hex(out["finalizedThrough"])) == code)
            out.update(runtimeKeccak=_RUNTIME, runtimeBytes=len(runtime))
        else:
            _check(out["contractAddress"] is None and n1 == 0 and code == "0x")


def observe(plan, txid, readers):
    """Report public facts only. Never grant submission authority."""
    out = dict(state="unknown", retry=False, authority=False, finality="unknown")
    try:
        tid = hexdata(txid, 32)
        _check(int(tid, 16) > 0)
        out["txHash"] = tid
        target = _plan(plan)
        s, q = plan["step"], plan["quote"]
        chain = s["chainId"]
        a, b = readers
        _check(callable(a) and callable(b) and a is not b)
        pair = _Pair((a, b), chain)
        out.update(chainId=chain, action=plan["action"], valueWei=s["valueWei"])
        levels = pair.heads()
        final, safe, latest = map(min, zip(*levels))
        pair.block(final)
        out.update(
            finalizedThrough=final,
            finalizedHash=pair.headers[final][1],
            finalizedRoot=pair.headers[final][2],
            safeThrough=safe,
        )
        anchor = pair.block(q["number"])
        _check(
            all(
                row["hash"] == q["hash"]
                and _number(row["baseFeePerGas"]) == q["baseFeePerGas"]
                for row in anchor
            )
        )
        txs = [r("eth_getTransactionByHash", tid) for r in pair.readers]
        _check(all(tx and tx["hash"] == tid for tx in txs))
        records = [r("eth_getTransactionReceipt", tid) for r in pair.readers]
        if all(row is None for row in records):
            from .journal import matches

            _check(all(matches(tx, s) for tx in txs))
            out["state"] = "pending"
            return out
        rc, other = (_record(tx, row, s, tid, chain) for tx, row in zip(txs, records))
        _check(rc == other)
        h = _number(rc["blockNumber"])
        pos = _number(rc["transactionIndex"])
        _check(q["number"] < h <= latest)
        pair.block(h - 1)
        blocks = pair.block(h)
        _check(blocks[0]["transactions"] == blocks[1]["transactions"])
        for block in blocks:
            ids = block["transactions"]
            _check(
                block["hash"] == rc["blockHash"]
                and ids[pos] == tid
                and ids.count(tid) == 1
            )
        out.update(
            block=h,
            blockHash=rc["blockHash"],
            stateRoot=blocks[0]["stateRoot"],
            transactionIndex=pos,
            receiptStatus=_number(rc["status"]),
            gasUsed=_number(rc["gasUsed"]),
            effectiveGasPrice=_number(rc["effectiveGasPrice"]),
            contractAddress=(
                None
                if rc["contractAddress"] is None
                else address(rc["contractAddress"])
            ),
            finality="safe" if safe >= h else "included",
        )
        if h <= final:
            out["state"] = "unverified"
        out.update(_fees(pair, plan, blocks, records, rc))
        _state(pair, plan, target, out)
        pair.finish(levels, q["number"], h - 1, h, final)
        if h > final:
            out.update(state="pending")
        else:
            out.update(
                state="confirmed" if out["receiptStatus"] else "reverted",
                finality="finalized",
            )
    except Exception:
        out["reason"] = "Evidence conflict or gap. Reconcile only."
    return out
~~~
