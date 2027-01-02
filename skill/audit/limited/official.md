<!-- SPDX-License-Identifier: MIT AND CC0-1.0 -->
# Source review · official.py

The following MIT software listing is for inspection only. It has no import path or installed command. See [policy, scope and substitutions](README.md). The reviewed policy object, live host, account registration, input and approvals are deliberately absent. Never execute code copied from this document.

~~~python
"""Restricted host integration for one top-up and one helper deployment.

No command-line entry point. The independently reviewed operator is the only
authority and holds the exclusive signer, immutable plan and approved limits.
Never expose this API to a remote caller or load a plugin from a request.
"""

from contextlib import closing
from concurrent.futures import ThreadPoolExecutor
import http.client
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import resource
import subprocess
import tempfile
import rlp
from eth_utils import keccak
from . import journal, ows_live
from .common import canonical, database, digest, now, scope
from .official_batch import HOSTS, check_chain, observe_batched
from . import official_prefetch
from .market.listings import address, hexdata, parse, require, uint
from .probe import _identity
from .profiles import OFFICIAL
from .official_receipt import observe

_INIT = reviewed.init_digest
_BINDING = reviewed.binding
_RESERVE = reviewed.reserve
_LEG = set(
    "gas limit l1Probe operator opMax pool unitCap maximum unsignedSHA unsignedSize".split()
)


def _check(ok):
    require(ok, "Official provider precondition failed")


def _bytes(x):
    return bytes.fromhex(hexdata(x)[2:])


def _pair(policy):
    _check(set(policy) == {"chainId", "source", "deployer", "endpoint"})
    chain = uint(policy["chainId"])
    a, b = policy["source"], policy["deployer"]
    _check(a == address(a) and b == address(b) and a != b)
    if chain == 84532:
        _check(
            digest([chain, a, b]) == _BINDING
            and policy["endpoint"] == "https://" + HOSTS[0]
        )
    else:
        m = re.fullmatch(r"http://127\.0\.0\.1:([1-9][0-9]{3,4})", policy["endpoint"])
        _check(chain == 31337 and m and 1024 <= int(m[1]) <= 65535)
    return chain, a, b


def _wire(s):
    dest = b"" if s["to"] is None else _bytes(s["to"])
    return bytes([2]) + rlp.encode(
        [
            s["chainId"],
            s["nonce"],
            reviewed.tip,
            s["maxFeePerGas"],
            s["gasLimit"],
            dest,
            s["valueWei"],
            _bytes(s["data"]),
            [],
        ]
    )


