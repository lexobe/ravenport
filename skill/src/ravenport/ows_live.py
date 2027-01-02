"""Explicit OWS integration. No import/export operations or user-supplied packets.

A one-use loopback boundary accepts exactly one transaction from the pinned
OWS command. It checks the complete signed envelope, then submits it once
to the previously selected endpoint with redirects and retries disabled.
"""

import http.client
from http.server import BaseHTTPRequestHandler, HTTPServer
import json
import os
from pathlib import Path
import re
import secrets
from socketserver import TCPServer
import sqlite3
import subprocess
import tempfile
import threading
from urllib.parse import urlsplit

import rlp
from eth_account import Account
from eth_account.typed_transactions.set_code_transaction import Authorization
from eth_keys import keys
from eth_utils import keccak
from .common import ENDPOINTS, canonical, digest, now, rpc
from .market.listings import parse, require, address
from .probe import _identity
from .profiles import RELEASE_CANDIDATE
from .release_guard import validate


def _raw(s):
    return bytes.fromhex(s.removeprefix("0x"))


def _authorization(step, components):
    target = _raw(step["authorizationTarget"])
    auth = Authorization(
        chainId=step["chainId"], address=target, nonce=step["authorizationNonce"]
    )
    signer = keys.Signature(vrs=tuple(components)).recover_public_key_from_msg_hash(
        auth.hash()
    )
    require(signer.to_address() == step["sender"], "Unexpected authorization signer")
    return [step["chainId"], target, step["authorizationNonce"], *components]


def _unsigned(step, auth):
    fields = [
        step["chainId"],
        step["nonce"],
        step["maxPriorityFeePerGas"],
        step["maxFeePerGas"],
        step["gasLimit"],
        _raw(step["to"]),
        step["valueWei"],
        _raw(step["data"]),
        [],
    ]
    if auth is not None:
        fields.append([auth])
    return bytes([4 if auth else 2]) + rlp.encode(fields)


def _verify_envelope(encoded, expected, step):
    raw = _raw(encoded)
    require(raw[0] == expected[0], "Wrong transaction type")
    fields = rlp.decode(raw[1:], strict=True)
    require(
        type(fields) is list
        and rlp.encode(fields[:-3]) == expected[1:]
        and rlp.encode(fields) == raw[1:],
        "Envelope differs from review",
    )
    require(
        Account.recover_transaction(raw).lower() == step["sender"], "Unexpected payer"
    )
    return "0x" + keccak(raw).hex()


def _post(c, encoded, tid):
    # This is the sole outward write for the approved step. No redirect, fallback or retry.
    url = c["rpc"]
    parts = urlsplit(url)
    if c["chainId"] == 31337:
        require(
            c.get("softwareOnly") is True
            and re.fullmatch(r"http://127\.0\.0\.1:[1-9][0-9]{3,4}", url),
            "Only a local receiver is permitted",
        )
        client = http.client.HTTPConnection
    else:
        if c["chainId"] == 84532 or "executionProfile" in c or "readerProfile" in c:
            from .execution import check

            check(c)
        require(url in ENDPOINTS[c["chainId"]], "Unapproved broadcast endpoint")
        client = http.client.HTTPSConnection
    conn = client(parts.hostname, parts.port, timeout=12)
    try:
        body = canonical(
            dict(jsonrpc="2.0", id=1, method="eth_sendRawTransaction", params=[encoded])
        ).encode()
        conn.request("POST", "/", body, {"Content-Type": "application/json"})
        res = conn.getresponse()
        require(res.status == 200, "No verified acknowledgement")
        msg = parse(res.read(16384))
        require(
            msg.get("result") == tid
            and msg.get("id") == 1
            and msg.get("jsonrpc") == "2.0"
            and "error" not in msg,
            "Unverified acknowledgement",
        )
    finally:
        conn.close()


class _Server(HTTPServer):
    allow_reuse_address = False

    def server_bind(self):
        TCPServer.server_bind(self)
        self.server_name = "127.0.0.1"
        self.server_port = self.server_address[1]

    def get_request(self):
        conn, peer = super().get_request()
        conn.settimeout(4)
        return conn, peer

    def handle_error(self, *args):
        pass


