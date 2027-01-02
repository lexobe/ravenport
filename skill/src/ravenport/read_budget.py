# SPDX-License-Identifier: MIT
"""Optional Base Sepolia secondary reader. No transport or credentials here.

All calls in one interpreter share a serial lane. Other processes, machines
and unrelated applications are outside this budget. The caller supplies an
explicit fixed-host HTTPS transport with an 8 MiB response cap. It must check
HTTP status and JSON-RPC IDs and errors, with no retries or redirects.
A failed observation stops this lane for the lifetime of the process.
"""
from collections import deque
from threading import RLock
import time

HOST = "base-sepolia.gateway.tenderly.co"
_CHAIN = "eth_chainId"
_UNITS = {
    "eth_chainId": 1,
    "eth_getBlockByNumber": 1,
    "eth_getCode": 1,
    "eth_getStorageAt": 1,
    "eth_getTransactionCount": 1,
    "eth_getBalance": 1,
    "eth_getLogs": 1,
    "eth_getTransactionReceipt": 1,
    "eth_getTransactionByHash": 1,
    "eth_call": 4,
    "eth_estimateGas": 4,
}
_WINDOW = 1.2
_MAX = 16
_RESPONSE = 8 * 1024 * 1024


def _require(ok):
    if not ok:
        raise ValueError("Secondary read budget unavailable")


def _limits(headers, now):
    """Both reset fields are absolute Unix timestamps in milliseconds."""
    _require(
        type(headers) is dict
        and all(
            type(k) is str and k == k.lower() and type(v) is str
            for k, v in headers.items()
        )
    )

    def number(key):
        text = headers.get("x-tdly-" + key)
        _require(
            type(text) is str
            and 0 < len(text) <= 16
            and text.isascii()
            and text.isdecimal()
        )
        return int(text)

    limit = number("limit")
    remaining = number("remaining")
    reset = number("reset-timestamp")
    daily = number("egress-limit")
    left = number("egress-remaining")
    until = number("egress-reset-timestamp")
    _require(0 < limit <= 20 and 0 <= remaining <= limit)
    _require(_RESPONSE < left <= daily <= 1_000_000_000)
    _require(10**12 <= reset < 10**13 and 10**12 <= until < 10**13)
    # Reject an implausible short reset instead of assuming fresh capacity.
    _require(abs(reset / 1000 - now) <= 2.5 and now < until / 1000)
    return limit, remaining, reset / 1000, until / 1000


def _prepare(items):
    _require(type(items) in (list, tuple) and 0 < len(items) <= _MAX)
    batch = []
    total = 0
    for item in items:
        _require(type(item) in (list, tuple) and len(item) == 2)
        method, params = item
        _require(
            type(method) is str and method in _UNITS and type(params) in (list, tuple)
        )
        _require(method != _CHAIN or not params)
        total += _UNITS[method]
        _require(total <= _MAX)
        batch.append((method, list(params)))
    return batch, total


class _Lane:
    def __init__(self, clock):
        self.clock = clock
        self.lock = RLock()
        self.active = False
        self.stopped = False
        self.limits = None
        self.last_wall = 0
        self.recent = deque()

    def _reserve(self, units):
        clock = self.clock
        tick = clock.monotonic()
        wall = clock.time()
        _require(wall >= self.last_wall)
        if self.limits is None:
            # Begin in a fresh local window. No earlier quota is assumed.
            _require(units == 1)
            clock.sleep(_WINDOW)
        else:
            limit, left, reset, until = self.limits
            ceiling = min(limit, _MAX)
            _require(units <= ceiling and wall < until)
            if self.recent:
                _require(tick >= self.recent[-1][0])
            while self.recent and self.recent[0][0] <= tick - _WINDOW:
                self.recent.popleft()
            # Wait for both the server window and the local rolling sum.
            delay = max(0, reset + 0.2 - wall) if units > left else 0
            rolling = units + sum(weight for _, weight in self.recent)
            for start, weight in self.recent:
                if rolling <= ceiling:
                    break
                rolling -= weight
                delay = max(delay, start + _WINDOW + 0.001 - tick)
            _require(wall + delay < until)
            if delay > 0:
                clock.sleep(delay)
                _require(clock.monotonic() >= tick + delay)
            now = clock.time()
            _require(wall <= now < until and (units <= left or now >= reset))
        self.last_wall = clock.time()
        _require(
            self.last_wall >= wall
            and (self.limits is None or self.last_wall < self.limits[3])
        )
        self.recent.append((clock.monotonic(), units))

    def _send(self, batch, units, transport):
        self._reserve(units)
        _require(transport.host == HOST)
        methods = tuple(method for method, _ in batch)
        values, headers = transport(batch)
        _require(type(values) is list and len(values) == len(methods))
        now = self.clock.time()
        _require(
            now >= self.last_wall and (self.limits is None or now < self.limits[3])
        )
        self.last_wall = now
        self.limits = _limits(headers, now)
        for method, value in zip(methods, values, strict=True):
            if method == _CHAIN:
                _require(value == "0x14a34")
        _require(not self.stopped)
        return values

    def read(self, items, transport):
        batch, units = _prepare(items)
        _require(callable(transport) and getattr(transport, "host", None) == HOST)
        with self.lock:
            _require(not self.stopped)
            if self.active:
                self.stopped = True
                raise ValueError("Nested secondary reads are disabled")
            self.active = True
            try:
                prefix = []
                if self.limits is None:
                    chain = self._send([(_CHAIN, [])], 1, transport)
                    if batch[0][0] == _CHAIN:
                        prefix = chain
                        batch = batch[1:]
                        units -= 1
                return prefix + (self._send(batch, units, transport) if batch else [])
            except BaseException as exc:
                self.stopped = True
                if not isinstance(exc, Exception):
                    raise
                raise ValueError(
                    "Secondary read stopped. No retry or fallback."
                ) from None
            finally:
                self.active = False


_lane = _Lane(time)


def budget_batch(items, transport):
    """Read a batch costing at most 16 units. Results follow request order."""
    return _lane.read(items, transport)


def budget_read(method, params, transport):
    """Return one RPC result. The initial chain check is a separate request."""
    return budget_batch([(method, params)], transport)[0]
