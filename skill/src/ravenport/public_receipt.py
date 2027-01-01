"""Read-only reconciliation of a pinned Base plan, never a submission grant.

The caller owns source selection, the durable reservation and the original
approval. A confirmed operation must also reconcile on both public readers.
Ambiguous same-block balance changes require a separate reconciliation.
"""

from collections import Counter
from eth_abi import decode
from .common import ENDPOINTS, check_version, scope
from .market.listings import address, hexdata, uint, require
from .port import ZERO, call, raw
from .port.issue36.receipts import CREDIT, DELIVERED, PENDING

_ORACLE = "0x420000000000000000000000000000000000000f"
_AUTH = ("delegate", "clearDelegate")


def _check(ok):
    require(ok, "Inconsistent public record")


def _number(value):
    _check(isinstance(value, str) and value.startswith("0x"))
    n = uint(int(value, 16))
    _check(value.lower() == hex(n))
    return n


def _head(row):
    return (
        _number(row["number"]),
        hexdata(row["hash"], 32),
        hexdata(row["stateRoot"], 32),
        hexdata(row["parentHash"], 32),
        _number(row["timestamp"]),
    )


class _Pair:
    """Check shared heights even if readers advance at different times."""

    def __init__(self, readers, chain):
        self.readers = readers
        self.chain = chain
        self.headers = {}

    def remember(self, block):
        stamp = _head(block)
        height = stamp[0]
        _check(self.headers.setdefault(height, stamp) == stamp)
        if height - 1 in self.headers:
            _check(stamp[3] == self.headers[height - 1][1])
        if height + 1 in self.headers:
            _check(stamp[1] == self.headers[height + 1][3])
        return height

    def heads(self):
        rows = []
        for read in self.readers:
            _check(_number(read("eth_chainId")) == self.chain)
            levels = tuple(
                self.remember(read("eth_getBlockByNumber", key, False))
                for key in ("finalized", "safe", "latest")
            )
            _check(levels[0] <= levels[1] <= levels[2])
            rows.append(levels)
        return rows

    def block(self, height):
        a, b = (r("eth_getBlockByNumber", hex(height), False) for r in self.readers)
        _check(self.remember(a) == self.remember(b) == height)
        return a, b

    def __call__(self, method, *params):
        if method == "eth_getBlockByNumber":
            _check(params[1] is False)
            return self.block(_number(params[0]))[0]
        a, b = (r(method, *params) for r in self.readers)
        _check(a is not None and type(a) is type(b) and a == b)
        return a

    def finish(self, levels, *heights):
        newer = self.heads()
        for old, new in zip(levels, newer):
            _check(all(y >= x for x, y in zip(old, new)))
        for height in sorted(set(heights)):
            self.block(height)


def _receipt(rc, tx, step, txid):
    """Project only consensus-relevant business fields; do not retain signatures."""
    from .journal import matches

    _check(tx["hash"] == rc["transactionHash"] == txid and matches(tx, step))
    _check(tx["from"] == rc["from"] and tx["to"] == rc["to"])
    _check(rc.get("contractAddress") is None and not rc.get("removed"))
    chain = step["chainId"]
    if "gasPrice" in tx:
        _check(_number(tx["gasPrice"]) == _number(rc["effectiveGasPrice"]))
    if "chainId" in rc:
        _check(_number(rc["chainId"]) == chain)
    for field in ("blockNumber", "transactionIndex", "blockHash", "type"):
        _check(tx[field] == rc[field])
    fields = (
        "from",
        "to",
        "type",
        "transactionHash",
        "transactionIndex",
        "blockNumber",
        "blockHash",
        "status",
        "gasUsed",
        "effectiveGasPrice",
        "l1Fee",
    )
    result = {field: rc[field] for field in fields}
    result.update(chainId=hex(chain), logs=[])
    prev = -1
    for log in rc["logs"]:
        _check(log["removed"] is False)
        if "chainId" in log:
            _check(_number(log["chainId"]) == chain)
        for key in ("transactionHash", "transactionIndex", "blockNumber", "blockHash"):
            _check(log[key] == rc[key])
        index = _number(log["logIndex"])
        _check(index > prev)
        prev = index
        result["logs"].append(
            {
                k: log[k]
                for k in (
                    "address",
                    "topics",
                    "data",
                    "logIndex",
                    "removed",
                    "transactionHash",
                    "transactionIndex",
                    "blockNumber",
                    "blockHash",
                )
            }
        )
    return result


