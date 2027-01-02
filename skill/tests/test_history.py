"""Offline checks for the optional finalized prefix. All records are fictional."""

from copy import deepcopy
import json
from types import SimpleNamespace

from eth_abi import encode
import pytest

from ravenport import cli, common, history
from ravenport.market import discovery, listings
from ravenport.port import BOUND
from ravenport.port.issue36 import listing, planner

START = 37
END = START + 4 * 200 + 72
TOP = END + 103
PUB = discovery.PUBLISHED
HOSTS = common.ENDPOINTS[84532]


def word(n):
    return f"0x{n:064x}"


PROXY, CORE, REG, IMPL, OWNER = [f"0x{i:040x}" for i in range(401, 406)]
CODE = b"TEST synthetic proxy"
CFG = dict(
    chainId=84532,
    network="base-sepolia",
    protocol=36,
    version=36,
    proxy=PROXY,
    nesp=CORE,
    registry=REG,
    implementation=IMPL,
    fromBlock=START,
    runtimeKeccak256={"proxy": listings.digest(CODE)},
    rpc=HOSTS[0],
    secondaryRpc=HOSTS[1],
)
PROFILE = common.canonical(
    dict(
        name="TEST candidate",
        description="Synthetic historical record",
        type=listings.REGISTRATION,
        registrations=[dict(agentRegistry=f"eip155:84532:{REG}", agentId=11)],
    )
).encode()


def header(n):
    return dict(
        number=hex(n),
        hash=word(n),
        timestamp=hex(n * 2),
        stateRoot=word(n + 10000),
        receiptsRoot=word(n + 20000),
    )


def event(n, kind=PUB, agent=11):
    reg_word = word(int(REG, 16))
    topics = [PUB, reg_word, word(agent), listings.digest(PROFILE)]
    data = "0x"
    if kind == BOUND:
        topics = [BOUND, word(29), reg_word, word(agent)]
        data = (
            "0x"
            + encode(
                ["address", "uint8", "address", "address"], [CORE, 0, OWNER, OWNER]
            ).hex()
        )
    return dict(
        address=PROXY,
        blockNumber=hex(n),
        blockHash=word(n),
        removed=False,
        transactionHash=word(n + 30000),
        logIndex="0x2",
        topics=topics,
        data=data,
    )


class Source:
    """Respond to the real reader's queries without opening a socket."""

    def __init__(self, rows=()):
        self.rows = list(rows)
        self.finalized = END
        self.changes = {}
        self.requests = []

    def result(self, method, args):
        self.requests.append((method, args))
        if method == "eth_chainId":
            return hex(84532)
        if method == "eth_getBlockByNumber":
            tag, full = args
            assert full is False
            height = self.finalized if tag == "finalized" else int(tag, 16)
            return header(height) | self.changes.get(tag, {})
        if method == "eth_getCode":
            who, tag = args
            if who == PROXY and int(tag, 16) >= START:
                return "0x" + CODE.hex()
            return "0x"
        if method == "eth_getStorageAt":
            return word(int(IMPL, 16))
        if method == "eth_getTransactionReceipt":
            (row,) = [r for r in self.rows if r["transactionHash"] == args[0]]
            return dict(
                transactionHash=args[0],
                blockHash=row["blockHash"],
                logs=[row],
                status="0x1",
            )
        if method == "eth_call":
            return "0x"
        assert method == "eth_getLogs"
        (query,) = args
        first, last = [int(query[k], 16) for k in ("fromBlock", "toBlock")]
        assert 0 <= last - first < 200

        def match(row):
            if query["address"] != row["address"]:
                return False
            if not first <= int(row["blockNumber"], 16) <= last:
                return False
            for expected, actual in zip(query["topics"], row["topics"]):
                allowed = expected if isinstance(expected, list) else [expected]
                if expected is not None and actual not in allowed:
                    return False
            return True

        return list(filter(match, self.rows))


