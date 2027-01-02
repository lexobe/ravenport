"""Shared parsing, explicit read scope and private state storage."""

import hashlib
import http.client
import json
import os
from pathlib import Path
import re
import sqlite3
import time
from urllib.parse import urlsplit
from ravenport.market.listings import require, parse, uint
from ravenport.port.issue36.protocol import Snapshot


def canonical(value):
    return json.dumps(value, allow_nan=False, separators=(",", ":"), sort_keys=True)


def digest(value):
    return hashlib.sha256(canonical(value).encode()).hexdigest()


def strict(obj):
    if isinstance(obj, dict):
        for key, val in obj.items():
            require(
                isinstance(key, str)
                and re.sub("[^a-z]", "", key.lower())
                not in {
                    "secret",
                    "mnemonic",
                    "privatekey",
                    "passphrase",
                    "password",
                    "seed",
                    "tokenkey",
                    "raw",
                    "rawtransaction",
                    "signature",
                    "signed",
                    "signaturebytes",
                    "authorizationlist",
                    "signedtransaction",
                    "apikey",
                    "secretkey",
                    "rawsignature",
                    "signedtx",
                    "authsignature",
                    "authorizationtuple",
                    "txbytes",
                    "seedphrase",
                    "mnemonicphrase",
                    "recoveryphrase",
                    "keyfile",
                    "calldata",
                    "calls",
                    "data",
                    "to",
                    "payload",
                },
                "Unsupported input field",
            )
            strict(val)
    elif isinstance(obj, list):
        for val in obj:
            strict(val)
    else:
        require(
            type(obj) in (type(None), int, bool, str), "Expected an integer or a string"
        )


def read_json(data):
    require(0 < len(data) <= 1048576, "Invalid input size")
    value = parse(data)
    require(type(value) is dict, "Supply one JSON object")
    strict(value)
    return value


def read_file(path):
    p = Path(path)
    require(
        p.is_file() and not p.is_symlink() and p.stat().st_size <= 1048576,
        "Invalid input file",
    )
    return read_json(p.read_bytes())


def now():
    return int(time.time())


def ident(value):
    require(
        type(value) is str and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,95}", value),
        "Invalid identifier",
    )
    return value


ENDPOINTS = {
    84532: ("https://sepolia.base.org", "https://base-sepolia-rpc.publicnode.com"),
    8453: ("https://mainnet.base.org", "https://base-rpc.publicnode.com"),
}


def check_version(config):
    if "testRoles" in config:
        from .execution import test_roles

        test_roles(config)
    elif "executionProfile" in config:
        from .execution import check

        check(config)
    for field in ("version", "protocol"):
        if field in config:
            require(
                type(config[field]) is int and config[field] == 36,
                "Only protocol version 36 is supported",
            )
    if "chainId" in config:
        require(
            uint(config["chainId"]) in (84532, 31337)
            or (config["chainId"] == 8453 and config.get("network") == "base-mainnet"),
            "Unsupported or implicit network",
        )


def reader_endpoints(config):
    if "executionProfile" in config:
        from .execution import PAIR, check

        check(config)
        return PAIR
    if "readerProfile" in config:
        from .paired import PAIR, check

        check(config)
        return PAIR
    return ENDPOINTS[config["chainId"]]


