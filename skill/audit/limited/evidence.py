# SPDX-License-Identifier: MIT
"""Closed-world comparisons on supplied public observations. No RPC or host."""
from hashlib import sha256
import json


from .review import digest, require, review, uint, unsigned_identity, word


def ordered_page(requests, rows):
    """V4 prefetch pages bind each result to the exact ordered public request."""
    require(type(rows) is list and len(rows) == len(requests) > 0)
    result = []
    for i, (row, (method, params)) in enumerate(zip(rows, requests, strict=True), 1):
        require(set(row) == {"id", "method", "requestSHA256", "result"})
        packet = dict(id=i, jsonrpc="2.0", method=method, params=params)
        expected = sha256(
            json.dumps(packet, sort_keys=True, allow_nan=False).encode()
        ).hexdigest()
        require(uint(row["id"]) == i and row["method"] == method)
        require(row["requestSHA256"] == expected and row["result"] is not None)
        result.append(row["result"])
    return result


def batch(rows, count):
    """The response order can change. Missing, extra and repeated IDs fail."""
    require(type(rows) is list and len(rows) == uint(count) > 0)
    items = {}
    for row in rows:
        i = uint(row["id"])
        require(row["jsonrpc"] == "2.0" and 1 <= i <= count and i not in items)
        require("error" not in row and row["result"] is not None)
        items[i] = row["result"]
    return [items[i] for i in range(1, count + 1)]


def header(point):
    require(set(point) == {"height", "hash", "parent", "root", "timestamp", "base"})
    height = point["height"]
    if type(height) is str:
        import re

        require(re.fullmatch(r"0x(?:0|[1-9a-fA-F][0-9a-fA-F]*)", height))
        height = int(height, 16)
    for k in ("hash", "root", "parent"):
        word(point[k])
    uint(point["timestamp"])
    uint(point["base"])
    return dict(point, height=uint(height))


def consistent(points):
    by_height = {}
    for point in points:
        h = header(point)
        require(by_height.setdefault(h["height"], h) == h)
    ordered = sorted(by_height.values(), key=lambda x: x["height"])
    for a, b in zip(ordered, ordered[1:]):
        require(a["timestamp"] <= b["timestamp"])
        if a["height"] + 1 == b["height"]:
            require(a["hash"] == b["parent"])


def pair(plan, lanes):
    require(type(lanes) is list and len(lanes) == 2)
    for lane, source in zip(
        lanes, (plan.policy.primary, plan.policy.secondary), strict=True
    ):
        require(lane["source"] == source and uint(lane["chain"]) == plan.policy.chain)


def state(plan, accounts):
    p, q = plan.policy, plan.quote
    funded = plan.action == "creation"
    require(set(accounts) == {p.payer, p.builder, p.predicted()})
    for rec in accounts.values():
        require(set(rec) == {"nonce", "balance", "empty"} and rec["empty"] is True)
        uint(rec["nonce"])
        uint(rec["balance"])
    payer, builder, target = (
        accounts[who] for who in (p.payer, p.builder, p.predicted())
    )
    require(payer["nonce"] == p.payer_nonce + int(funded))
    if not funded:
        require(payer["balance"] >= q.shortfall + q.transfer.pool)
    require(builder["nonce"] == p.builder_nonce)
    require(builder["balance"] == q.opening + (q.shortfall if funded else 0))
    require(target["nonce"] == target["balance"] == 0)


def seal(plan, fixed):
    """Reconstruct and bind normalized two-source evidence, with no authority claim."""
    pair(plan, fixed)
    heads, times = [], []
    for lane in fixed:
        tip, final, start, end = (
            header(lane[k]) for k in ("tip", "final", "start", "end")
        )
        times.extend((tip, final, start, end))
        require(start == end and final["height"] <= tip["height"])
        q = plan.quote
        require(
            (start["height"], start["hash"], start["base"])
            == (q.height, q.block_hash, q.base_fee)
        )
        require(q.expires <= start["timestamp"] + plan.policy.valid_seconds)
        heads.append(tip["height"])
        state(plan, lane["fixed"])
        require(lane["fixed"] == lane["latest"] == lane["pending"])
    consistent(times)
    require(min(heads) == plan.quote.height and fixed[0]["fixed"] == fixed[1]["fixed"])
    return digest({"plan": plan.ref, "sources": fixed})


def recheck(plan, fixed, fingerprint, fresh, now, phase):
    require(phase in ("reserve", "sign", "post"))
    require(fingerprint == seal(plan, fixed))
    pair(plan, fresh)
    for lane, previous in zip(fresh, fixed, strict=True):
        head = header(previous["start"])
        require(header(lane["start"]) == header(lane["end"]) == head)
        require(lane["latest"] == lane["pending"] == previous["fixed"])
        require(head["timestamp"] <= uint(now) + plan.policy.clock_skew)
    require(now < plan.quote.expires)
    if phase == "sign":
        require(plan.quote.expires - now >= plan.policy.minimum_time_left)


