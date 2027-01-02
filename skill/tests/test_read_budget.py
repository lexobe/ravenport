# SPDX-License-Identifier: MIT
"""Software-only tests with a virtual clock and an in-memory RPC transport."""
from concurrent.futures import ThreadPoolExecutor
from threading import Event
from unittest.mock import patch

import pytest

from ravenport import read_budget as budget


class Clock:
    def __init__(self):
        self.elapsed = 0.0
        self.waits = []

    def monotonic(self):
        return self.elapsed

    def time(self):
        return 1_800_000_000.0 + self.elapsed

    def sleep(self, delay):
        assert delay > 0
        self.waits.append(delay)
        self.elapsed += delay


class Stub:
    host = "base-sepolia.gateway.tenderly.co"

    def __init__(self, clock):
        self.clock = clock
        self.sent = []
        self.changes = {}
        self.chain = "0x14a34"

    def __call__(self, items):
        self.sent.append((self.clock.elapsed, items))
        current = int(self.clock.time() * 1000)
        headers = {
            "x-tdly-limit": "20",
            "x-tdly-remaining": "19",
            "x-tdly-reset-timestamp": str(current + 1000),
            "x-tdly-egress-limit": "1000000000",
            "x-tdly-egress-remaining": "900000000",
            "x-tdly-egress-reset-timestamp": str(current + 60000),
        }
        headers.update(self.changes)
        values = [self.chain if name == "eth_chainId" else args for name, args in items]
        return values, headers


@pytest.fixture
def fake(monkeypatch):
    clock = Clock()
    monkeypatch.setattr(budget, "_lane", budget._Lane(clock))
    with patch("socket.socket", side_effect=AssertionError("No sockets")):
        yield Stub(clock)


def read(fake):
    return budget.budget_read("eth_getBalance", ["TEST"], fake)


def check_rolling(records):
    for i, (at, _) in enumerate(records):
        recent = [row for timestamp, row in records[: i + 1] if at - timestamp < 1.2]
        total = sum(
            4 if method in ("eth_call", "eth_estimateGas") else 1
            for batch in recent
            for method, _ in batch
        )
        assert total <= 16


def test_chain_is_an_isolated_single_call(fake):
    assert budget.budget_read("eth_chainId", (), fake) == "0x14a34"
    assert fake.sent == [(1.2, [("eth_chainId", [])])]
    assert read(fake) == ["TEST"]
    assert len(fake.sent) == 2


def test_first_chain_and_batch_order(fake):
    items = [
        ("eth_chainId", []),
        ("eth_call", ("TEST-A",)),
        ("eth_estimateGas", ["TEST-B"]),
    ]
    assert budget.budget_batch(items, fake) == ["0x14a34", ["TEST-A"], ["TEST-B"]]
    assert [len(entries) for _, entries in fake.sent] == [1, 2]
    assert fake.sent[1][1][0] == ("eth_call", ["TEST-A"])


def test_all_allowed_reads_have_exact_cost(fake):
    ordinary = (
        "eth_chainId",
        "eth_getBlockByNumber",
        "eth_getCode",
        "eth_getStorageAt",
        "eth_getTransactionCount",
        "eth_getBalance",
        "eth_getLogs",
        "eth_getTransactionReceipt",
        "eth_getTransactionByHash",
    )
    items = (
        [(name, []) for name in ordinary]
        + [("eth_call", [])]
        + [("eth_getCode", [])] * 3
    )
    assert len(budget.budget_batch(items, fake)) == 13
    assert fake.sent[0][0] == fake.sent[1][0]
    budget.budget_read("eth_estimateGas", [], fake)
    assert fake.sent[2][0] - fake.sent[1][0] >= 1.2
    check_rolling(fake.sent)


def test_weighted_rolling_limit_shared_between_transports(fake):
    peer = Stub(fake.clock)
    for i in range(12):
        fn = fake if i % 2 else peer
        budget.budget_batch([("eth_call", [i]), ("eth_estimateGas", [i])], fn)
    all_records = sorted(fake.sent + peer.sent, key=lambda item: item[0])
    assert len(all_records) == 13
    assert all_records[0][1] == [("eth_chainId", [])]
    check_rolling(all_records)


def test_partial_expiry_only_releases_old_items(fake):
    read(fake)
    fake.clock.sleep(0.7)
    budget.budget_batch([("eth_getCode", [])] * 14, fake)
    read(fake)
    checkpoint = fake.clock.elapsed
    budget.budget_batch([("eth_call", [])], fake)
    assert fake.clock.elapsed > checkpoint
    check_rolling(fake.sent)


def test_remaining_requires_wait_before_next_attempt(fake):
    fake.changes["x-tdly-remaining"] = "3"
    budget.budget_read("eth_call", [], fake)
    assert len(fake.sent) == 2 and fake.sent[1][0] - fake.sent[0][0] >= 1.0
    assert fake.sent[0][1] == [("eth_chainId", [])]


def test_actual_capacity_can_be_lower_than_local_cap(fake):
    fake.changes.update({"x-tdly-limit": "3", "x-tdly-remaining": "2"})
    with pytest.raises(ValueError):
        budget.budget_read("eth_call", [], fake)
    assert len(fake.sent) == 1


@pytest.mark.parametrize(
    "items",
    [
        [],
        [("eth_call", [])] * 4 + [("eth_chainId", [])],
        [("eth_getBalance", [])] * 17,
        [("eth_chainId", [1])],
        [("eth_sendRawTransaction", [])],
        [("eth_accounts", [])],
        [("eth_call", {})],
        [("eth_getLogs", [], "extra")],
    ],
)
def test_invalid_batches_never_start(fake, items):
    with pytest.raises(ValueError):
        budget.budget_batch(items, fake)
    assert not fake.sent