def _once(c, body, permit, wire, invoke, precheck, remember):
    step = body["step"]
    route = "/" + secrets.token_hex(24)
    state = {"attempt": False, "ack": None}
    cancelled = threading.Event()

    class Gate(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_POST(self):
            try:
                require(
                    self.path == route
                    and self.client_address[0] == "127.0.0.1"
                    and not state["attempt"],
                    "Not accepted",
                )
                state["attempt"] = True
                size = int(self.headers["Content-Length"])
                require(
                    0 < size < 262144 and not self.headers.get("Transfer-Encoding"),
                    "Bad size",
                )
                obj = parse(self.rfile.read(size))
                require(
                    obj["method"] == "eth_sendRawTransaction"
                    and obj["jsonrpc"] == "2.0"
                    and type(obj["id"]) is int,
                    "Wrong operation",
                )
                (packet,) = obj["params"]
                tid = _verify_envelope(packet, wire, step)
                precheck()
                require(now() < permit["expiresAt"], "Expired")
                require(not cancelled.is_set(), "Signer stopped")
                remember(tid)
                require(
                    not cancelled.is_set() and now() < permit["expiresAt"],
                    "Permission expired before delivery",
                )
                _post(c, packet, tid)
                state["ack"] = tid
                reply = canonical(
                    dict(jsonrpc="2.0", id=obj["id"], result=tid)
                ).encode()
                code = 200
            except Exception:
                code = 400
                reply = b"{}"
            self.send_response_only(code)
            self.send_header("Content-Length", str(len(reply)))
            self.send_header("Content-Type", "application/json")
            self.send_header("Connection", "close")
            self.end_headers()
            self.wfile.write(reply)

    with _Server(("127.0.0.1", 0), Gate) as server:
        thread = threading.Thread(
            target=server.serve_forever, args=(0.05,), daemon=True
        )
        thread.start()
        try:
            output = invoke(server.server_port, route, wire)
        finally:
            cancelled.set()
            server.shutdown()
            thread.join(timeout=5)
        require(
            not thread.is_alive()
            and state["ack"]
            and output.get("tx_hash") == state["ack"],
            "Unverified handoff",
        )
        return state["ack"]


class Session:
    def __init__(self, *, binary, home, name, index, registration=None):
        self.registration = registration
        self.binary = Path(binary)
        self.home = Path(home)
        self.name = name
        self.index = index
        self.fingerprint = _identity(self.binary)
        require(
            self.fingerprint[-1] == RELEASE_CANDIDATE,
            "Not a compatible OWS pipe binary",
        )
        require(
            type(index) is int
            and 0 <= index < 2**31
            and re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_-]{0,68}", name),
            "Invalid OWS selection",
        )
        require(
            self.home.is_absolute()
            and self.home.resolve(strict=True) == self.home
            and self.home.is_dir()
            and self.home.stat().st_uid == os.getuid()
            and not self.home.stat().st_mode & 0o077,
            "Use an isolated, owner-only home",
        )
        require(
            (self.home / ".ows").is_dir() and not (self.home / ".ows").is_symlink(),
            "Wallet home unavailable",
        )

    def _command(self, chain, *, step=None, wire=None, port=None, path=None):
        require(_identity(self.binary) == self.fingerprint, "Wallet program changed")
        require(chain in (31337, 84532, 8453), "Unknown chain")
        options = [
            "--wallet",
            self.name,
            "--chain",
            str(chain),
            "--index",
            str(self.index),
        ]
        payload = b""
        rule = "(version 1)(allow default)(deny network*)"
        if step is None:
            args = ["wallet", "list"]
        elif wire is None:
            require(
                step["action"] in ("delegate", "clearDelegate"),
                "No delegation instruction",
            )
            args = [
                "sign",
                "authorization",
                *options,
                "--address",
                step["authorizationTarget"],
                "--nonce",
                str(step["authorizationNonce"]),
                "--json",
            ]
        else:
            require(
                type(port) is int
                and 1024 <= port <= 65535
                and re.fullmatch("/[0-9a-f]{48}", path),
                "Only a fixed loopback check is permitted",
            )
            args = [
                "sign",
                "send-tx",
                *options,
                "--json",
                "--tx",
                "-",
                "--rpc-url",
                f"http://127.0.0.1:{port}{path}",
            ]
            payload = b"0x" + wire.hex().encode() + b"\n"
            rule += f'(allow network-outbound (remote ip "localhost:{port}"))'
        require(
            Path("/usr/bin/sandbox-exec").is_file(), "Tested OS containment unavailable"
        )
        with tempfile.TemporaryDirectory(prefix="rvp-ows-") as tmp:
            env = dict(
                HOME=str(self.home),
                PATH="/usr/bin:/bin",
                TMPDIR=tmp,
                XDG_CONFIG_HOME=str(self.home),
                XDG_CACHE_HOME=tmp,
                NO_PROXY="127.0.0.1",
                CURL_HOME=tmp,
                LC_ALL="C",
            )
            completed = subprocess.run(
                ["/usr/bin/sandbox-exec", "-p", rule, str(self.binary), *args],
                input=payload,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                env=env,
                cwd=tmp,
                timeout=90 if wire is not None else 35,
                close_fds=True,
                shell=False,
            )
            require(
                completed.returncode == 0
                and _identity(self.binary) == self.fingerprint,
                "OWS command stopped",
            )
            if step is None:
                text = completed.stdout.decode("utf-8", "strict")
                blocks = [
                    b
                    for b in text.split("ID:")
                    if re.search(r"(?m)^Name:\s+" + re.escape(self.name) + r"\s*$", b)
                ]
                require(len(blocks) == 1, "Ambiguous wallet")
                entries = re.findall(
                    r"(?m)^\s*eip155:1(?: \([^\n]*?\))?\s+→\s+(0x[a-fA-F0-9]{40})\s*$",
                    blocks[0],
                )
                require(len(entries) == 1, "Missing default EVM public account")
                return address(entries[0])
            return parse(completed.stdout)

    def inspect(self, c):
        require(
            self.name == c["walletName"]
            and self.index == c["index"]
            and self.fingerprint[-1] == c["providerSha256"],
            "Selected provider changed",
        )
        if c["chainId"] == 31337:
            require(
                c.get("testFixture") is True
                and c.get("softwareOnly") is True
                and c["local"] is True,
                "Isolated test only",
            )
            marker = self.home / "TEST-local-31337.json"
            require(
                marker.is_file()
                and not marker.is_symlink()
                and marker.stat().st_uid == os.getuid()
                and not marker.stat().st_mode & 0o077
                and marker.stat().st_size < 1024,
                "Missing private test marker",
            )
            require(
                parse(marker.read_bytes())
                == {key: c[key] for key in ("walletName", "wallet", "rpc", "chainId")},
                "Different local scope",
            )
        else:
            require(
                not (self.home / "TEST-local-31337.json").exists(),
                "Local-only identity",
            )
        default = self._command(c["chainId"])
        if self.index:
            from .admission import registered

            registered(c, self.registration, default)
        else:
            require(default == c["wallet"], "Selected account does not match")
        return dict(send=True, delegate=True, clear=True)


