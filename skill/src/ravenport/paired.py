"""Explicit, read-only Base Sepolia profile. No sender or implicit fallback."""

from contextlib import contextmanager
import http.client
from .market.listings import parse, require, uint
from .common import canonical, scope
from .history import _observe, attach
from .read_budget import HOST, budget_batch, _prepare

PROFILE = "base-sepolia-tenderly-v1"
PAIR = ("https://sepolia.base.org", "https://" + HOST)


def check(c):
    require(
        "executionProfile" not in c
        and c["readerProfile"] == PROFILE
        and uint(c["chainId"]) == 84532
        and c.get("network") == "base-sepolia"
        and uint(c.get("version")) == uint(c.get("protocol")) == 36
        and (c.get("rpc"), c.get("secondaryRpc")) == PAIR
        and not any(
            c.get(k) for k in ("local", "testFixture", "offlineRecords", "softwareOnly")
        )
        and "readerPin" not in c
        and "readPin" not in c,
        "Expected the complete ordered read-only profile",
    )


def review(c):
    check(c)
    # Validate attached evidence without creating a connection.
    attach(lambda *args: None, c)
    return dict(
        readerProfile=PROFILE,
        readScope=scope(c),
        sources=list(PAIR),
        historyDigest=c.get("historyDigest"),
        verifiedNetwork=False,
        authorized=False,
        executable=False,
    )


def _transport(items, *, transaction_lookup=False):
    """Single fixed secondary. Reject redirects, truncation and ambiguous IDs."""
    items, _ = _prepare(items)
    payload = [
        dict(jsonrpc="2.0", id=i, method=m, params=p)
        for i, (m, p) in enumerate(items, 1)
    ]
    conn = http.client.HTTPSConnection(HOST, 443, timeout=8)
    try:
        conn.request(
            "POST",
            "/",
            canonical(payload).encode(),
            {"Content-Type": "application/json"},
        )
        response = conn.getresponse()
        require(response.status == 200, "Secondary unavailable")
        headers = {}
        for name, value in response.getheaders():
            key = name.lower()
            if key.startswith("x-tdly-"):
                require(key not in headers, "Ambiguous quota headers")
                headers[key] = value
        data = response.read(8388609)
        require(len(data) <= 8388608, "Oversize read")
        rows = parse(data)
        require(type(rows) is list and len(rows) == len(items), "Incomplete batch")
        output = {}
        for row in rows:
            i = uint(row["id"])
            require(
                1 <= i <= len(items)
                and i not in output
                and row["jsonrpc"] == "2.0"
                and "error" not in row
                and "result" in row
                and (
                    row["result"] is not None
                    or (
                        transaction_lookup
                        and items[i - 1][0]
                        in ("eth_getTransactionByHash", "eth_getTransactionReceipt")
                    )
                ),
                "Invalid read response",
            )
            output[i] = row["result"]
        return [output[n] for n in range(1, len(items) + 1)], headers
    finally:
        conn.close()


_transport.host = HOST


def _lookup_transport(items):
    return _transport(items, transaction_lookup=True)


_lookup_transport.host = HOST


def lookup_transaction(method, txid):
    from .market.listings import hexdata

    require(
        method in ("eth_getTransactionByHash", "eth_getTransactionReceipt")
        and hexdata(txid, 32) == txid,
        "Only a public transaction reference is permitted",
    )
    return budget_batch([(method, [txid])], _lookup_transport)[0]


def secondary(method, *args):
    return budget_batch([(method, args)], _transport)[0]


def secondary_pages(filters):
    require(1 <= len(filters) <= 8, "Expected a bounded batch")
    return budget_batch([("eth_getLogs", [q]) for q in filters], _transport)


def readers(c):
    from .common import rpc

    check(c)
    return rpc(c), rpc(c, secondary_source=True)


def _agree(left, right):
    require(canonical(left) == canonical(right), "Inconsistent observations")
    return left


@contextmanager
def snapshot(c, sources, height=None):
    """Compare every result and bracket both sources at one common final height."""
    check(c)
    require(
        len(sources) == 2
        and sources[0] is not sources[1]
        and tuple(r.history_host for r in sources) == PAIR,
        "Two independent readers required",
    )
    seen = {}
    times = {}

    def remember(row):
        stamp = _observe(row, seen)
        from .public_receipt import _number

        stamp_time = _number(row["timestamp"])
        require(
            times.setdefault(stamp[0], stamp_time) == stamp_time,
            "Conflicting block time",
        )
        return stamp[0]

    last_tips = [0, 0]

    def final():
        result = []
        for i, r in enumerate(sources):
            require(r("eth_chainId") == hex(84532), "Wrong chain")
            height = remember(r("eth_getBlockByNumber", "finalized", False))
            require(height >= last_tips[i], "Finality regressed")
            last_tips[i] = height
            result.append(height)
        return result

    before = final()
    position = min(before) if height is None else uint(height)
    require(
        uint(c["fromBlock"]) <= position <= min(before),
        "Outside the common finalized range",
    )

    def block(n):
        blocks = [r("eth_getBlockByNumber", hex(n), False) for r in sources]
        for value in blocks:
            require(remember(value) == n, "Block height changed")
        _agree(blocks[0]["timestamp"], blocks[1]["timestamp"])
        return blocks[0]

    header = block(position)
    failed = False

    def read(method, *args):
        nonlocal failed
        require(not failed, "Observation stopped")
        try:
            if method == "eth_getBlockByNumber":
                t, full = args
                require(full is False, "Headers only")
                if t == "finalized":
                    tip = final()
                    require(
                        all(b >= a for a, b in zip(before, tip, strict=True)),
                        "Finality regressed",
                    )
                    return block(min(tip))
                n = position if t == "latest" else int(t, 16)
                require(0 <= n <= position, "Height beyond cutoff")
                return block(n)
            if method == "eth_getLogs":
                require(
                    int(args[0]["toBlock"], 16) <= position, "Log range beyond cutoff"
                )
            if method in (
                "eth_call",
                "eth_getCode",
                "eth_getBalance",
                "eth_getStorageAt",
                "eth_getTransactionCount",
            ):
                require(int(args[-1], 16) <= position, "Use an explicit height")
            return _agree(*(r(method, *args) for r in sources))
        except Exception:
            failed = True
            raise

    yield attach(read, c), header
    after = final()
    require(
        not failed and all(b >= a for a, b in zip(before, after, strict=True)),
        "Incomplete paired reads",
    )
    _agree(block(position)["timestamp"], header["timestamp"])