def _word(read, target, name, types, args, tag):
    data = read("eth_call", call(target, name, types, args), tag)
    return int.from_bytes(raw(data, 32), "big")


def _cost(read, step, rc, blocks, receipts):
    gas = _number(rc["gasUsed"])
    price = _number(rc["effectiveGasPrice"])
    base, other = (_number(block["baseFeePerGas"]) for block in blocks)
    _check(base == other and 21000 <= gas <= uint(step["gasLimit"]))
    ceiling = uint(step["maxFeePerGas"])
    tip = uint(step["maxPriorityFeePerGas"])
    _check(0 < tip <= ceiling and base <= ceiling and price == min(base + tip, ceiling))
    l2, l1 = gas * price, _number(rc["l1Fee"])
    op = _word(read, _ORACLE, "getOperatorFee", ["uint256"], [gas], rc["blockNumber"])
    for record in receipts:
        if "operatorFee" in record:
            _check(op == _number(record["operatorFee"]))
    return dict(l1Wei=l1, l2Wei=l2, operatorWei=op, feeWei=l1 + l2 + op)


def _limits(body, result):
    bounds = body["feeBounds"]
    step = body["step"]
    network = uint(step["gasCostLimitWei"])
    _check(network == step["gasLimit"] * step["maxFeePerGas"])
    total = uint(bounds["totalMaxWei"])
    l1, op = uint(bounds["l1MaxWei"]), uint(bounds["operatorMaxWei"])
    _check(
        0 < l1 == uint(body["intent"]["l1MaxWei"])
        and op == uint(body["intent"]["operatorMaxWei"])
    )
    _check(result["l1Wei"] <= l1 and result["operatorWei"] <= op)
    _check(network + l1 + op == total <= uint(body["intent"]["maxFeeWei"]))
    _check(0 < uint(body["exitReserveWei"]) == uint(body["intent"]["exitReserveWei"]))
    _check(result["feeWei"] <= total)


def _allowance_subject(body, args):
    """The spending contract is the core, even for the seller self-call."""
    action, p, step = body["action"], body["preview"], body["step"]
    owner, spender = step["sender"], p["nesp"]
    if action in ("approve", "approveBond", "clearApproval"):
        asset = address(step["to"])
        amount = uint(p["allowance"])
        _check(asset == p["asset"] and args == (spender, amount))
        field = "bondToken" if action == "approveBond" else "token"
        _check(hexdata(body["intent"].get(field, asset), 20) == asset)
        if action == "approveBond":
            order = p["order"]
            _check(
                asset == order["bondToken"]
                and amount == order["bondRequired"]
                and owner == order["contractor"]
            )
        return asset, owner, spender, amount
    if action not in ("create", "fund", "increasePrice", "accept", "increaseBond"):
        return None
    order = p["initial"] if action == "create" else p["order"]
    bond = action in ("accept", "increaseBond")
    field = "bondToken" if bond else "token"
    asset = hexdata(order[field], 20)
    _check(hexdata(body["intent"].get(field, asset), 20) == asset)
    _check(p.get("asset", asset) == asset)
    _check(owner == order["contractor" if bond else "client"])
    if action == "create":
        amount = uint(p["gross"])
        _check(args[0][0] == asset and amount == (args[1] if len(args) == 2 else 0))
    elif action == "accept":
        amount = uint(order["bondRequired"])
    else:
        amount = uint(p["increment"])
        _check(amount == args[-1])
    _check(step["valueWei"] == (amount if asset == ZERO else 0))
    return None if asset == ZERO else (asset, owner, spender, amount)