def _operation(c, body):
    # The business key must survive a new request id, fee quote, state directory or nonce.
    s = body["step"]
    d = body["intent"]
    prefix = [s["chainId"], s["sender"], c["nesp"], s["action"]]
    if s["action"] == "create":
        return digest(prefix + [d["agreement"]])
    if s["action"] in (
        "fund",
        "increasePrice",
        "increaseBond",
        "pay",
        "accept",
        "acceptProposal",
        "returnPrice",
        "releaseBond",
    ):
        return digest(
            prefix
            + [
                d.get("orderId"),
                d.get("agreement"),
                body["preview"].get("termsHash"),
                s["data"],
                s["valueWei"],
            ]
        )
    return digest(prefix + [s["nonce"]])


def _attempts(home):
    dbpath = home / "ravenport-reservations.sqlite3"
    require(not dbpath.is_symlink(), "Invalid reservation path")
    db = sqlite3.connect(dbpath, timeout=3)
    db.execute("PRAGMA synchronous=FULL")
    return db


def _lock(home, c, body):
    from contextlib import closing

    s = body["step"]
    actor = digest([s["chainId"], s["sender"]])
    location = c.get("stateDir")
    require(location or c.get("softwareOnly") is True, "Missing persistent journal")
    with closing(_attempts(home)) as db, db:
        db.execute("BEGIN IMMEDIATE")
        db.execute(
            "CREATE TABLE IF NOT EXISTS attempts(intent TEXT UNIQUE,slot TEXT UNIQUE,ref TEXT UNIQUE,tx TEXT UNIQUE)"
        )
        db.execute(
            "CREATE TABLE IF NOT EXISTS slots(actor TEXT,n INTEGER,PRIMARY KEY(actor,n))"
        )
        db.execute(
            "CREATE TABLE IF NOT EXISTS journals(actor TEXT PRIMARY KEY, location TEXT)"
        )
        binding = digest(location)
        db.execute("INSERT OR IGNORE INTO journals VALUES(?,?)", (actor, binding))
        require(
            db.execute(
                "SELECT location FROM journals WHERE actor=?", (actor,)
            ).fetchone()
            == (binding,),
            "Different state directory for this payer",
        )
        try:
            db.execute(
                "INSERT INTO attempts(intent,slot,ref) VALUES(?,?,?)",
                (_operation(c, body), digest([actor, s["nonce"]]), digest(body)),
            )
            for n in (s["nonce"], s["authorizationNonce"]):
                if n is not None:
                    db.execute("INSERT INTO slots VALUES(?,?)", (actor, n))
        except sqlite3.IntegrityError:
            raise ValueError("Intent or nonce already reserved") from None


