"""TEST reader for one explicit #36 deployment and an allowlist of synthetic orders."""

from collections import defaultdict
import json

from ravenport.market.discovery import IMPL_SLOT
from ravenport.market.listings import address, calldata, digest, hexdata

from ..collect import _block, _log, _receipts
from ..logs import ZERO, binary, hx, number
from .abi import SINK, CORE_HASH, NAMES, TYPES, event, require, unpack
from .order import replay

U, A = "uint256", "address"


def _scope(data):
    required = {
        "chainId",
        "core",
        "proxy",
        "implementation",
        "recipient",
        "proxyHash",
        "implementationHash",
        "fromBlock",
        "toBlock",
        "orderIds",
    }
    require(
        required <= data.keys() <= required | {"blockHash", "coreHash"},
        "unknown or incomplete scope",
    )
    s = {k: number(data[k]) for k in ("chainId", "fromBlock", "toBlock")}
    require(
        s["chainId"] in (31337, 84532, 8453) and s["fromBlock"] <= s["toBlock"],
        "chain or range",
    )
    s.update(
        {k: address(data[k]) for k in ("core", "proxy", "implementation", "recipient")}
    )
    require(
        len({s[k] for k in ("core", "proxy", "implementation", "recipient")}) == 4,
        "role overlap",
    )
    for k in ("proxyHash", "implementationHash"):
        s[k] = hexdata(data[k], 32)
    s["coreHash"] = hexdata(data.get("coreHash", CORE_HASH), 32)
    require(s["coreHash"] == CORE_HASH, "unexpected core version")
    require(
        type(data["orderIds"]) is list and data["orderIds"],
        "explicit TEST order IDs required",
    )
    ids = [number(oid) for oid in data["orderIds"]]
    require(
        0 < min(ids) and max(ids) < 2**256 and len(ids) == len(set(ids)),
        "invalid order selection",
    )
    s["orderIds"] = sorted(ids)
    return s


def _call(rpc, address_, tag, outputs, sig, *args):
    types = sig.split("(")[1][:-1].split(",") if args else []
    tx = {"to": address_, "data": calldata(sig, types, args)}
    return unpack(outputs, binary(rpc("eth_call", tx, tag)))


def _pins(rpc, s, tag):
    proxy = s["proxy"]
    for key in ("core", "proxy", "implementation"):
        code = binary(rpc("eth_getCode", s[key], tag))
        require(code and digest(code) == s[key + "Hash"], key + " runtime mismatch")
    require(_call(rpc, s["core"], tag, [U], "VERSION()")[0] == 36, "wrong core VERSION")
    require(
        _call(rpc, s["core"], tag, [A], "BURN_SINK()")[0] == SINK,
        "wrong burn destination",
    )
    word = rpc("eth_getStorageAt", proxy, IMPL_SLOT, tag)
    require(
        unpack([A], binary(word, 32))[0] == s["implementation"], "wrong implementation"
    )
    require(_call(rpc, proxy, tag, [A], "nesp()")[0] == s["core"], "wrong active core")


def _order(rpc, s, oid):
    tag = hex(s["toBlock"])

    def core(outputs, name):
        return _call(rpc, s["core"], tag, outputs, name + "(uint256)", oid)

    def market(outputs, name):
        return _call(
            rpc, s["proxy"], tag, outputs, name + "(address,uint256)", s["core"], oid
        )

    reg = market(["bytes32", A, "bool", U], "registration")
    order = dict(zip(NAMES, core(TYPES, "getOrder"), strict=True))
    burns = [
        tuple(
            _call(
                rpc,
                s["core"],
                tag,
                [U],
                name + "(uint256,address,bool)",
                oid,
                asset,
                leg,
            )[0]
            for name in ("pendingBurn", "sentBurn")
        )
        for leg, asset in ((False, order["tokenAddr"]), (True, order["bondToken"]))
    ]
    exposure = {
        name: hx(
            _call(
                rpc,
                s["core"],
                tag,
                ["bytes32"],
                "exposureHash(uint256,bool)",
                oid,
                side,
            )[0]
        )
        for name, side in (("price", False), ("bond", True))
    }
    return dict(
        order=order,
        burnBalances=burns,
        exposureHashes=exposure,
        phase=core(["uint8"], "phaseOf")[0],
        termsHash=hx(core(["bytes32"], "termsHash")[0]),
        proposal=core([A, U, U], "getProposal"),
        registration=(hx(reg[0]), *reg[1:]),
        policy=market([A, "uint16", U], "feePolicy"),
    )