def _allowance(read, body, args, rc, result):
    """Keep the receipt-block effect separate from the latest common observation.

    An outstanding approved amount may still be needed by a subsequent step.
    The flag is an exit obligation, never permission to revoke or retry.
    """
    subject = _allowance_subject(body, args)
    if subject is None:
        return
    asset, owner, spender, amount = subject
    action, height = body["action"], result["block"]
    current = result["observedAtBlock"]
    evidence = dict(
        asset=asset,
        owner=owner,
        spender=spender,
        before=None,
        after=None,
        current=None,
        currentBlock=current,
    )
    result["allowance"] = evidence
    for key, block in (("current", current), ("after", height), ("before", height - 1)):
        # Preserve the other independently available observations on missing data.
        try:
            evidence[key] = _word(
                read,
                asset,
                "allowance",
                ["address", "address"],
                [owner, spender],
                hex(block),
            )
        except Exception:
            continue
    before, after, latest = evidence["before"], evidence["after"], evidence["current"]
    if latest is not None and latest > 0:
        result["needsAllowanceClear"] = True
    _check(None not in (before, after, latest))
    _check(current != height or latest == after)
    if rc["status"] == "0x0" or (not amount and action != "clearApproval"):
        _check(before == after)
    elif action in ("approve", "approveBond", "clearApproval"):
        _check(before == uint(body["preview"]["previousAllowance"]) and after == amount)
        _check(action == "clearApproval" or before == 0)
    else:
        _check(before == amount and after == 0)


def _assets(read, body, rc, result):
    """Reconcile native, token and credit changes independently."""
    p, step = body["preview"], body["step"]
    action, who = body["action"], step["sender"]
    tag = rc["blockNumber"]
    previous = hex(_number(tag) - 1)
    success = rc["status"] == "0x1"
    amount = step["valueWei"] if success else 0
    changes = Counter({ZERO: -amount})
    credits = Counter()
    if success:
        if action == "withdraw":
            asset, value = p["asset"], uint(p["withdrawable"])
            changes[asset] += value
            credits[asset, who] -= value
        elif action in ("create", "increasePrice", "fund", "increaseBond", "accept"):
            order = p["initial"] if action == "create" else p["order"]
            bond = action in ("increaseBond", "accept")
            asset = order["bondToken" if bond else "token"]
            value = (
                p["gross"]
                if action == "create"
                else order["bondRequired"] if action == "accept" else p["increment"]
            )
            _check((uint(value) if asset == ZERO else 0) == amount)
            if asset != ZERO:
                changes[asset] -= value
        else:
            _check(amount == 0)
        for log in rc["logs"]:
            if log["address"] == p["nesp"] and log["topics"][:1] == [CREDIT]:
                token, value, kind = decode(
                    ["address", "uint256", "uint8"], raw(log["data"])
                )
                (owner,) = decode(["address"], raw(log["topics"][2], 32))
                _check(kind <= 4)
                credits[token, owner] += value
                result.setdefault("credits", []).append(
                    dict(asset=token, recipient=owner, kind=kind, amount=value)
                )
    changes[ZERO] -= result["feeWei"]
    for token, delta in changes.items():
        if token == ZERO:
            pre, post = (
                _number(read("eth_getBalance", who, h)) for h in (previous, tag)
            )
            result.update(
                beforeWei=pre,
                afterWei=post,
                exitReserveMet=post >= body["exitReserveWei"],
            )
        else:
            pre, post = (
                _word(read, token, "balanceOf", ["address"], [who], h)
                for h in (previous, tag)
            )
        _check(post - pre == delta)
    for (token, owner), delta in credits.items():
        pre, post = (
            _word(
                read,
                p["nesp"],
                "withdrawableOf",
                ["address", "address"],
                [token, owner],
                h,
            )
            for h in (previous, tag)
        )
        _check(post - pre == delta)


def _code_hash(read, who, tag):
    from .market.listings import digest

    code = raw(read("eth_getCode", who, tag))
    _check(code)
    return digest(code)