def _receipt(plan, init, tid, lane):
    p, q, leg = plan.policy, plan.quote, plan.leg
    creating = plan.action == "creation"
    actor, nonce = plan.actor
    recipient = p.predicted() if creating else p.builder
    anchor, before, block, final, safe, latest = (
        header(lane[k])
        for k in ("anchor", "before", "block", "final", "safe", "latest")
    )
    require(
        anchor["height"] == q.height
        and anchor["hash"] == q.block_hash
        and anchor["base"] == q.base_fee
    )
    require(q.height < block["height"] == before["height"] + 1 <= latest["height"])
    require(final["height"] <= safe["height"] <= latest["height"])
    require(header(lane["rechecked"]) == block and header(lane["finalAgain"]) == final)
    tx, rc = lane["transaction"], lane["receipt"]
    require(tx["hash"] == rc["hash"] == tid and tx["type"] == rc["type"] == 2)
    require(
        tx["chain"] == rc["chain"] == p.chain and tx["sender"] == rc["sender"] == actor
    )
    require(
        uint(tx["nonce"]) == nonce
        and tx["to"] == rc["to"] == (None if creating else recipient)
    )
    require(tx["accessList"] == [] and tx["authorizations"] == [] and rc["logs"] == [])
    require(uint(tx["value"]) == (0 if creating else q.shortfall))
    require(tx["tip"] == p.tip and tx["price"] == q.price and tx["limit"] == leg.limit)
    require(tx["inputSha"] == sha256(init if creating else b"").hexdigest())
    require(
        unsigned_identity(p, plan.action, tx["price"], tx["limit"], q.shortfall, init)
        == (leg.unsigned_digest, leg.unsigned_size)
    )
    require(rc["block"] == tx["block"] == block["hash"])
    pos = uint(rc["position"])
    require(
        pos == tx["position"]
        and lane["transactions"][pos] == tid
        and lane["transactions"].count(tid) == 1
    )
    ok = uint(rc["status"])
    require(ok in (0, 1))
    gas, price = uint(rc["used"]), uint(rc["effective"])
    require(21000 <= gas <= leg.limit and block["base"] <= q.price)
    require(price == min(q.price, block["base"] + p.tip))
    l1, op = uint(rc["l1"]), uint(lane["operatorObserved"])
    require(
        l1 <= 2 * leg.l1 and op <= leg.operator_cap and op == rc.get("operator", op)
    )
    fee = gas * price + l1 + op
    require(fee <= leg.maximum)
    a, b = lane["senderBefore"], lane["senderAfter"]
    x, y = lane["targetBefore"], lane["targetAfter"]
    for item in (a, b, x, y):
        uint(item["nonce"])
        uint(item["balance"])
    require(a["nonce"] == nonce and b["nonce"] == nonce + 1)
    require(a["empty"] is b["empty"] is x["empty"] is True)
    require(a["balance"] - b["balance"] == fee + ok * tx["value"])
    require(rc["created"] == (recipient if creating and ok else None))
    if creating:
        require(x["nonce"] == x["balance"] == y["balance"] == 0 and y["nonce"] == ok)
        require(a["balance"] == q.opening + q.shortfall and b["balance"] >= p.reserve)
        require(y["empty"] is (not ok))
        if ok and block["height"] <= final["height"]:
            require(lane["runtime"] == lane["runtimeAtFinal"] == p.runtime_digest)
            require(lane["runtimeSize"] == p.runtime_size)
    else:
        require(x["nonce"] == y["nonce"] == p.builder_nonce and y["empty"] is True)
        require(
            x["balance"] == q.opening and y["balance"] == q.opening + ok * q.shortfall
        )
        require(not ok or gas == 21000)
    return dict(
        height=block["height"],
        target_after=y["balance"],
        fee=fee,
        success=bool(ok),
        block=block,
        transactions=lane["transactions"],
        before=a,
        after=b,
        tx=tx,
        rc=rc,
    )


def reconcile(plan, init, tid, lanes):
    """The result describes supplied observations only. Unknown is never a retry."""
    result = dict(state="unknown", finality="unknown", authority=False, retry=False)
    try:
        word(tid)
        review(plan, init)
        pair(plan, lanes)
        consistent(
            [
                lane[name]
                for lane in lanes
                for name in (
                    "anchor",
                    "before",
                    "block",
                    "final",
                    "safe",
                    "latest",
                    "rechecked",
                    "finalAgain",
                )
            ]
        )
        rows = [_receipt(plan, init, tid, lane) for lane in lanes]
        require(digest(rows[0]) == digest(rows[1]))
        block = rows[0]["height"]
        final = min(header(lane["final"])["height"] for lane in lanes)
        status = (
            ("confirmed" if rows[0]["success"] else "reverted")
            if block <= final
            else "pending"
        )
        result.update(
            ref=plan.ref,
            tx=tid,
            height=block,
            target_after=rows[0]["target_after"],
            fee=rows[0]["fee"],
            state=status,
            finality="finalized" if block <= final else "pending",
        )
    except (ValueError, TypeError, KeyError, IndexError, AttributeError):
        pass
    return result


def check_trace(plan, init, fixed, trace):
    """Compare a completed, redacted trace. Never call a signer or replay an action."""
    review(plan, init)
    keys = ("reserve", "sign", "remember", "post")
    require(type(trace) is list and len(trace) == len(keys))
    fingerprint = seal(plan, fixed)
    last = 0
    remembered = None
    for step, name in zip(trace, keys, strict=True):
        require(step["phase"] == name and step["ref"] == plan.ref)
        stamp = uint(step["time"])
        require(last <= stamp)
        last = stamp
        if name == "remember":
            require(set(step) == {"phase", "time", "ref", "request_hash", "slot_hash"})
            remembered = word(step["request_hash"])
            require(remembered == step["slot_hash"])
            continue
        expected = {"phase", "time", "ref", "fresh", "decision_ref", "seal"}
        if name == "post":
            expected.add("envelope_hash")
            require(remembered == word(step["envelope_hash"]))
        require(
            set(step) == expected
            and step["decision_ref"] == plan.ref
            and step["seal"] == fingerprint
        )
        recheck(plan, fixed, fingerprint, step["fresh"], stamp, name)
    return {"authority": False, "retry": False, "observationsMatch": True}