def _leg(q, key, chain, *, funded=False):
    leg = q[key]
    _check(set(leg) == _LEG)
    for k in _LEG - {"unsignedSHA"}:
        uint(leg[k])
    _check(re.fullmatch("[0-9a-f]{64}", leg["unsignedSHA"]))
    g = leg["gas"]
    limit = leg["limit"]
    l1 = leg["l1Probe"]
    op = leg["opMax"]
    _check(g == 21000 if key == "fund" else reviewed.min_create_gas <= g <= reviewed.max_create_gas)
    _check(limit == (g * 6 + 4) // 5 and leg["operator"] <= op)
    _check(l1 > 0 if chain == 84532 else l1 == leg["operator"] == op == 0)
    expected = g * (q["baseFeePerGas"] + reviewed.tip) + l1 + leg["operator"]
    hard_cap = reviewed.transfer_cap if key == "fund" else reviewed.creation_cap
    pool = min((3 * expected + 1) // 2, hard_cap)
    if funded:
        _check(key == "helper")
        available = uint(q["openingBuilderWei"]) + uint(q["topUpWei"]) - _RESERVE
        pool = min(pool, available)
    _check(0 < leg["pool"] == pool)
    _check(leg["unitCap"] == (leg["pool"] - 2 * l1 - op) // limit)
    _check(leg["maximum"] == limit * q["price"] + 2 * l1 + op <= leg["pool"])
    return leg


def build(policy, quote, action, init_hex):
    """Bind one exact unsigned transaction. The returned object confers no authority."""
    policy, q = json.loads(canonical([policy, quote]))
    chain, source, deployer = _pair(policy)
    _check(
        action in ("fund", "helper")
        and sha256(_bytes(init_hex)).hexdigest() == _INIT
        and len(init_hex) == 2 + 2 * reviewed.init_size
    )
    _check(
        set(q)
        == set(
            "number hash expiresAt baseFeePerGas price topUpWei openingBuilderWei fund helper".split()
        )
    )
    _check(
        uint(q["number"]) > 0
        and int(hexdata(q["hash"], 32), 16) > 0
        and uint(q["expiresAt"], 64) > 0
    )
    _check(
        0
        < uint(q["baseFeePerGas"]) + reviewed.tip
        <= uint(q["price"])
        <= min(reviewed.max_price, 2 * q["baseFeePerGas"] + reviewed.tip)
    )
    amount = uint(q["topUpWei"])
    _check(0 < amount <= reviewed.amount_cap and uint(q["openingBuilderWei"]) >= 0)
    helper = _leg(q, "helper", chain, funded=action == "helper")
    if action == "fund":
        _check(amount + q["openingBuilderWei"] == helper["pool"] + _RESERVE)
        leg = _leg(q, "fund", chain)
        creation = bytes([2]) + rlp.encode(
            [
                chain,
                reviewed.builder_nonce,
                reviewed.tip,
                q["price"],
                helper["limit"],
                b"",
                0,
                _bytes(init_hex),
                [],
            ]
        )
        _check(
            sha256(creation).hexdigest() == helper["unsignedSHA"]
            and len(creation) == helper["unsignedSize"]
        )
        _check(leg["maximum"] <= reviewed.transfer_cap)
    else:
        if q["fund"] is not None:
            _check(set(q["fund"]) == _LEG)
            for field in _LEG - {"unsignedSHA"}:
                uint(q["fund"][field])
            _check(re.fullmatch("[0-9a-f]{64}", q["fund"]["unsignedSHA"]))
        _check(amount + q["openingBuilderWei"] >= helper["pool"] + _RESERVE)
        leg = helper
    funding = action == "fund"
    step = dict(
        chainId=chain,
        sender=source if funding else deployer,
        nonce=reviewed.payer_nonce if funding else reviewed.builder_nonce,
        to=deployer if funding else None,
        valueWei=amount if funding else 0,
        data="0x" if funding else init_hex,
        gasLimit=leg["limit"],
        maxFeePerGas=q["price"],
        maxPriorityFeePerGas=reviewed.tip,
        authorizationTarget=None,
        authorizationNonce=None,
        action=action,
    )
    wire = _wire(step)
    _check(
        sha256(wire).hexdigest() == leg["unsignedSHA"]
        and len(wire) == leg["unsignedSize"]
    )
    return dict(
        policy=policy,
        quote=q,
        step=step,
        action=action,
        initHex=init_hex,
        intent={"agreement": "reviewed-creation-" + _INIT},
        preview={"block": hex(q["number"]), "blockHash": q["hash"]},
        requestId=f"limited-{chain}-{action}",
        scope=scope(_config(policy, None)),
    )


def _config(p, state_dir):
    return dict(
        chainId=p["chainId"],
        rpc=p["endpoint"],
        wallet=p["source"],
        nesp=p["deployer"],
        softwareOnly=p["chainId"] == 31337,
        local=p["chainId"] == 31337,
        stateDir=str(state_dir),
        providerSha256=OFFICIAL,
    )


def _original(plan):
    fresh = build(plan["policy"], plan["quote"], plan["action"], plan["initHex"])
    _check(canonical(fresh) == canonical(plan))
    return fresh


def _readers(plan, readers):
    if plan["policy"]["chainId"] == 31337:
        a, b = readers
        _check(a is not b and callable(a) and callable(b))
        return (a, b)
    _check(readers is None)
    check_chain()
    return None


def _observed(db, c, plan, reads):
    row, original = journal.lookup(db, c, ref=digest(plan))
    _check(canonical(plan) == canonical(original))
    if not row["tx"]:
        return dict(state="unknown", retry=False)
    result = (
        observe_batched(original, row["tx"])
        if reads is None
        else observe(original, row["tx"], reads)
    )
    with db:
        db.execute(
            "UPDATE requests SET state=?,result=? WHERE ref=? AND tx=?",
            (result["state"], canonical(result), row["ref"], row["tx"]),
        )
    return result


def status(plan, *, state_dir, readers=None):
    """Reconcile only the stored transaction hash. This path never loads OWS."""
    out = dict(state="unknown", retry=False)
    try:
        p = _original(plan)
        c = _config(p["policy"], state_dir)
        with closing(database(c)) as db:
            row, _ = journal.lookup(db, c, ref=digest(p))
            if row["tx"]:
                out["txHash"] = row["tx"]
            return _observed(db, c, p, _readers(p, readers))
    except Exception:
        return out


def _precedent(db, c, plan, reads):
    if plan["action"] == "fund":
        return
    row, fund = journal.lookup(db, c, request=f"limited-{c['chainId']}-fund")
    _original(fund)
    _check(fund["action"] == "fund" and fund["policy"] == plan["policy"] and row["tx"])
    for key in ("topUpWei", "openingBuilderWei"):
        _check(fund["quote"][key] == plan["quote"][key])
    result = _observed(db, c, fund, reads)
    _check(
        result["state"] == "confirmed"
        and result["finality"] == "finalized"
        and result["block"] <= plan["quote"]["number"]
    )
    _check(
        result["targetAfterWei"]
        == plan["quote"]["openingBuilderWei"] + plan["quote"]["topUpWei"]
    )


def seal_prefetch(plan, raw):
    """Bind the trusted host's original, per-source fixed-height capture to this plan."""
    return official_prefetch.seal(_original(plan), raw)


def _batch(host, tag, accounts, fixed=None):
    # Each phase uses a new batch. No caller-provided method or endpoint.
    _check(host in HOSTS)
    head = [("eth_chainId", []), ("eth_getBlockByNumber", [tag, False])]
    rows = {}
    conn = http.client.HTTPSConnection(host, timeout=5)
    try:

        def collect(requests):
            items = [
                dict(method=m, params=p, id=i, jsonrpc="2.0")
                for i, (m, p) in enumerate(requests)
            ]
            conn.request(
                "POST",
                "/",
                canonical(items).encode(),
                {"Content-Type": "application/json"},
            )
            response = conn.getresponse()
            _check(response.status == 200)
            data = parse(response.read(4000000))
            _check(type(data) is list and len(data) == len(items))
            seen = set()
            for row in data:
                key = uint(row["id"])
                _check(
                    key < len(items)
                    and key not in seen
                    and row["jsonrpc"] == "2.0"
                    and "error" not in row
                    and row["result"] is not None
                )
                seen.add(key)
                k = canonical(requests[key])
                v = row["result"]
                _check(rows.setdefault(k, v) == v)

        collect(head)
        tags = (tag, "latest", "pending")
        if fixed is not None:
            header, values = fixed
            official_prefetch.match(header, *(rows[canonical(item)] for item in head))
            rows.update(values)
            tags = ("latest", "pending")
        for who in accounts:
            collect(
                [
                    (method, [who, t])
                    for t in tags
                    for method in (
                        "eth_getCode",
                        "eth_getTransactionCount",
                        "eth_getBalance",
                    )
                ]
            )
        collect(head)
        if fixed is not None:
            official_prefetch.match(header, *(rows[canonical(item)] for item in head))
    finally:
        conn.close()
    return lambda method, *args: rows[canonical([method, args])]


def _live(plan, reads, *, prefetch=None):
    q = plan["quote"]
    chain, a, b = _pair(plan["policy"])
    pred = "0x" + keccak(rlp.encode([_bytes(b), reviewed.builder_nonce]))[-20:].hex()
    fund = plan["action"] == "fund"
    minimum = q["topUpWei"] + q["fund"]["pool"] if fund else 0
    tag = hex(q["number"])
    if prefetch is not None:
        _check(chain == 84532)
    if chain == 84532:
        lanes = (
            official_prefetch.open_once(plan, prefetch)
            if prefetch is not None
            else None
        )
        with ThreadPoolExecutor(2) as pool:
            reads = tuple(
                pool.map(
                    lambda host: _batch(
                        host, tag, (a, b, pred), lanes[host] if lanes else None
                    ),
                    HOSTS,
                )
            )
    common = None
    for read in reads:
        _check(int(read("eth_chainId"), 16) == chain)
        tag = hex(q["number"])
        block = read("eth_getBlockByNumber", tag, False)
        _check(
            block["number"] == tag
            and block["hash"] == q["hash"]
            and int(block["baseFeePerGas"], 16) == q["baseFeePerGas"]
        )
        _check(
            int(block["timestamp"], 16) <= now() + reviewed.clock_skew
            and q["expiresAt"] <= int(block["timestamp"], 16) + reviewed.valid_seconds
        )
        fact = (
            block["hash"],
            block["timestamp"],
            block.get("stateRoot"),
            read("eth_getBalance", a, tag),
        )
        if chain == 84532:
            _check(len(hexdata(fact[2], 32)) == 66)
        if common is None:
            common = fact
        _check(common == fact)
        for who, n in ((a, reviewed.payer_nonce if fund else reviewed.payer_nonce + 1), (b, reviewed.builder_nonce), (pred, 0)):
            for t in (tag, "latest", "pending"):
                _check(
                    read("eth_getCode", who, t) == "0x"
                    and int(read("eth_getTransactionCount", who, t), 16) == n
                )
                balance = int(read("eth_getBalance", who, t), 16)
                if who == a:
                    _check(balance == int(fact[-1], 16) and balance >= minimum)
                elif who == b:
                    _check(balance == q["openingBuilderWei"] + (0 if fund else q["topUpWei"]))
                else:
                    _check(balance == 0)
    _check(now() < q["expiresAt"])


def _auth(plan, authorize, phase):
    ref = digest(plan)
    _check(
        callable(authorize)
        and authorize(ref, phase) == ref
        and now() < plan["quote"]["expiresAt"]
    )


def _decode(obj):
    _check(type(obj) is dict and set(obj) == {"signature", "recovery_id"})
    text = obj["signature"]
    _check(type(text) is str and re.fullmatch(r"(?:0x)?[0-9a-fA-F]{130}", text))
    sig = bytes.fromhex(text.removeprefix("0x"))
    _check(sig[64] in (0, 1, 27, 28))
    v = sig[64] if sig[64] < 2 else sig[64] - 27
    _check(type(obj["recovery_id"]) is int and obj["recovery_id"] in (v, 27 + v))
    return sig, v


def _sign(binary, identity, home, name, s):
    # Only the PUBLIC unsigned RLP is passed in argv. Never use send-tx.
    _check(_identity(binary) == identity and identity[-1] == OFFICIAL)
    args = [
        str(binary),
        "sign",
        "tx",
        "--wallet",
        name,
        "--index",
        str(reviewed.payer_index if s["action"] == "fund" else reviewed.builder_index),
        "--chain",
        str(s["chainId"]),
        "--tx",
        "0x" + _wire(s).hex(),
        "--json",
    ]
    with tempfile.TemporaryDirectory(prefix="rvp-sign-") as td:
        env = dict(
            HOME=str(home),
            CFFIXED_USER_HOME=str(home),
            PATH="/usr/bin:/bin",
            TMPDIR=td,
            LC_ALL="C",
        )
        proc = subprocess.run(
            [
                "/usr/bin/sandbox-exec",
                "-p",
                "(version 1)(allow default)(deny network*)",
                *args,
            ],
            shell=False,
            cwd=td,
            env=env,
            close_fds=True,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            timeout=12,
            check=False,
        )
        _check(proc.returncode == 0 and _identity(binary) == identity)
        obj = parse(proc.stdout)
        sig, v = _decode(obj)
        fields = rlp.decode(_wire(s)[1:])
        encoded = (
            "0x02"
            + rlp.encode(
                fields
                + [
                    v,
                    int.from_bytes(sig[:32], "big"),
                    int.from_bytes(sig[32:64], "big"),
                ]
            ).hex()
        )
        return encoded, ows_live._verify_envelope(encoded, _wire(s), s)


def submit(
    plan,
    *,
    binary,
    home,
    wallet_name,
    state_dir,
    authorize,
    readers=None,
    prefetch=None,
):
    """Trusted host only. No external request handler. The host must pin and authorize each phase independently."""
    result = dict(state="rejected", retry=False)
    try:
        p = _original(plan)
        if prefetch is not None:
            prefetch = json.loads(canonical(prefetch))
            official_prefetch.open_once(p, prefetch)
        binary = Path(binary)
        home = Path(home)
        _check(re.fullmatch("[A-Za-z0-9][A-Za-z0-9_-]{0,68}", wallet_name))
        _check(
            home.is_absolute()
            and home.resolve(strict=True) == home
            and home.is_dir()
            and home.stat().st_uid == os.getuid()
            and not home.stat().st_mode & 0o022
        )
        marker = home / "test-marker.json"
        if p["policy"]["chainId"] == 31337:
            _check(not home.stat().st_mode & 0o077)
            lock_dir = home
            _check(
                marker.is_file()
                and not marker.is_symlink()
                and marker.stat().st_uid == os.getuid()
                and not marker.stat().st_mode & 0o077
            )
            _check(canonical(parse(marker.read_bytes())) == canonical(p["policy"]))
        else:
            _check(
                not marker.exists()
                and readers is None
                and home == Path.home().resolve()
            )
            lock_dir = Path(state_dir).parent
            _check(
                lock_dir.is_absolute()
                and lock_dir.resolve(strict=True) == lock_dir
                and lock_dir.stat().st_uid == os.getuid()
                and not lock_dir.stat().st_mode & 0o077
            )
        identity = _identity(binary)
        _check(identity[-1] == OFFICIAL)
        _check(resource.getrlimit(resource.RLIMIT_CORE)[0] == 0)
        c = _config(p["policy"], state_dir)
        ref = digest(p)
        reads = _readers(p, readers)
        with closing(database(c)) as db:
            prior = db.execute(
                "SELECT tx,state FROM requests WHERE request=?", (p["requestId"],)
            ).fetchone()
            if prior:
                return dict(state="unknown", txHash=prior["tx"], retry=False)
            _precedent(db, c, p, reads)
            _live(p, reads, prefetch=prefetch)
            _auth(p, authorize, "reserve")
            journal.put(db, c, p)
            journal.reserve(db, c, ref, p)
            result["state"] = "unknown"
            ows_live._lock(lock_dir, c, p)
            _live(p, reads, prefetch=prefetch)
            _auth(p, authorize, "sign")
            _check(p["quote"]["expiresAt"] - now() >= reviewed.minimum_time_left)
            encoded, txid = _sign(binary, identity, home, wallet_name, p["step"])
            ows_live._remember(lock_dir, c, p, txid)
            result["txHash"] = txid
            _live(p, reads, prefetch=prefetch)
            _auth(p, authorize, "post")
            ows_live._post(c, encoded, txid)
            result["state"] = "pending"
    except Exception:
        pass
    return result
~~~