def _authority(read, config, step, rc, result):
    who, action = step["sender"], step["action"]
    tag = rc["blockNumber"]
    prev = hex(_number(tag) - 1)
    before, after = (
        _number(read("eth_getTransactionCount", who, h)) for h in (prev, tag)
    )
    _check(before == uint(step["nonce"], 64) and after <= result["nonceNow"])
    old, new = (read("eth_getCode", who, h) for h in (prev, tag))
    result.update(nonceBefore=before, nonceAfter=after)
    if after == result["nonceNow"]:
        _check(read("eth_getCode", who, hex(result["observedAtBlock"])) == new)
    if action not in (*_AUTH, "accept"):
        _check(old == new == "0x" and after == before + 1)
        return
    helper = address(config["delegate"])
    marker = "0xef0100" + helper[2:]
    if action in ("delegate", "accept"):
        for at in (prev, tag):
            _check(_code_hash(read, helper, at) == config["delegateHash"])
    if action == "accept":
        _check(old == new == marker and step["to"] == who and after == before + 1)
        return
    target = helper if action == "delegate" else ZERO
    _check(step["to"] == address(config["executor"]) and step["to"] != who)
    _check(
        step["authorizationTarget"] == target
        and step["authorizationNonce"] == before + 1
    )
    _check(all(read("eth_getCode", step["to"], h) == "0x" for h in (prev, tag)))
    _check(step["valueWei"] == 0 and step["data"] == "0x" and not rc["logs"])
    _check(old == ("0x" if action == "delegate" else marker))
    applied = after == before + 2 and new == ("0x" if target == ZERO else marker)
    # The authorization can survive a revert of the outer call.
    _check(applied or (rc["status"] == "0x0" and after == before + 1 and old == new))
    result["authorizationApplied"] = applied


def _intent(c, body):
    s, p = body["step"], body["preview"]
    chain = uint(c["chainId"])
    check_version(c)
    _check(
        chain in ENDPOINTS and {c["rpc"], c["secondaryRpc"]} == set(ENDPOINTS[chain])
    )
    _check(body["scope"] == scope(c))
    _check(not c.get("local") and not c.get("testFixture"))
    _check(
        uint(p["version"]) == 36 and chain == uint(s["chainId"]) == uint(p["chainId"])
    )
    _check(not any(c.get(k) for k in ("offlineRecords", "softwareOnly", "memory")))
    _check(p["nesp"] == c["nesp"] and p["proxy"] == c["proxy"])
    _check(s["action"] == p["action"] == body["action"])
    _check(
        address(s["sender"]) == c["wallet"] == s["payer"] == s["actor"] == p["wallet"]
    )
    _check(
        p["calls"] == [dict(to=s["to"], data=s["data"], value=hex(uint(s["valueWei"])))]
    )
    _check(s.get("broadcaster") == "ows")
    _check((s["action"] in _AUTH) == (s["authorizationTarget"] is not None))
    _check(p.get("authorizationTarget") == s["authorizationTarget"])
    if s["action"] not in _AUTH:
        _check(s["authorizationNonce"] is None)
    # The adapter's pure shape checker validates the original selector and fields.
    # Expiry gates issuance only. A historical debit remains observable after expiry.
    from .wallet import _step

    args = _step(c, {k: v for k, v in s.items() if k != "expiresAt"})
    return s, args


def _business(read, body, receipt, result):
    from .journal import effects

    observed = effects(read, body, receipt)
    if observed is not None:
        result["agentId" if body["action"] == "registerIdentity" else "orderId"] = (
            observed
        )
    if body["action"] == "retryBurn":
        (log,) = [
            x
            for x in receipt["logs"]
            if x["address"] == body["step"]["to"]
            and x["topics"][0] in (PENDING, DELIVERED)
        ]
        delivered = log["topics"][0] == DELIVERED
        amount = int.from_bytes(raw(log["data"], 32), "big")
        result["burn"] = dict(
            asset=body["preview"]["asset"],
            fromBond=body["preview"]["fromBond"],
            pending=0 if delivered else amount,
            sent=amount if delivered else 0,
            delivered=delivered,
            event="BurnDelivered" if delivered else "BurnPending",
        )


