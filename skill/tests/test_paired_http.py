"""Offline secondary transport exercise with a fake clock and HTTPS endpoint."""

import json
from types import SimpleNamespace
from unittest.mock import Mock
import pytest
from ravenport import common, paired, read_budget
from .test_history import CFG
from .test_read_budget import Clock, Stub


@pytest.fixture
def lane(monkeypatch):
    clock = Clock()
    state = SimpleNamespace(requests=[], change=None, headers=None, status=200)
    config = dict(
        CFG,
        readerProfile=paired.PROFILE,
        rpc=paired.PAIR[0],
        secondaryRpc=paired.PAIR[1],
    )
    monkeypatch.setattr(read_budget, "_lane", read_budget._Lane(clock))
    monkeypatch.setattr("socket.socket", Mock(side_effect=AssertionError("network")))
    monkeypatch.setattr("subprocess.Popen", Mock(side_effect=AssertionError("process")))

    class Reader:
        def __init__(self, host, port, timeout):
            assert host == read_budget.HOST and port == 443

        def close(self):
            pass

        def request(self, method, endpoint, body, headers):
            assert method == "POST" and endpoint == "/"
            items = json.loads(body)
            state.requests.append(items)
            self.rows = []
            for item in items:
                assert item["method"] in (
                    "eth_chainId",
                    "eth_getLogs",
                    "eth_getBalance",
                )
                value = "0x14a34"
                if item["method"] == "eth_getLogs":
                    (q,) = item["params"]
                    h = int(q["fromBlock"], 16)
                    value = [
                        dict(
                            blockNumber=hex(h),
                            blockHash=f"0x{h:064x}",
                            logIndex="0x0",
                            removed=False,
                        )
                    ]
                if item["method"] == "eth_getBalance":
                    value = "0x1"
                self.rows.append(dict(jsonrpc="2.0", id=item["id"], result=value))

        def getresponse(self):
            if state.change:
                state.change(self.rows)
            headers = list(Stub(clock)([("eth_chainId", [])])[1].items())
            if state.headers:
                state.headers(headers)
            return SimpleNamespace(
                status=state.status,
                getheaders=lambda: headers,
                read=lambda n: json.dumps(self.rows[::-1]).encode(),
            )

    monkeypatch.setattr("http.client.HTTPSConnection", Reader)
    state.create = lambda: common.rpc(config, secondary_source=True)
    state.clock = clock
    return state


def test_paged_in_reverse_response_order(lane):
    read = lane.create()
    rows = read("eth_getLogs", dict(fromBlock="0x1", toBlock=hex(3401)))
    assert [len(x) for x in lane.requests] == [1, 8, 8, 2]
    assert [int(r["blockNumber"], 16) for r in rows] == list(range(1, 3402, 200))
    assert len(lane.clock.waits) >= 2
    assert read.history_host == paired.PAIR[1]
    assert read("eth_getBalance", CFG["proxy"], "0x5") == "0x1"


@pytest.mark.parametrize(
    "mode",
    [
        "http",
        "redirect",
        "bad-id",
        "boolean",
        "duplicate",
        "truncated",
        "error",
        "version",
        "null",
        "duplicate-header",
        "missing-header",
    ],
)
def test_one_failure_never_retries(lane, mode):
    read = lane.create()

    def corrupt(rows):
        if mode == "bad-id":
            rows[0]["id"] = 0
        if mode == "boolean":
            rows[0]["id"] = True
        if mode == "duplicate":
            rows[1]["id"] = 1
        if mode == "truncated":
            rows.pop()
        if mode == "error":
            rows[0]["error"] = {}
        if mode == "version":
            rows[0]["jsonrpc"] = "1.0"
        if mode == "null":
            rows[0]["result"] = None

    if mode == "http":
        lane.status = 429
    if mode == "redirect":
        lane.status = 307
    if mode == "duplicate-header":
        lane.headers = lambda h: h.append(h[0])
    if mode == "missing-header":
        lane.headers = lambda h: h.pop()
    lane.change = corrupt
    with pytest.raises(ValueError):
        read("eth_getLogs", dict(fromBlock="0x1", toBlock=hex(201)))
    with pytest.raises(ValueError):
        lane.create()
    assert len(lane.requests) == 2


@pytest.mark.parametrize(
    "method",
    [
        "eth_sendRawTransaction",
        "eth_sendTransaction",
        "wallet_switchEthereumChain",
        "personal_sign",
        "eth_sign",
    ],
)
def test_transport_has_no_writer(lane, method):
    with pytest.raises(ValueError):
        paired.secondary(method, [])
    with pytest.raises(ValueError):
        paired._transport([(method, [])])
    assert lane.requests == []


@pytest.mark.parametrize("index", [0, 1])
def test_a_single_source_must_not_regress_between_checks(index):
    from .test_history import header

    class Node:
        def __init__(self, n):
            self.history_host = paired.PAIR[n]
            self.heights = iter((100, 103, 102) if n == index else (100, 100, 100))

        def __call__(self, method, *params):
            if method == "eth_chainId":
                return hex(84532)
            assert method == "eth_getBlockByNumber"
            return header(
                next(self.heights) if params[0] == "finalized" else int(params[0], 16)
            )

    config = dict(
        CFG,
        readerProfile=paired.PROFILE,
        rpc=paired.PAIR[0],
        secondaryRpc=paired.PAIR[1],
    )
    with pytest.raises(ValueError, match="regressed"):
        with paired.snapshot(config, (Node(0), Node(1))) as (read, initial):
            assert read("eth_getBlockByNumber", "finalized", False) == initial
