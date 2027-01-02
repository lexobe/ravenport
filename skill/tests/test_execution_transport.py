"""No network, account or signature. Only disposable in-memory transport doubles."""

import json
from types import SimpleNamespace
from copy import deepcopy
import pytest
from ravenport import common, execution, paired, read_budget, ows_live
from .test_read_budget import Clock, Stub

TXID = "0x" + "49" * 32


def config():
    return dict(
        chainId=84532,
        version=36,
        protocol=36,
        network="base-sepolia",
        executionProfile=execution.PROFILE,
        rpc=execution.PAIR[0],
        secondaryRpc=execution.PAIR[1],
    )


@pytest.fixture
def wire(monkeypatch):
    state = SimpleNamespace(requests=[], error=None)
    clock = Clock()

    def denied(*a, **k):
        pytest.fail("External provider disabled")

    monkeypatch.setattr("socket.socket", denied)
    monkeypatch.setattr("subprocess.Popen", denied)
    monkeypatch.setattr(read_budget, "_lane", read_budget._Lane(clock))

    class Transport:
        def __init__(self, host, *a, **kw):
            self.host = host
            assert host in ("sepolia.base.org", read_budget.HOST)

        def request(self, m, url, payload, *rest):
            assert (m, url) == ("POST", "/")
            self.doc = json.loads(payload)
            self.primary = self.host == "sepolia.base.org"
            assert type(self.doc) is (dict if self.primary else list)
            rows = [self.doc] if self.primary else self.doc
            self.results = []
            for row in rows:
                method = row["method"]
                state.requests.append((self.host, method))
                if method == "eth_chainId":
                    value = hex(84532)
                elif method in (
                    "eth_getTransactionByHash",
                    "eth_getTransactionReceipt",
                ):
                    assert row["params"] == [TXID]
                    value = None
                elif method == "eth_sendRawTransaction":
                    assert self.primary and row["params"] == ["TEST-inert"]
                    value = TXID
                elif method == "eth_getCode":
                    value = None
                else:
                    raise AssertionError(method)
                reply = dict(id=row["id"], jsonrpc="2.0", result=value)
                if method != "eth_chainId":
                    if state.error == "missing":
                        del reply["result"]
                    if state.error == "conflict":
                        reply["error"] = {}
                self.results.append(reply)

        def getresponse(self):
            headers = Stub(clock)([("eth_chainId", [])])[1]
            return SimpleNamespace(
                status=429 if state.error == "limit" else 200,
                getheaders=lambda: list(headers.items()),
                read=lambda _: json.dumps(
                    self.results[0] if self.primary else self.results
                ).encode(),
            )

        def close(self):
            pass

    monkeypatch.setattr("http.client.HTTPSConnection", Transport)
    return state


def test_execution_and_receipt_lane(wire):
    c = config()
    original = deepcopy(c)
    a = common.rpc(c)
    b = execution.secondary(c, common.rpc)
    assert (
        c == original
        and a.history_host == c["rpc"]
        and b.history_host == c["secondaryRpc"]
    )
    for r in (a, b):
        for m in ("eth_getTransactionReceipt", "eth_getTransactionByHash"):
            assert r(m, TXID) is None
        with pytest.raises(ValueError):
            r("eth_sendRawTransaction", "TEST-inert")
    assert len(wire.requests) == 6 and len(read_budget._lane.recent) == 3
    assert all(m != "eth_sendRawTransaction" for _, m in wire.requests)


@pytest.mark.parametrize(
    "fault", ["conflict", "missing", "limit", "null-code", "read-only"]
)
def test_no_general_null_exception(wire, fault):
    c = config()
    if fault == "read-only":
        del c["executionProfile"]
        c["readerProfile"] = paired.PROFILE
    b = common.rpc(c, secondary_source=True)
    wire.error = fault
    with pytest.raises(ValueError):
        if fault == "null-code":
            b("eth_getCode", "0x" + "37" * 20, "latest")
        else:
            b("eth_getTransactionReceipt", TXID)
    with pytest.raises(ValueError):
        b("eth_getTransactionReceipt", TXID)
    assert len(wire.requests) == 2 and all(
        host == read_budget.HOST for host, _ in wire.requests
    )


@pytest.mark.parametrize(
    "fault",
    [
        "reversed",
        "alias",
        "self",
        "reader",
        "legacy",
        "network",
        "mixed",
        "implicit",
        "test",
        "no-version",
    ],
)
def test_no_secondary_or_legacy_write_boundary(wire, fault):
    c = config()
    if fault == "reversed":
        c["rpc"], c["secondaryRpc"] = c["secondaryRpc"], c["rpc"]
    if fault == "alias":
        c["rpc"] += "/"
    if fault == "self":
        c["secondaryRpc"] = c["rpc"]
    if fault == "reader":
        del c["executionProfile"]
        c["readerProfile"] = paired.PROFILE
    if fault == "legacy":
        del c["executionProfile"]
        c["secondaryRpc"] = common.ENDPOINTS[84532][1]
    if fault == "network":
        c["network"] = "other"
    if fault == "mixed":
        c["readerProfile"] = paired.PROFILE
    if fault == "implicit":
        c.pop("executionProfile")
    if fault == "test":
        c["testFixture"] = True
    if fault == "no-version":
        c.pop("version")
    with pytest.raises(ValueError):
        ows_live._post(c, "TEST-inert", TXID)
    assert not wire.requests


def test_only_official_receives_one_inert_request(wire):
    ows_live._post(config(), "TEST-inert", TXID)
    assert wire.requests == [("sepolia.base.org", "eth_sendRawTransaction")]