def reconcile(config, read, second, body, txid):
    """Observe a reserved request. Never release an unknown outcome."""
    from .journal import matches, recover_hash

    out = dict(
        state="unknown", needsClear=None, needsAllowanceClear=None, finality="unknown"
    )
    try:
        if txid is not None:
            txid = out["txHash"] = hexdata(txid, 32)
            _check(int(txid, 16) != 0)
        step, args = _intent(config, body)
        sender = step["sender"]
        _check(callable(read) and callable(second) and read is not second)
        pair = _Pair((read, second), config["chainId"])
        heads = pair.heads()
        final, safe, latest = map(min, zip(*heads))
        for h in set((final, safe, latest)):
            pair.block(h)
        out.update(
            finalizedThrough=final,
            safeThrough=safe,
            observedAtBlock=latest,
            observedBlockHash=pair.headers[latest][1],
        )
        code = hexdata(pair("eth_getCode", sender, hex(latest)))
        marker = "0xef0100" + config["delegate"][2:] if config.get("delegate") else None
        out.update(
            delegated=code != "0x",
            needsClear=code == marker,
            unexpectedCode=code not in ("0x", marker),
            nonceNow=_number(pair("eth_getTransactionCount", sender, hex(latest))),
        )
        if txid is None:
            ids = [recover_hash(source, body) for source in pair.readers]
            _check(ids[0] and ids[0] == ids[1])
            txid = out["txHash"] = hexdata(ids[0], 32)
        txs = [r("eth_getTransactionByHash", txid) for r in pair.readers]
        _check(all(t and t["hash"] == txid and matches(t, step) for t in txs))
        if step["authorizationTarget"] is not None:
            for t in txs:
                (auth,) = t["authorizationList"]
                if "authority" in auth:
                    _check(auth["authority"] == sender)
        receipts = [r("eth_getTransactionReceipt", txid) for r in pair.readers]
        if all(rc is None for rc in receipts):
            out["state"] = "pending"
            return out
        rc, other = (_receipt(r, t, step, txid) for r, t in zip(receipts, txs))
        _check(rc == other and rc["status"] in ("0x1", "0x0"))
        height = _number(rc["blockNumber"])
        _check(0 < height <= latest)
        anchor = _number(body["preview"]["block"])
        _check(anchor < height)
        pair.block(anchor)
        _check(pair.headers[anchor][1] == body["preview"]["blockHash"])
        _check(pair.headers[anchor][4] == uint(body["preview"]["observedAt"]))
        pair.block(height - 1)
        blocks = pair.block(height)
        pos = _number(rc["transactionIndex"])
        for block in blocks:
            _check(
                block["hash"] == rc["blockHash"]
                and block["transactions"][pos] == txid
                and block["transactions"].count(txid) == 1
            )
        _check(blocks[0]["transactions"] == blocks[1]["transactions"])
        _check(
            pair.headers[height][4]
            >= pair.headers[height - 1][4]
            >= pair.headers[anchor][4]
        )
        out.update(
            block=height,
            blockHash=rc["blockHash"],
            transactionIndex=pos,
            receiptStatus=_number(rc["status"]),
            finality="safe" if safe >= height else "included",
        )
        if height <= final:
            out["state"] = "unverified"
        # Preserve independent reads even if an allowance or cost check fails.
        allowance_ok = True
        try:
            _allowance(pair, body, args, rc, out)
        except Exception:
            allowance_ok = False
        out.update(_cost(pair, step, rc, blocks, receipts))
        if height > final:
            _check(allowance_ok)
            pair.finish(heads, final, height, latest)
            out["state"] = "pending"
            return out
        # Only mark an observation final after both readers reconfirm the anchors.
        _authority(pair, config, step, rc, out)
        _assets(pair, body, rc, out)
        _check(allowance_ok)
        _limits(body, out)
        _check(out["exitReserveMet"])
        _check(
            out["beforeWei"]
            >= step["valueWei"]
            + body["feeBounds"]["totalMaxWei"]
            + body["exitReserveWei"]
        )
        business = {}
        if rc["status"] == "0x0":
            _check(not rc["logs"])
            state = "reverted"
        else:
            _business(pair, body, rc, business)
            state = "confirmed"
        pair.finish(heads, anchor, height - 1, height, safe, final, latest)
        if "allowance" in out:
            out["needsAllowanceClear"] = out["allowance"]["current"] > 0
        out.update(
            business,
            state=state,
            finality="finalized",
            finalizedHash=pair.headers[final][1],
            finalizedRoot=pair.headers[final][2],
        )
    except Exception:
        # Only surface the hash and public observations.
        out["reason"] = "Incomplete or conflicting reconciliation. Do not resubmit."
    return out
