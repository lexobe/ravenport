# SPDX-License-Identifier: MIT
"""TEST offline CLI integration. All public-looking responses are synthetic."""

from io import BytesIO
import json
from types import SimpleNamespace
from urllib.parse import urlsplit

import pytest

from ravenport import cli, common, paired
from .test_planning import Static
from .test_preview import BASE, BLOCK, CODE, END, P, S, ZERO, model


def word(n):
    return f"0x{n:064x}"


class Lane(Static):
    def __init__(self, height):
        super().__init__(84532)
        self.height = height
        self.chain_seen = []
        self.alter = None

    def __call__(self, method, *args):
        self.chain_seen.append((method, args))
        if method == "eth_getBlockByNumber":
            tag, full = args
            assert full is False
            n = self.height if tag == "finalized" else int(tag, 16)
            value = dict(
                number=hex(n),
                hash={1: BLOCK, 2: END}[n],
                stateRoot=word(100 + n),
                receiptsRoot=word(200 + n),
                timestamp=hex(49 + n),
            )
        elif method == "eth_getCode" and args == (P, "0x0"):
            value = "0x"
        elif method == "eth_getLogs":
            value = []
        else:
            value = super().__call__(method, *args)
        return self.alter(method, args, value) if self.alter else value


@pytest.fixture
def pair(monkeypatch, tmp_path):
    def denied(*args, **kwargs):
        pytest.fail("TEST attempted external I/O")

    monkeypatch.setattr("socket.socket", denied)
    monkeypatch.setattr("subprocess.Popen", denied)
    # The static readers use this code digest throughout the software suite.
    monkeypatch.setattr(model, "CORE", CODE)
    a, b = Lane(2), Lane(1)
    config = {
        k: BASE[k]
        for k in (
            "nesp",
            "proxy",
            "fromBlock",
            "implementation",
            "runtimeKeccak256",
            "registry",
            "registryHash",
            "validator",
            "validatorHash",
            "recipient",
            "bps",
            "maxBps",
            "delegate",
            "delegateHash",
        )
    }
    config.update(
        chainId=84532,
        version=36,
        protocol=36,
        network="base-sepolia",
        readerProfile="base-sepolia-tenderly-v1",
        rpc=paired.PAIR[0],
        secondaryRpc=paired.PAIR[1],
    )

    class Primary:
        status = 200

        def __init__(self, host, *args, **kwargs):
            assert host == urlsplit(paired.PAIR[0]).hostname

        def request(self, method, path, body, headers):
            assert method == "POST" and path == "/"
            self.request_data = json.loads(body)

        def close(self):
            pass

        def getresponse(self):
            return self

        def read(self, _):
            row = self.request_data
            value = a(row["method"], *row["params"])
            return json.dumps(dict(jsonrpc="2.0", id=row["id"], result=value)).encode()

    monkeypatch.setattr("http.client.HTTPSConnection", Primary)
    monkeypatch.setattr(paired, "secondary", b)
    monkeypatch.setattr(
        paired,
        "secondary_pages",
        lambda filters: [b("eth_getLogs", q) for q in filters],
    )
    path = tmp_path / "TEST-paired-route.json"

    def run(*argv, body=None):
        path.write_text(common.canonical(config))
        args = cli.parser().parse_args(["--config", str(path), *argv])
        if body is not None:
            monkeypatch.setattr(
                cli.sys,
                "stdin",
                SimpleNamespace(buffer=BytesIO(common.canonical(body).encode())),
            )
        return cli.dispatch(args)

    def review():
        before = [len(x.chain_seen) for x in (a, b)]
        info = run("status", "--review-scope")
        assert info["sources"] == list(paired.PAIR)
        assert (
            not info["authorized"]
            and not info["executable"]
            and not info["verifiedNetwork"]
        )
        assert info["readScope"] == common.scope(config)
        assert [len(x.chain_seen) for x in (a, b)] == before
        return info["readScope"]

    return SimpleNamespace(a=a, b=b, config=config, run=run, review=review)


def assert_read(result, pin, height=1):
    assert result["readSources"] == list(paired.PAIR)
    assert result["readScope"] == pin
    assert (
        result["observedHeight"] == height
        and result["observedHash"] == {1: BLOCK, 2: END}[height]
    )
    assert result["stateRoot"] == word(100 + height)
    assert result["receiptsRoot"] == word(200 + height)
    assert all(
        result[key] is False for key in ("authorized", "executable", "publicExecution")
    )
    assert "planRef" not in result


def test_collect_refresh_and_find(pair):
    x = pair
    assert paired.PAIR == (
        "https://sepolia.base.org",
        "https://base-sepolia.gateway.tenderly.co",
    )
    original = x.review()
    assert not x.a.chain_seen and not x.b.chain_seen
    collected = x.run("status", "--collect-through", "1", "--read-pin", original)
    prefix = collected["historyPrefix"]
    assert prefix["route"]["endpoints"] == list(paired.PAIR)
    assert prefix["end"] == 1 and prefix["pages"][0][:3] == [1, 1, "empty"]
    assert collected["historyDigest"] == common.digest(prefix)
    assert not collected["authorized"] and not collected["executable"]
    x.config.update(historyPrefix=prefix, historyDigest=collected["historyDigest"])
    for lane in (x.a, x.b):
        assert sum(m == "eth_getLogs" for m, _ in lane.chain_seen) == 1
        lane.chain_seen.clear()
    new = x.review()
    assert original != new
    with pytest.raises(ValueError):
        x.run("find", "--read-pin", original)
    with pytest.raises(ValueError):
        x.run("status", "--collect-through", "1", "--read-pin", new)
    assert not x.a.chain_seen and not x.b.chain_seen
    found = x.run("find", "--read-pin", new)
    assert_read(found, new)
    assert found["profiles"] == [] and found["scope"]["to"] == 1
    for lane in (x.a, x.b):
        assert not any(m == "eth_getLogs" for m, _ in lane.chain_seen)
        assert (
            sum(
                m == "eth_getBlockByNumber" and p[0] == "finalized"
                for m, p in lane.chain_seen
            )
            >= 2
        )