@pytest.fixture
def connect(monkeypatch):
    def forbidden(*args, **kwargs):
        pytest.fail("Offline tests only")

    monkeypatch.setattr("socket.socket", forbidden)
    monkeypatch.setattr("subprocess.Popen", forbidden)

    def build(source, config, number=0):
        class Fake:
            status = 200

            def __init__(self, host, port=None, timeout=None, **kw):
                assert "https://" + host == HOSTS[number]

            def request(self, method, path, body, headers):
                assert method == "POST" and path == "/"
                self.msg = json.loads(body)

            def getresponse(self):
                return self

            def read(self, _):
                value = source.result(self.msg["method"], self.msg["params"])
                return json.dumps(
                    dict(jsonrpc="2.0", id=self.msg["id"], result=value)
                ).encode()

            def close(self):
                pass

        monkeypatch.setattr("http.client.HTTPSConnection", Fake)
        return common.rpc(config | dict(rpc=HOSTS[number]))

    return build


def collect(connect, left, right):
    return history.collect(CFG, END, (connect(left, CFG), connect(right, CFG, 1)))


def configured(connect, rows=()):
    prefix = collect(connect, Source(rows), Source(rows))
    return CFG | dict(historyPrefix=prefix, historyDigest=common.digest(prefix))


def read_logs(reader, height=TOP):
    with history.window(reader, hex(height), word(height)) as use:
        return use(
            "eth_getLogs",
            dict(
                address=PROXY, topics=[PUB], fromBlock=hex(START), toBlock=hex(height)
            ),
        )


def workflows(monkeypatch, connect, cfg, rows):
    source = Source(rows)
    reader = connect(source, cfg)
    snap = SimpleNamespace(
        chain=84532,
        core=CORE,
        proxy=PROXY,
        registry=lambda: REG,
        tag=hex(TOP),
        hash=word(TOP),
        now=TOP * 2,
        r=reader,
        p=cfg,
    )
    with monkeypatch.context() as stub:
        stub.setattr(cli, "read_file", lambda _: cfg)
        stub.setattr(cli, "rpc", lambda c: reader)
        stub.setattr(cli, "route", lambda *a: snap)
        stub.setattr(discovery, "archive", lambda paths: lambda key: PROFILE)
        found = cli.dispatch(
            cli.parser().parse_args(["--config", "TEST-in-memory", "find"])
        )
    profile = listing._published(snap, PROFILE, b"TEST unused", REG, 11)
    planner._buyer_bound(snap, 29, REG, 11, OWNER)
    assert found["profiles"] == [profile] and profile["status"] == "matched"
    return found, source.requests


@pytest.mark.parametrize(
    "prefix",
    [
        [],
        [event(START), event(START + 199), event(START + 200), event(END)],
        [event(START + 401, BOUND)],
    ],
)
def test_visible_history_unchanged_and_binding_available(monkeypatch, connect, prefix):
    tail = [event(END + 1)]
    if not any(r["topics"][0] == BOUND for r in prefix):
        tail.append(event(TOP, BOUND))
    cfg = configured(connect, prefix)
    assert common.read_json(common.canonical(cfg).encode()) == cfg
    assert common.scope(cfg) != common.scope(CFG)
    ordinary, full = workflows(monkeypatch, connect, CFG, prefix + tail)
    accelerated, actual = workflows(monkeypatch, connect, cfg, prefix + tail)
    assert accelerated == ordinary
    if not prefix:

        def selected(calls):
            return [
                p[0]
                for m, p in calls
                if m == "eth_getLogs" and p[0]["topics"][0] in (PUB, BOUND)
            ]

        assert len(selected(full)) > len(selected(actual))
        assert all(int(q["fromBlock"], 16) > END for q in selected(actual))


@pytest.mark.parametrize("extra", [0, 1, 149, 150, 199, 200, 201, 405])
def test_page_boundaries_and_new_activity(connect, extra):
    prefix = [event(START + 199), event(START + 200), event(END)]
    src = Source(prefix + [event(END + 1), event(END + 200), event(END + 405)])
    reader = connect(src, configured(connect, prefix))
    actual = read_logs(reader, END + extra)
    assert actual == [r for r in src.rows if int(r["blockNumber"], 16) <= END + extra]