def _events(rpc, s, step):
    """Require the full interval. An omitted failed retry leaves balances unchanged."""
    emitters = [s["core"], s["proxy"]]
    chain, start, end = s["chainId"], s["fromBlock"], s["toBlock"]
    seen, hashes, rows = set(), set(), []
    previous, previous_time = None, 0

    def same_chain(row):
        require(number(row.get("chainId", chain)) == chain, "foreign evidence")

    def receipt(method, tx):
        require(tx not in seen, "duplicate receipt")
        seen.add(tx)
        rc = rpc(method, tx)
        require(isinstance(rc, dict), "missing receipt")
        same_chain(rc)
        for item in rc["logs"]:
            same_chain(item)
        return rc

    for lo in range(start, end + 1, step):
        hi = min(end, lo + step - 1)
        positions = {}
        query = dict(address=emitters, fromBlock=hex(lo), toBlock=hex(hi))
        for raw in rpc("eth_getLogs", query):
            same_chain(raw)
            log = _log(raw)
            height = log["blockNumber"]
            require(log["address"] in emitters and lo <= height <= hi, "unexpected log")
            key = (height, log["logIndex"])
            require(positions.setdefault(key, log) == log, "log position conflict")
        for height in range(lo, hi + 1):
            block = _block(rpc, height)
            same_chain(block)
            current = hexdata(block["hash"], 32)
            require(current not in hashes, "repeated block hash")
            hashes.add(current)
            if previous is not None:
                require(
                    hexdata(block["parentHash"], 32) == previous, "conflicting parent"
                )
            previous = current
            timestamp = number(block["timestamp"])
            require(
                previous_time <= timestamp <= s["timestamp"], "noncanonical event clock"
            )
            previous_time = timestamp
            for log in _receipts(receipt, block, emitters):
                key = (height, log["logIndex"])
                require(positions.pop(key, None) == log, "receipt event mismatch")
                item = event(log, s["core"], timestamp)
                if item:
                    rows.append(item)
        require(not positions, "missing matching receipt")
    require(
        previous == s["blockHash"] and previous_time == s["timestamp"],
        "conflicting cutoff header",
    )
    return rows