def rpc(config, *, secondary_source=False):
    check_version(config)
    chain = uint(config["chainId"])
    url = config["rpc"]
    if secondary_source:
        require(
            "readerProfile" in config or "executionProfile" in config,
            "An explicit reader profile is required",
        )
        url = reader_endpoints(config)[1]
    if chain == 31337:
        require(
            config.get("local") is True
            and re.fullmatch(r"http://127\.0\.0\.1:[1-9][0-9]{3,4}", url),
            "Only a dedicated loopback node is accepted",
        )
    else:
        require(
            chain in ENDPOINTS
            and config.get("local", False) is False
            and url in reader_endpoints(config)
            and not config.get("testFixture")
            and not config.get("softwareOnly")
            and not config.get("offlineRecords"),
            "Unsupported public read endpoint",
        )
    parts = urlsplit(url)
    client = (
        http.client.HTTPConnection if chain == 31337 else http.client.HTTPSConnection
    )

    # A reader is scoped to a single host. Reuse its TLS connection for sequential reads only.
    conn = None if secondary_source else client(parts.hostname, parts.port, timeout=8)

    def read(method, *args):
        allowed = {
            "eth_chainId",
            "eth_getBlockByNumber",
            "eth_getStorageAt",
            "eth_getBalance",
            "eth_getCode",
            "eth_getTransactionCount",
            "eth_getLogs",
            "eth_call",
            "eth_getTransactionReceipt",
            "eth_getTransactionByHash",
            "eth_estimateGas",
        }
        require(
            method in allowed
            or (
                chain == 31337
                and method in ("anvil_nodeInfo", "eth_accounts", "web3_clientVersion")
            ),
            "Read only",
        )
        if secondary_source:
            from .paired import secondary

            if "executionProfile" in config and method in (
                "eth_getTransactionByHash",
                "eth_getTransactionReceipt",
            ):
                from .paired import lookup_transaction

                return lookup_transaction(method, *args)
            return secondary(method, *args)
        try:
            payload = canonical(
                dict(jsonrpc="2.0", id=1, method=method, params=args)
            ).encode()
            conn.request("POST", "/", payload, {"Content-Type": "application/json"})
            response = conn.getresponse()
            require(response.status == 200, "Read endpoint unavailable")
            body = response.read(8388609)
            require(len(body) <= 8388608, "Oversize response")
            msg = parse(body)
            require(
                msg["jsonrpc"] == "2.0" and msg["id"] == 1 and "error" not in msg,
                "RPC rejected the read or simulation",
            )
            return msg["result"]
        except Exception:
            conn.close()
            raise

    require(int(read("eth_chainId"), 16) == chain, "Wrong chain")
    if chain == 31337:
        if config.get("softwareOnly") is True:
            require(
                read("web3_clientVersion") == "TEST-Ravenport-Software/1"
                and read("eth_accounts") == [],
                "Not a software receiver",
            )
        else:
            info = read("anvil_nodeInfo")
            require(
                info["forkConfig"].get("forkUrl") is None
                and read("eth_accounts") == [],
                "Local upstream is forbidden",
            )

    def paged(method, *args):
        if method != "eth_getLogs" or chain == 31337:
            return read(method, *args)
        (query,) = args
        start, end = (int(query[k], 16) for k in ("fromBlock", "toBlock"))
        require(0 <= start <= end, "Invalid log range")
        results = []
        seen = set()
        ranges = ((lo, min(lo + 199, end)) for lo in range(start, end + 1, 200))
        from itertools import islice

        def pages():
            while bounds := list(islice(ranges, 8 if secondary_source else 1)):
                filters = [
                    dict(query, fromBlock=hex(lo), toBlock=hex(hi)) for lo, hi in bounds
                ]
                if secondary_source:
                    from .paired import secondary_pages

                    replies = secondary_pages(filters)
                else:
                    replies = [read(method, filters[0])]
                for (lo, hi), reply in zip(bounds, replies, strict=True):
                    yield lo, hi, reply

        for first, last, page in pages():
            require(type(page) is list, "Incomplete log page")
            for row in page:
                key = row["blockHash"], row["logIndex"]
                require(
                    first <= int(row["blockNumber"], 16) <= last
                    and key not in seen
                    and row["removed"] is False,
                    "Invalid log page",
                )
                seen.add(key)
                results.append(row)
        return results

    from .history import attach

    return attach(paged, config, source=url)


def route(c, read, tag="latest"):
    s = Snapshot(read, c, tag=tag, public=True)
    s.market()
    s.validator()
    s.fee(0)
    s.check()
    return s


def scope(c):
    return digest(
        {
            k: c.get(k)
            for k in (
                "chainId",
                "proxy",
                "nesp",
                "implementation",
                "registry",
                "registryHash",
                "runtimeKeccak256",
                "delegate",
                "delegateHash",
                "recipient",
                "validator",
                "validatorHash",
                "wallet",
                "executor",
                "walletName",
                "index",
                "rpc",
                "fromBlock",
                "testFixture",
                "offlineRecords",
                "walletProfile",
                "providerSha256",
                "softwareOnly",
                "network",
                "secondaryRpc",
                "trustDigest",
                "maxBps",
                "bps",
                "registryImplementation",
                "registryImplementationHash",
                "noteImplementations",
                *(("testRoles",) if "testRoles" in c else ()),
                *(("executionProfile",) if "executionProfile" in c else ()),
                *(("readerProfile",) if "readerProfile" in c else ()),
                *(("historyDigest",) if "historyDigest" in c else ()),
            )
        }
    )


def database(c):
    require(
        (c.get("local") is True and c.get("chainId") == 31337)
        or (
            c.get("chainId") in ENDPOINTS
            and not c.get("local")
            and not c.get("offlineRecords")
        ),
        "Request storage requires an explicit chain",
    )
    home = Path(c["stateDir"])
    require(
        home.is_absolute() and home.resolve() == home,
        "Use a private absolute state directory",
    )
    home.mkdir(mode=0o700, parents=True, exist_ok=True)
    d = home.stat()
    require(
        d.st_uid == os.getuid() and not d.st_mode & 0o077, "State must be owner-only"
    )
    dbpath = home / "requests.sqlite3"
    require(not dbpath.is_symlink(), "Invalid state file")
    db = sqlite3.connect(dbpath, timeout=5)
    db.row_factory = sqlite3.Row
    db.executescript(
        """
    PRAGMA synchronous=FULL;
    CREATE TABLE IF NOT EXISTS requests(
      ref TEXT PRIMARY KEY, request TEXT NOT NULL UNIQUE, scope TEXT NOT NULL,
      body TEXT NOT NULL, state TEXT NOT NULL, tx TEXT, result TEXT, reservation TEXT UNIQUE);
    CREATE TABLE IF NOT EXISTS business(
      operation TEXT PRIMARY KEY, ref TEXT NOT NULL);
    """
    )
    return db