@pytest.mark.parametrize(
    "host",
    [
        "sepolia.base.org",
        "base.gateway.tenderly.co",
        "base-sepolia.gateway.tenderly.co.invalid",
        None,
    ],
)
def test_no_other_host(fake, host):
    fake.host = host
    with pytest.raises(ValueError):
        read(fake)
    assert not fake.sent


@pytest.mark.parametrize(
    "key",
    [
        "limit",
        "remaining",
        "reset-timestamp",
        "egress-limit",
        "egress-remaining",
        "egress-reset-timestamp",
    ],
)
def test_missing_header(fake, key):
    class Drop(Stub):
        def __call__(self, items):
            values, headers = super().__call__(items)
            del headers["x-tdly-" + key]
            return values, headers

    broken = Drop(fake.clock)
    with pytest.raises(ValueError):
        read(broken)
    with pytest.raises(ValueError):
        read(fake)
    assert len(broken.sent) == 1 and not fake.sent


@pytest.mark.parametrize(
    "key,value",
    [
        ("limit", "0"),
        ("limit", "21"),
        ("remaining", "21"),
        ("remaining", "-1"),
        ("remaining", True),
        ("remaining", "1.2"),
        ("remaining", "1,2"),
        ("remaining", "３"),
        ("reset-timestamp", "1800000000"),
        ("reset-timestamp", "1800000100000"),
        ("egress-limit", "1000000001"),
        ("egress-remaining", "1000000001"),
        ("egress-remaining", str(8 * 1024 * 1024)),
        ("egress-remaining", "0"),
        ("egress-reset-timestamp", "1800000000000"),
        ("egress-reset-timestamp", "1800000010"),
    ],
)
def test_quota_anomaly_stops_lane(fake, key, value):
    fake.changes["x-tdly-" + key] = value
    with pytest.raises(ValueError):
        read(fake)
    fake.changes.clear()
    with pytest.raises(ValueError):
        read(fake)
    assert len(fake.sent) == 1


def test_no_rollover_into_new_day(fake):
    fake.changes["x-tdly-egress-reset-timestamp"] = "1800000001500"
    fake.changes["x-tdly-remaining"] = "0"
    with pytest.raises(ValueError):
        read(fake)
    assert len(fake.sent) == 1


def test_changed_chain_rejected_even_after_startup(fake):
    assert read(fake) == ["TEST"]
    fake.chain = "0x2105"
    with pytest.raises(ValueError):
        budget.budget_read("eth_chainId", [], fake)
    with pytest.raises(ValueError):
        read(fake)
    assert len(fake.sent) == 3


def test_wrong_chain_at_startup(fake):
    fake.chain = "0x1"
    with pytest.raises(ValueError):
        read(fake)
    assert fake.sent[0][1] == [("eth_chainId", [])] and len(fake.sent) == 1


@pytest.mark.parametrize("bad", ["error", "count", "type", "nested"])
def test_never_retry_after_unexpected_transport_result(fake, bad):
    class Broken(Stub):
        def __call__(self, items):
            values, headers = super().__call__(items)
            if len(self.sent) == 1:
                return values, headers
            if bad == "error":
                raise TimeoutError("TEST private provider details")
            if bad == "count":
                return [], headers
            if bad == "nested":
                return read(self), headers
            return tuple(values), headers

    broken = Broken(fake.clock)
    with pytest.raises(ValueError) as error:
        read(broken)
    assert "private provider details" not in str(error.value)
    with pytest.raises(ValueError):
        read(fake)
    assert len(broken.sent) == 2 and not fake.sent


def test_serial_across_threads(fake):
    inside, second, release = Event(), Event(), Event()

    class First(Stub):
        def __call__(self, items):
            values, headers = super().__call__(items)
            if items[0][0] != "eth_chainId":
                inside.set()
                assert release.wait(timeout=5)
            return values, headers

    first = First(fake.clock)

    def wait_for_turn():
        second.set()
        return read(fake)

    with ThreadPoolExecutor(max_workers=2) as pool:
        a = pool.submit(read, first)
        assert inside.wait(timeout=5)
        b = pool.submit(wait_for_turn)
        assert second.wait(timeout=5)
        assert not fake.sent
        release.set()
        assert a.result() == b.result() == ["TEST"]
    assert len(first.sent) == 2 and len(fake.sent) == 1


def test_clock_regression_stops_before_next_request(fake):
    read(fake)
    fake.clock.elapsed -= 0.1
    with pytest.raises(ValueError):
        read(fake)
    assert len(fake.sent) == 2


def test_no_renewal_while_response_in_flight(fake):
    class Crossing(Stub):
        def __call__(self, items):
            if self.sent:
                self.clock.sleep(61)
            return super().__call__(items)

    crossing = Crossing(fake.clock)
    with pytest.raises(ValueError):
        read(crossing)
    assert len(crossing.sent) == 2
    with pytest.raises(ValueError):
        read(fake)
    assert not fake.sent


def test_old_reset_is_not_fresh_quota(fake):
    fake.changes["x-tdly-reset-timestamp"] = "1799999990000"
    with pytest.raises(ValueError):
        read(fake)
    assert len(fake.sent) == 1


def test_batch_at_exact_ceiling_and_exhausted_egress(fake):
    budget.budget_batch([("eth_call", [])] * 4, fake)
    check_rolling(fake.sent)
    fake.changes["x-tdly-egress-remaining"] = "1"
    with pytest.raises(ValueError):
        read(fake)
    assert len(fake.sent) == 3
    with pytest.raises(ValueError):
        read(fake)
    assert len(fake.sent) == 3
