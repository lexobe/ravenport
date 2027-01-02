"""Reviewable v36 log coverage. Only empty settled pages can avoid an RPC.

The reviewer's independently rebuilt digest belongs to the existing release
scope. Never accept an appendix or digest from a listing. No implicit warmup.
"""

from contextlib import contextmanager
from .market.discovery import PUBLISHED
from .market.listings import require, address, hexdata, uint
from .port import BOUND

WIDTH = 200
EMPTY = "empty"
ACTIVE = "read"


def _check(ok):
    require(ok, "Inconsistent finalized history. Stop and recheck the original range.")


def _route(c):
    from .common import reader_endpoints

    _check(uint(c["chainId"]) == 84532 and c.get("network") == "base-sepolia")
    _check(uint(c["version"]) == uint(c["protocol"]) == 36)
    return dict(
        chain=84532,
        version=36,
        endpoints=list(reader_endpoints(c)),
        start=uint(c["fromBlock"]),
        proxy=address(c["proxy"]),
        runtime=hexdata(c["runtimeKeccak256"]["proxy"], 32),
    )


def _observe(block, seen):
    from .public_receipt import _number

    height = _number(block["number"])
    stamp = [height] + [
        hexdata(block[k], 32) for k in ("hash", "stateRoot", "receiptsRoot")
    ]
    _check(all(int(value, 16) for value in stamp[1:]))
    _check(seen.setdefault(height, stamp) == stamp)
    return stamp


def _header(r, height, seen):
    stamp = _observe(r("eth_getBlockByNumber", hex(height), False), seen)
    _check(stamp[0] == height)
    return stamp


def _anchors(r, route, end, seen):
    from .port import digest, raw

    start = route["start"]
    _check(0 < start <= end and r("eth_chainId") == hex(84532))
    tip = r("eth_getBlockByNumber", "finalized", False)
    final = _observe(tip, seen)[0]
    _check(final >= end)
    roots = [_header(r, h, seen) for h in (start, end)]
    _check(r("eth_getCode", route["proxy"], hex(start - 1)) == "0x")
    for h in (start, end):
        code = raw(r("eth_getCode", route["proxy"], hex(h)))
        _check(code and digest(code) == route["runtime"])
    return roots, final


def _ranges(start, end):
    for lo in range(start, end + 1, WIDTH):
        yield lo, min(end, lo + WIDTH - 1)


def _equal_views(left, right):
    from .common import canonical

    _check(canonical(left) == canonical(right))


def collect(c, end, readers):
    """Explicit pre-window pass with existing, source-labelled readers in endpoint order."""
    from .common import digest

    route = _route(c)
    _check(len(readers) == 2 and readers[0] is not readers[1])
    _check([r.history_host for r in readers] == route["endpoints"])
    _check(not any(k in c for k in ("historyPrefix", "historyDigest")))
    _check(all(not hasattr(reader, "history_window") for reader in readers))
    end = uint(end)
    seen = {}
    before = [_anchors(r, route, end, seen) for r in readers]
    _equal_views(before[0][0], before[1][0])
    pages = []
    for lo, hi in _ranges(route["start"], end):
        query = dict(
            address=route["proxy"],
            topics=[[PUBLISHED, BOUND]],
            fromBlock=hex(lo),
            toBlock=hex(hi),
        )
        batches = [r("eth_getLogs", query) for r in readers]
        for rows in batches:
            _check(type(rows) is list)
            for row in rows:
                _check(
                    row["address"] == route["proxy"]
                    and row["removed"] is False
                    and lo <= int(row["blockNumber"], 16) <= hi
                    and row["topics"][0] in (PUBLISHED, BOUND)
                )
        _equal_views(*batches)
        pages.append([lo, hi, EMPTY if not batches[0] else ACTIVE, digest(batches[0])])
    for r, (roots, tip) in zip(readers, before):
        current, final = _anchors(r, route, end, seen)
        _check(current == roots and final >= tip)
    return dict(route=route, end=end, roots=before[0][0], pages=pages)