def _remember(home, c, body, tid):
    from contextlib import closing

    ref = digest(body)
    # Only the public hash is retained. Both commits precede the only possible network write.
    if c.get("stateDir"):
        from .common import database

        with closing(database(c)) as journal, journal:
            changed = journal.execute(
                "UPDATE requests SET tx=? WHERE ref=? AND scope=? AND tx IS NULL AND state IN ('submitting','unknown')",
                (tid, ref, body["scope"]),
            )
            require(changed.rowcount == 1, "No matching durable reservation")
    with closing(_attempts(home)) as db, db:
        changed = db.execute(
            "UPDATE attempts SET tx=? WHERE ref=? AND tx IS NULL", (tid, ref)
        )
        require(changed.rowcount == 1, "Cannot journal the reviewed hash")


def submit_approved(config, body, permit, session, *, admission=None):
    """Run once after a durable business reservation. Return only a locally verified hash."""
    c = json.loads(canonical(config))
    body = json.loads(canonical(body))
    permit = json.loads(canonical(permit))
    require(type(session) is Session, "Explicit OWS selection required")
    validate(c, body, permit)
    s = body["step"]
    chain = c["chainId"]

    def current():
        require(now() < permit["expiresAt"], "Expired permission")
        r = rpc(c)
        require(
            all(
                int(r("eth_getTransactionCount", s["sender"], t), 16) == s["nonce"]
                for t in ("pending", "latest")
            ),
            "Nonce changed",
        )
        needed = (
            body.get("feeBounds", {}).get("totalMaxWei", s["gasCostLimitWei"])
            + s["valueWei"]
            + body["exitReserveWei"]
        )
        require(
            int(r("eth_getBalance", s["sender"], "latest"), 16) >= needed,
            "Insufficient funds",
        )
        expected = (
            "0xef0100" + c["delegate"][2:]
            if s["action"] in ("accept", "clearDelegate")
            else "0x"
        )
        require(
            r("eth_getCode", s["sender"], "latest") == expected, "Account code changed"
        )
        if s["authorizationTarget"] is not None:
            require(r("eth_getCode", s["to"], "latest") == "0x", "Outer target changed")
        if chain != 31337:
            from .admission import verify_commit

            verify_commit(c, body, permit, admission, session)
        require(now() < permit["expiresAt"], "Approval window closed")

    if c.get("stateDir"):
        from contextlib import closing
        from .common import database
        from .journal import lookup

        with closing(database(c)) as db:
            row, _ = lookup(db, c, ref=digest(body))
            require(
                row["state"] == "submitting"
                and row["tx"] is None
                and row["reservation"] == canonical([chain, s["sender"], s["nonce"]]),
                "No active reservation",
            )
    else:
        raise ValueError("No journal selected")
    current()
    session.inspect(c)
    _lock(session.home, c, body)
    try:
        current()
        require(permit["expiresAt"] - now() >= 5, "Not enough time to begin signing")
        auth = None
        if s["authorizationTarget"] is not None:
            reply = session._command(chain, step=s)
            signature = _raw(reply["signature"])
            require(
                len(signature) == 65
                and signature[-1] == reply["recovery_id"] in (0, 1),
                "Unexpected OWS response",
            )
            auth = _authorization(
                s,
                (
                    signature[-1],
                    int.from_bytes(signature[:32], "big"),
                    int.from_bytes(signature[32:64], "big"),
                ),
            )
            del reply, signature
        current()
        require(permit["expiresAt"] - now() >= 5, "Not enough time to sign transaction")
        wire = _unsigned(s, auth)
        return _once(
            c,
            body,
            permit,
            wire,
            lambda port, path, payload: session._command(
                chain, step=s, wire=payload, port=port, path=path
            ),
            current,
            lambda tid: _remember(session.home, c, body, tid),
        )
    except Exception:
        raise RuntimeError("Unknown outcome. Reconcile only") from None