@pytest.mark.parametrize(
    "bad", ["missing", "order", "gap", "digest", "range", "chain", "proxy", "host"]
)
def test_invalid_prefix(connect, bad):
    cfg = configured(connect)
    pages = cfg["historyPrefix"]["pages"]
    if bad == "missing":
        pages.pop()
    if bad == "order":
        pages.reverse()
    if bad == "gap":
        pages[1][0] += 1
    if bad == "range":
        pages[-1][1] += 1
    if bad == "digest":
        cfg["historyDigest"] = "0" * 64
    if bad == "chain":
        cfg["chainId"] = 31337
    if bad == "proxy":
        cfg["proxy"] = OWNER
    if bad == "host":
        cfg["historyPrefix"]["route"]["endpoints"].reverse()
    if bad != "digest":
        cfg["historyDigest"] = common.digest(cfg["historyPrefix"])
    with pytest.raises(ValueError):
        connect(Source(), cfg)


@pytest.mark.parametrize("which", ["both", "narrow", "broad"])
def test_active_pages_always_rechecked(connect, which):
    row = event(START + 2)
    cfg = configured(connect, [row])
    source = Source([row])
    original = source.result

    def respond(method, args):
        result = original(method, args)
        if method == "eth_getLogs" and result:
            broad = isinstance(args[0]["topics"][0], list)
            if which == "both" or (which == "broad") == broad:
                return []
        return result

    source.result = respond
    with pytest.raises(ValueError):
        read_logs(connect(source, cfg))


def test_non_target_events_and_current_state_stay_live(connect):
    src = Source()
    reader = connect(src, configured(connect))
    with history.window(reader, hex(TOP), word(TOP)) as use:
        expected = []
        for who, topic in [(REG, PUB), (PROXY, discovery.UPGRADED)]:
            q = dict(
                address=who, topics=[topic], fromBlock=hex(START), toBlock=hex(START)
            )
            use("eth_getLogs", q)
            expected.append(("eth_getLogs", [q]))
        use("eth_call", {}, hex(TOP))
        assert src.requests[-3:] == expected + [("eth_call", [{}, hex(TOP)])]


@pytest.mark.parametrize(
    "fault", ["order", "disagree", "reorg", "removed", "duplicate", "stale"]
)
def test_collection_disagreement(connect, fault):
    src, peer = Source([event(START)]), Source([event(START)])
    if fault == "disagree":
        peer.rows = []
    if fault == "removed":
        peer.rows[0]["removed"] = True
    if fault == "duplicate":
        peer.rows *= 2
    if fault == "stale":
        peer.finalized = END - 1
    if fault == "reorg":
        peer.changes[hex(START)] = dict(hash=word(999))
    pair = (connect(src, CFG), connect(peer, CFG, 1))
    with pytest.raises(ValueError):
        history.collect(CFG, END, pair[::-1] if fault == "order" else pair)


@pytest.mark.parametrize("field", ["hash", "stateRoot", "receiptsRoot"])
@pytest.mark.parametrize("mode", ["peer", "top", "post"])
def test_same_height_headers_must_agree(connect, field, mode):
    src, peer = Source(), Source()
    src.finalized = peer.finalized = TOP
    altered = {field: word(8123)}
    if mode == "peer":
        peer.changes["finalized"] = altered
        with pytest.raises(ValueError):
            collect(connect, src, peer)
    elif mode == "top":
        src.changes["finalized"] = altered
        with pytest.raises(ValueError):
            read_logs(connect(src, configured(connect)))
    else:
        reader = connect(src, configured(connect))
        with pytest.raises(ValueError):
            with history.window(reader, hex(TOP), word(TOP)):
                src.changes[hex(END)] = altered


def test_empty_page_is_a_trust_boundary(connect):
    # A self-issued digest identifies a different reviewer scope.
    original = configured(connect, [event(START)])
    rewritten = deepcopy(original)
    rewritten["historyPrefix"]["pages"][0][2:] = ["empty", common.digest([])]
    with pytest.raises(ValueError):
        connect(Source(), rewritten)
    rewritten["historyDigest"] = common.digest(rewritten["historyPrefix"])
    assert common.scope(rewritten) != common.scope(original)