def test_fixed_status_uses_common_finalized_range(pair):
    x = pair
    pin = x.review()
    current = x.run("status", "--read-pin", pin)
    assert_read(current, pin)
    assert current["blockNumber"] == 1
    for outside in ("0", "2"):
        with pytest.raises(ValueError):
            x.run("status", "--block", outside, "--read-pin", pin)
    x.b.height = 2
    pinned = x.run("status", "--block", "1", "--order", "1", "--read-pin", pin)
    assert_read(pinned, pin)
    assert pinned["orderId"] == 1 and pinned["marketAttributionVerified"] is False
    latest = x.run("status", "--read-pin", pin)
    assert_read(latest, pin, 2)


def test_plan_and_simulation_only(pair):
    x = pair
    x.config["wallet"] = S
    pin = x.review()
    inspect = x.run("plan", "inspect", "--read-pin", pin, body={"orderId": 1})
    assert_read(inspect, pin)
    assert inspect["result"]["orderId"] == 1
    outcome = x.run(
        "plan",
        "withdraw",
        "--read-pin",
        pin,
        body={"token": ZERO, "expectedCredit": 15},
    )
    assert_read(outcome, pin)
    assert outcome["plan"]["preview"]["withdrawable"] == 15
    assert all(lane.preflights for lane in (x.a, x.b))


@pytest.mark.parametrize(
    "mode",
    [
        "missing-pin",
        "wrong-pin",
        "legacy",
        "reversed",
        "same",
        "unsupported",
        "version",
        "wallet-name",
        "wallet-profile",
        "probe",
        "prepare",
        "check",
        "receipt",
        "execute",
        "snapshot",
        "embedded-pin",
        "history-on-default",
        "old-scope",
        "mixed-block",
        "software",
        "secondary-only",
    ],
)
def test_stop_before_io(pair, mode):
    x = pair
    pin = x.review()
    args = ["status", "--read-pin", pin]
    if mode == "missing-pin":
        args = ["find"]
    if mode == "wrong-pin":
        args[-1] = "f" * 64
    if mode == "legacy":
        x.config["secondaryRpc"] = common.ENDPOINTS[84532][1]
    if mode == "reversed":
        x.config["rpc"], x.config["secondaryRpc"] = paired.PAIR[::-1]
    if mode == "same":
        x.config["secondaryRpc"] = paired.PAIR[0]
    if mode == "unsupported":
        x.config["readerProfile"] = "TEST-other"
    if mode == "version":
        x.config["protocol"] = 35
    if mode == "wallet-name":
        args += ["--wallet-name", "TEST"]
    if mode == "wallet-profile":
        args += ["--wallet-profile", "basic"]
    if mode == "probe":
        args += ["--probe-ows", "TEST-invalid"]
    if mode == "prepare":
        args = ["plan", "withdraw", "--prepare-ows", "--read-pin", pin]
    if mode == "check":
        args += ["--agent-id", "1", "--check-account"]
    if mode == "receipt":
        args += ["--request", "TEST-note"]
    if mode == "execute":
        args = [
            "execute",
            "TEST-ref",
            "--send-on",
            "base-sepolia",
            "--approval",
            "TEST-no",
        ]
    if mode == "snapshot":
        args = ["find", "--read-pin", pin, "--snapshot", "TEST-none"]
    if mode == "embedded-pin":
        x.config["readerPin"] = pin
    if mode == "history-on-default":
        x.config.pop("readerProfile")
        x.config["secondaryRpc"] = common.ENDPOINTS[84532][1]
        args += ["--collect-through", "1"]
    if mode == "old-scope":
        previous = dict(x.config, secondaryRpc=common.ENDPOINTS[84532][1])
        del previous["readerProfile"]
        args[-1] = common.scope(previous)
    if mode == "mixed-block":
        args += ["--block", "1", "--collect-through", "1"]
    if mode == "software":
        x.config["softwareOnly"] = True
    if mode == "secondary-only":
        x.config.pop("rpc")
    with pytest.raises(ValueError):
        x.run(*args)
    assert not x.a.chain_seen and not x.b.chain_seen


@pytest.mark.parametrize(
    "which",
    [
        "height",
        "hash",
        "stateRoot",
        "receiptsRoot",
        "timestamp",
        "chain",
        "result",
        "end",
        "regressed",
        "unavailable",
    ],
)
def test_stop_on_source_disagreement(pair, which):
    x = pair
    pin = x.review()

    def alter(method, args, value):
        if method == "eth_getBlockByNumber":
            if args[0] == "finalized":
                if which == "regressed" and len(x.b.chain_seen) > 6:
                    return dict(value, number="0x0", hash=word(102))
            elif args[0] == "0x1":
                if which in ("hash", "stateRoot", "receiptsRoot"):
                    return dict(value, **{which: word(909)})
                if which == "timestamp":
                    return dict(value, timestamp="0x99")
                if which == "height":
                    return dict(value, number="0x2")
                if which == "end" and len(x.b.chain_seen) > 6:
                    return dict(value, stateRoot=word(923))
        if method == "eth_chainId" and which == "chain":
            return "0x1"
        if method == "eth_call" and which == "result":
            return "0x"
        if method == "eth_call" and which == "unavailable":
            raise TimeoutError("TEST no response")
        return value

    x.b.alter = alter
    with pytest.raises((TimeoutError, ValueError)):
        x.run("status", "--read-pin", pin)
    assert x.b.chain_seen