def _cash(rpc, s, rows, orders):
    """Balance readings are per wallet and asset. Never assign a withdrawal to one order."""
    ids, core = set(s["orderIds"]), s["core"]
    wallets, assets = set(), set()
    for detail in orders:
        o = detail["order"]
        for key in ("client", "contractor", "feeRecipient"):
            if o[key] != ZERO:
                wallets.add((o[key], o["tokenAddr"]))
        wallets.add((o["client"], o["bondToken"]))
        if o["contractor"] != ZERO:
            wallets.add((o["contractor"], o["bondToken"]))
        assets.update([o["tokenAddr"], o["bondToken"]])
    before = s["fromBlock"] - 1
    if before >= 0:
        prior = binary(rpc("eth_getCode", core, hex(before)))
        require(not prior or digest(prior) == CORE_HASH, "previous core mismatch")
    else:
        prior = b""

    def opening(sig, *args):
        return _call(rpc, core, hex(before), [U], sig, *args)[0] if prior else 0

    def closing(sig, *args):
        return _call(rpc, core, hex(s["toBlock"]), [U], sig, *args)[0]

    accounts = []
    pools = []
    for who, asset in sorted(wallets):
        sig = "withdrawableOf(address,address)"
        initial = value = opening(sig, asset, who)
        selected = other = withdrawn = 0
        withdrawals = []
        for e in rows:
            a = e["args"]
            if a.get("to") != who or a.get("tokenAddr") != asset:
                continue
            if e["event"] == "BalanceCredited":
                if a["orderId"] in ids:
                    selected += a["amount"]
                else:
                    other += a["amount"]
                value += a["amount"]
            elif e["event"] == "BalanceWithdrawn":
                require(value == a["amount"] > 0, "withdrawal amount mismatch")
                withdrawn += value
                value = 0
                withdrawals.append(e)
        require(value == closing(sig, asset, who), "account mismatch")
        accounts.append(
            dict(
                wallet=who,
                asset=asset,
                opening=initial,
                testCredits=selected,
                otherCredits=other,
                withdrawnInRange=withdrawn,
                withdrawals=withdrawals,
                withdrawable=value,
            )
        )
    for asset in sorted(assets):
        sig = "donationBalance(address)"
        initial = value = opening(sig, asset)
        test = other = withdrawn = 0
        for e in rows:
            a = e["args"]
            if a.get("tokenAddr") != asset:
                continue
            if e["event"] == "PoolCredited":
                require(a["policy"] == 1, "unsupported pool policy")
                value += a["amount"]
                if a["orderId"] in ids:
                    test += a["amount"]
                else:
                    other += a["amount"]
            elif e["event"] == "DonationWithdrawn":
                value -= a["amount"]
                withdrawn += a["amount"]
                require(value >= 0, "pool underflow")
        require(value == closing(sig, asset), "pool mismatch")
        pools.append(
            dict(
                policy=1,
                asset=asset,
                opening=initial,
                testCredits=test,
                otherCredits=other,
                withdrawnInRange=withdrawn,
                balance=value,
            )
        )
    return accounts, pools


def read(rpc, scope, *, chunk_size=500):
    """Read a fixed-block, TEST-only #36 report. Raise on contradictions or missing state."""
    require(type(chunk_size) is int and chunk_size > 0, "bad chunk size")
    s = _scope(scope)
    require(number(rpc("eth_chainId")) == s["chainId"], "wrong chain")
    cutoff, start = s["toBlock"], s["fromBlock"]
    block = _block(rpc, cutoff)
    now = number(block["timestamp"])
    s["blockHash"] = hexdata(block["hash"], 32)
    require(
        s["blockHash"] == hexdata(scope.get("blockHash", block["hash"]), 32),
        "cutoff pin mismatch",
    )
    _pins(rpc, s, hex(cutoff))
    # Both pre-existing and in-range proxy deployments are supported. A current
    # pin alone does not authenticate logs emitted by an earlier implementation.
    deployed = False
    if start:
        prior_code = binary(rpc("eth_getCode", s["proxy"], hex(start - 1)))
        if prior_code:
            _pins(rpc, s, hex(start - 1))
            deployed = True
    paused = False
    if start and binary(rpc("eth_getCode", s["core"], hex(start - 1))):
        paused = _call(rpc, s["core"], hex(start - 1), ["bool"], "paused()")[0]
    events = _events(rpc, dict(s, timestamp=now), chunk_size)
    grouped = defaultdict(list)
    ids = set(s["orderIds"])
    for e in events:
        a = e["args"]
        if e["event"] == "PauseExecuted":
            paused = a["state"]
        if e["event"] == "Upgraded":
            require(a["implementation"] == s["implementation"], "unsupported upgrade")
            deployed = True
        if e["address"] == s["proxy"]:
            require(deployed, "unverified proxy history")
        if a.get("orderId") in ids:
            require(a.get("nesp", s["core"]) == s["core"], "historical core conflict")
            if paused and e["event"] in (
                "OrderCreated",
                "EscrowDeposited",
                "BondDeposited",
            ):
                raise ValueError("inflow while paused")
            grouped[a["orderId"]].append(e)
    require(
        paused == _call(rpc, s["core"], hex(cutoff), ["bool"], "paused()")[0],
        "pause history",
    )
    orders = [
        replay(s, oid, _order(rpc, s, oid), grouped[oid], now, paused=paused)
        for oid in s["orderIds"]
    ]
    accounts, pools = _cash(rpc, s, events, orders)
    reread = _block(rpc, cutoff)
    require(
        hexdata(reread["hash"], 32) == s["blockHash"]
        and number(reread["timestamp"]) == now
        and number(rpc("eth_chainId")) == s["chainId"],
        "cutoff changed",
    )
    return dict(
        name="TEST Ravenport #36",
        scope=s,
        version=36,
        burnSink=SINK,
        timestamp=now,
        paused=paused,
        orders=orders,
        accounts=accounts,
        pools=pools,
        events=[e for e in events if e["args"].get("orderId") in ids],
        organic=False,
        reputationEligible=False,
        finalized=None,
        productionAuthorized=False,
    )