def attach(read, config, *, source=None):
    """Only the three full-range discovery paths opt in. Other queries never use this."""
    from .common import digest

    read.history_host = config["rpc"] if source is None else source
    if "historyPrefix" not in config and "historyDigest" not in config:
        return read
    route = _route(config)
    _check(read.history_host in route["endpoints"])
    prefix = config.get("historyPrefix")
    _check(type(prefix) is dict and set(prefix) == {"route", "end", "roots", "pages"})
    _check(digest(prefix) == config.get("historyDigest"))
    _equal_views(route, prefix["route"])
    end = uint(prefix["end"])
    _check(end >= route["start"] and type(prefix["pages"]) is list)
    _check(len(prefix["pages"]) == (end - route["start"]) // WIDTH + 1)
    empty = set()
    active = {}
    for (lo, hi), page in zip(_ranges(route["start"], end), prefix["pages"]):
        _check(type(page) is list and len(page) == 4)
        _equal_views([lo, hi], page[:2])
        _check(
            page[2] in (EMPTY, ACTIVE)
            and type(page[3]) is str
            and len(page[3]) == 64
            and all(ch in "0123456789abcdef" for ch in page[3])
        )
        _check((page[2] == EMPTY) == (page[3] == digest([])))
        if page[2] == EMPTY:
            empty.add(lo)
        else:
            active[lo] = (hi, page[3])
    from copy import deepcopy

    read.history_window = (
        route,
        end,
        deepcopy(prefix["roots"]),
        frozenset(empty),
        active,
    )
    return read


@contextmanager
def window(read, cutoff, snapshot_hash):
    """Recheck the same host and both boundary roots before and after successful consumption."""
    state = getattr(read, "history_window", None)
    if state is None:
        yield read
        return
    route, end, roots, empty, active = state
    start = route["start"]
    top = int(cutoff, 16)
    _check(top >= end)
    headers = {}
    actual, tip = _anchors(read, route, end, headers)
    _equal_views(actual, roots)
    last = _header(read, top, headers)
    _check(last[1] == snapshot_hash)
    checked = {}
    if top == end:
        _equal_views(last, roots[1])

    def covered(method, *args):
        if method != "eth_getLogs" or len(args) != 1:
            return read(method, *args)
        q = args[0]
        if (
            set(q) != {"address", "topics", "fromBlock", "toBlock"}
            or q["address"] != route["proxy"]
            or not q["topics"]
            or q["topics"][0] not in (PUBLISHED, BOUND)
        ):
            return read(method, *args)
        lo, hi = int(q["fromBlock"], 16), int(q["toBlock"], 16)
        _check(start <= lo <= hi <= top)
        out = []
        seen = set()
        while lo <= hi:
            base = start + ((lo - start) // WIDTH) * WIDTH
            stop = min(hi, base + WIDTH - 1, end) if lo <= end else hi
            if lo > end or base not in empty:
                rows = read(method, {**q, "fromBlock": hex(lo), "toBlock": hex(stop)})
                _check(type(rows) is list)
                if lo <= end:
                    if base not in checked:
                        upper, expected = active[base]
                        page = read(
                            "eth_getLogs",
                            dict(
                                address=route["proxy"],
                                topics=[[PUBLISHED, BOUND]],
                                fromBlock=hex(base),
                                toBlock=hex(upper),
                            ),
                        )
                        from .common import digest

                        _check(type(page) is list and digest(page) == expected)
                        checked[base] = page
                    matched = [
                        row
                        for row in checked[base]
                        if lo <= int(row["blockNumber"], 16) <= stop
                        and row["topics"][: len(q["topics"])] == q["topics"]
                    ]
                    _equal_views(rows, matched)
                for row in rows:
                    key = row["blockHash"], row["logIndex"]
                    _check(
                        key not in seen
                        and not row["removed"]
                        and lo <= int(row["blockNumber"], 16) <= stop
                    )
                    seen.add(key)
                    out.append(row)
            lo = stop + 1
        return out

    yield covered
    _equal_views(_header(read, top, headers), last)
    after, final = _anchors(read, route, end, headers)
    _check(final >= tip)
    _equal_views(after, roots)