def query(rpc, scope, *, order=None, compare=None, chunk_size=500):
    """Project one composite order key out of an explicit TEST allowlist, or read the list."""
    selected = dict(scope)
    if order is not None:
        s = _scope(scope)
        chain, proxy, core, oid = order
        require(
            (number(chain), address(proxy), address(core))
            == (s["chainId"], s["proxy"], s["core"]),
            "order outside the trusted route",
        )
        require(
            number(oid) in s["orderIds"], "order outside the approved TEST selection"
        )
        selected["orderIds"] = [number(oid)]
    report = read(rpc, selected, chunk_size=chunk_size)
    if compare is not None:
        require(compare is not rpc, "same reader supplied twice")
        require(
            report == read(compare, selected, chunk_size=chunk_size),
            "endpoint mismatch",
        )
        report["comparison"] = "Two matching endpoint observations"
    return report


def report_logs(scope, headers, receipts, states):
    """Replay complete local receipts plus RPC return data. There is no transport fallback."""
    s = _scope(scope)
    require("blockHash" in scope, "archive requires a pinned cutoff")
    blocks, txs, calls = {}, {}, {}
    for header in headers:
        h = number(header["number"])
        require(h not in blocks, "duplicate header")
        blocks[h] = header
    start, end = s["fromBlock"], s["toBlock"]
    if start - 1 in blocks:
        parent = blocks.pop(start - 1)
        require(
            start in blocks
            and number(parent.get("chainId", s["chainId"])) == s["chainId"]
            and hexdata(blocks[start]["parentHash"], 32) == hexdata(parent["hash"], 32)
            and number(parent["timestamp"]) <= number(blocks[start]["timestamp"]),
            "invalid archive parent",
        )
    require(
        len(blocks) == end - start + 1 and all(start <= h <= end for h in blocks),
        "incomplete archive",
    )
    for rc in receipts:
        tx = hexdata(rc["transactionHash"], 32)
        require(tx not in txs, "duplicate transaction")
        txs[tx] = rc
    require(
        set(txs)
        == {hexdata(tx, 32) for h in blocks.values() for tx in h["transactions"]},
        "receipt set mismatch",
    )

    def key(method, params):
        return method, json.dumps(params, sort_keys=True, allow_nan=False)

    for observation in states:
        method = observation["method"]
        require(
            method in ("eth_chainId", "eth_call", "eth_getStorageAt", "eth_getCode"),
            "unknown observation",
        )
        k = key(method, observation["params"])
        result = observation["result"]
        require(
            type(result) is str and calls.setdefault(k, result) == result,
            "conflicting state",
        )

    def archived(method, *args):
        if method == "eth_getBlockByNumber":
            return blocks[number(args[0])]
        if method == "eth_getTransactionReceipt":
            return txs[args[0]]
        if method == "eth_getLogs":
            (q,) = args
            return [
                log
                for receipt in txs.values()
                for log in receipt["logs"]
                if hexdata(log["address"], 20) in q["address"]
                and number(q["fromBlock"])
                <= number(log["blockNumber"])
                <= number(q["toBlock"])
            ]
        k = key(method, args)
        require(k in calls, "missing state observation")
        return calls[k]

    return dict(
        read(archived, scope),
        evidence="TEST supplied headers, receipts and state observations",
    )
