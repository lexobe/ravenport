"""Optional TEST #36 software-only OWS interoperability check.

Never starts on import or pytest collection. An explicitly authorized local run
needs the pinned pipe binary, a disposable temporary parent and an isolated
interpreter. Only fixed synthetic actions are accepted. No EVM, RPC upstream,
user account, supplied intent, stored signed bytes or production route.
The delegate response is deliberately dropped after verified receipt. The
test reconciles the reserved hash against independent model observations
before clearing the simulated delegation. It never resubmits.
"""

from __future__ import annotations

import argparse
from contextlib import contextmanager
import hashlib
from http.server import BaseHTTPRequestHandler, HTTPServer
import json
import os
from pathlib import Path
import re
from socketserver import TCPServer
import subprocess
import sys
import tempfile
import threading
import time

CHAIN = 31337
ZERO = "0x" + "00" * 20
BINARY = "ca13c0558e083b2ebbb6673a9c3f15bf18305316e94505087ffb849340a6eb32"
NAME = "TEST-software-only"
CLIENT = "TEST-Ravenport-Software/1"
ACTIONS = ("delegate", "clearDelegate", "withdraw")
NONCES = (0, 2, 4, 5)
GAS, MAX_PRICE, TIP = 80000, 10, 1
WITHDRAW = "0x51cff8d9" + "00" * 32


def require(condition):
    if not condition:
        raise ValueError("TEST software boundary mismatch")


def synthetic(label):
    return "0x" + hashlib.sha256(("TEST-only-" + label).encode()).hexdigest()[-40:]


CORE = synthetic("nesp")
EXECUTOR = synthetic("executor")
HELPER = synthetic("delegate")
MARKER = "0xef0100" + HELPER[2:]


def envelope(index):
    require(type(index) is int and 0 <= index < len(ACTIONS))
    return (
        (CORE, WITHDRAW, None)
        if ACTIONS[index] == "withdraw"
        else (EXECUTOR, "0x", HELPER if ACTIONS[index] == "delegate" else ZERO)
    )


def validate_wire(payload, index, sender):
    """Recover and compare both identities in memory. Retain only the hash."""
    import rlp
    from eth_account import Account
    from eth_account.typed_transactions.set_code_transaction import Authorization
    from eth_keys import keys
    from eth_keys.constants import SECPK1_N
    from eth_utils import keccak

    def number(field):
        require(
            type(field) is bytes and len(field) <= 32 and not field.startswith(b"\0")
        )
        return int.from_bytes(field, "big")

    def vrs(fields):
        v, r, s = map(number, fields)
        require(v in (0, 1) and 0 < r < SECPK1_N and 0 < s <= SECPK1_N // 2)
        return v, r, s

    to, data, target = envelope(index)
    kind = 4 if target else 2
    require(
        type(payload) is str and re.fullmatch("0x(?:[a-fA-F0-9]{2}){1,1024}", payload)
    )
    wire = bytes.fromhex(payload[2:])
    require(wire[0] == kind)
    parts = rlp.decode(wire[1:], strict=True)
    require(type(parts) is list and len(parts) == (13 if target else 12))
    require(rlp.encode(parts) == wire[1:])
    require(list(map(number, parts[:5])) == [CHAIN, NONCES[index], TIP, MAX_PRICE, GAS])
    require(parts[5:9] == [bytes.fromhex(to[2:]), b"", bytes.fromhex(data[2:]), []])
    vrs(parts[-3:])
    require(Account.recover_transaction(wire).lower() == sender)
    if target:
        require(type(parts[9]) is list and len(parts[9]) == 1)
        (auth,) = parts[9]
        require(type(auth) is list and len(auth) == 6)
        require(number(auth[0]) == CHAIN and auth[1] == bytes.fromhex(target[2:]))
        require(number(auth[2]) == NONCES[index] + 1)
        message = Authorization(chainId=CHAIN, address=auth[1], nonce=NONCES[index] + 1)
        authority = keys.Signature(vrs=vrs(auth[3:])).recover_public_key_from_msg_hash(
            message.hash()
        )
        require(authority.to_address().lower() == sender)
    return "0x" + keccak(wire).hex()


def block_hash(height):
    return "0x" + hashlib.sha256(f"TEST-software-block-{height}".encode()).hexdigest()


def reserved_hash(home, ref):
    """Read just this test reservation via a fresh read-only connection."""
    import sqlite3
    from contextlib import closing

    path = home / "ravenport-reservations.sqlite3"
    require(
        path.is_file() and not path.is_symlink() and path.stat().st_uid == os.getuid()
    )
    require(
        home.name.startswith("TEST-vault-")
        and home.parent.name.startswith("TEST-loopback-")
    )
    with closing(
        sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=1)
    ) as db:
        (entry,) = db.execute("SELECT tx FROM attempts WHERE ref=?", (ref,)).fetchall()
    (txid,) = entry
    require(type(txid) is str and re.fullmatch(r"0x[0-9a-f]{64}", txid))
    return txid


class Ledger:
    """A fixed local receipt model. It never stores transaction bytes or signatures."""

    def __init__(self, sender, home):
        require(
            re.fullmatch("0x[0-9a-f]{40}", sender)
            and sender not in (ZERO, CORE, EXECUTOR, HELPER)
        )
        self.sender = sender
        self.home = home
        self.ref = None
        self.submissions = 0
        self.dropped = False
        self.hashes = []
        self.times = [int(time.time())]
        self.armed = False
        self.attempts = 0
        self.lock = threading.Lock()

    def arm(self, index, ref):
        with self.lock:
            require(not self.armed and self.attempts == len(self.hashes) == index < 3)
            require(self.submissions == index)
            self.ref = ref
            self.armed = True

    def height(self, tag):
        if tag in ("latest", "pending"):
            return len(self.hashes)
        require(tag in [hex(i) for i in range(len(self.hashes) + 1)])
        return int(tag, 16)

    def header(self, height):
        h = self.hashes[height - 1 : height] if height else []
        return dict(
            number=hex(height),
            hash=block_hash(height),
            parentHash=block_hash(height - 1),
            timestamp=hex(self.times[height]),
            transactions=h,
            testSoftwareOnly=True,
        )

    def facts(self, i):
        to, data, target = envelope(i)
        h = self.header(i + 1)
        tid = self.hashes[i]
        common = dict(
            chainId=hex(CHAIN),
            blockHash=h["hash"],
            blockNumber=h["number"],
            transactionIndex="0x0",
            to=to,
            type=hex(4 if target else 2),
            testSoftwareOnly=True,
            **{"from": self.sender},
        )
        # Only the fields consumed by the journal. No transaction or authorization signature.
        tx = dict(
            common,
            hash=tid,
            nonce=hex(NONCES[i]),
            value="0x0",
            gas=hex(GAS),
            input=data,
            maxFeePerGas=hex(MAX_PRICE),
            maxPriorityFeePerGas=hex(TIP),
            accessList=[],
        )
        if target:
            tx["authorizationList"] = [
                dict(address=target, chainId=hex(CHAIN), nonce=hex(NONCES[i] + 1))
            ]
        rc = dict(
            common,
            transactionHash=tid,
            status="0x1",
            gasUsed=hex(50000),
            effectiveGasPrice="0x1",
            logs=[],
        )
        return tx, rc

    def request(self, method, params):
        require(type(params) is list)
        with self.lock:
            fixed = {
                "eth_chainId": hex(CHAIN),
                "web3_clientVersion": CLIENT,
                "eth_accounts": [],
            }
            if method in fixed:
                require(not params)
                return fixed[method]
            if method == "eth_sendRawTransaction":
                self.submissions += 1
                require(self.armed and len(params) == 1)
                self.armed = False
                self.attempts += 1
                tid = validate_wire(params[0], len(self.hashes), self.sender)
                require(tid not in self.hashes)
                # Check that a distinct SQLite reader can already see the
                # independently recovered wire hash before recording this receipt.
                require(reserved_hash(self.home, self.ref) == tid)
                self.hashes.append(tid)
                self.times.append(max(self.times[-1], int(time.time())))
                return tid
            if method == "eth_getBlockByNumber":
                tag, full = params
                require(type(full) is bool)
                height = self.height(tag)
                result = self.header(height)
                if full and height:
                    result["transactions"] = [self.facts(height - 1)[0]]
                return result
            if method in ("eth_getTransactionReceipt", "eth_getTransactionByHash"):
                (tid,) = params
                require(tid in self.hashes)
                tx, rc = self.facts(self.hashes.index(tid))
                return tx if method == "eth_getTransactionByHash" else rc
            address, tag = params
            height = self.height(tag)
            if method == "eth_getCode":
                require(address in (self.sender, EXECUTOR, HELPER, CORE))
                return MARKER if address == self.sender and height == 1 else "0x"
            require(address == self.sender)
            if method == "eth_getBalance":
                return hex(10000000 - height * 50000 + (60 if height == 3 else 0))
            require(method == "eth_getTransactionCount")
            return hex(NONCES[height])


def unique(fields):
    result = dict(fields)
    require(len(fields) == len(result))
    return result


class Receiver(BaseHTTPRequestHandler):
    """No access log, request echo, redirection, host lookup, relay or retry."""

    def log_message(self, *args):
        pass

    def send_error(self, code, message=None, explain=None):
        self.close_connection = True

    def do_POST(self):
        self.close_connection = True
        try:
            require(self.client_address[0] == "127.0.0.1" and self.path == "/")
            require(self.headers.get_all("Host") == [self.server.host])
            require(
                "Transfer-Encoding" not in self.headers and "Origin" not in self.headers
            )
            require(
                "Expect" not in self.headers and "Authorization" not in self.headers
            )
            (length,) = self.headers.get_all("Content-Length")
            require(length.isdecimal() and 0 < int(length) <= 8192)
            body = self.rfile.read(int(length))
            require(len(body) == int(length))
            msg = json.loads(body, object_pairs_hook=unique)
            require(
                type(msg) is dict and set(msg) == {"id", "jsonrpc", "method", "params"}
            )
            require(
                msg["jsonrpc"] == "2.0"
                and type(msg["id"]) is int
                and 0 <= msg["id"] < 2**63
            )
            result = self.server.ledger.request(msg["method"], msg["params"])
            if (
                msg["method"] == "eth_sendRawTransaction"
                and len(self.server.ledger.hashes) == 1
            ):
                # Close without any HTTP reply only after accepting the type-4 grant.
                self.server.ledger.dropped = True
                return
            out = json.dumps(dict(id=msg["id"], jsonrpc="2.0", result=result)).encode()
            del body, msg
            code = 200
        except Exception:
            out, code = b"{}", 400
        self.send_response_only(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(out)))
        self.send_header("Connection", "close")
        self.end_headers()
        self.wfile.write(out)


class Loopback(HTTPServer):
    allow_reuse_address = False

    def server_bind(self):
        require(self.server_address == ("127.0.0.1", 0))
        TCPServer.server_bind(self)
        self.host = f"127.0.0.1:{self.server_address[1]}"

    def get_request(self):
        conn, peer = super().get_request()
        conn.settimeout(3)
        return conn, peer

    def handle_error(self, request, client_address):
        pass


@contextmanager
def serve(ledger):
    with Loopback(("127.0.0.1", 0), Receiver) as server:
        server.ledger = ledger
        worker = threading.Thread(
            target=server.serve_forever, args=(0.05,), daemon=True
        )
        worker.start()
        try:
            yield "http://" + server.host
        finally:
            server.shutdown()
            worker.join(timeout=5)
            require(not worker.is_alive())


def checked_binary(binary):
    require(binary.is_absolute() and binary.resolve(strict=True) == binary)
    require(binary.is_file() and binary.name == "ows" and os.access(binary, os.X_OK))
    require(binary.stat().st_uid == os.getuid() and not binary.stat().st_mode & 0o022)
    with binary.open("rb") as stream:
        require(hashlib.file_digest(stream, "sha256").hexdigest() == BINARY)


def create_disposable(binary, home):
    """Only the new temporary vault. Extract just its public EVM identifier."""
    require(not list(home.iterdir()) and home.stat().st_mode & 0o777 == 0o700)
    env = dict(
        HOME=str(home),
        TMPDIR=str(home),
        XDG_CONFIG_HOME=str(home),
        XDG_CACHE_HOME=str(home),
        PATH="/usr/bin:/bin",
        LC_ALL="C",
    )

    def invoke(*args):
        checked_binary(binary)
        cmd = [
            "/usr/bin/sandbox-exec",
            "-p",
            "(version 1)(allow default)(deny network*)",
            str(binary),
            "wallet",
            *args,
        ]
        proc = subprocess.run(
            cmd,
            cwd=home,
            env=env,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            close_fds=True,
            timeout=35,
        )
        require(proc.returncode == 0)
        return proc.stdout.decode()

    require(invoke("info").splitlines()[0] == "Vault path: " + str(home / ".ows"))
    output = invoke("create", "--name", NAME)
    (address,) = re.findall(
        r"eip155:1(?: \([^\n]*?\))?\s+→\s+(0x[a-fA-F0-9]{40})\b", output
    )
    del output
    return address.lower()


def fixture(config, ledger, index):
    """One deterministic synthetic intent per phase, with fresh timestamps only."""
    from ravenport.common import digest, now, scope

    name = ACTIONS[index]
    nonce = NONCES[index]
    to, data, target = envelope(index)
    expiry = now() + 300
    ident = "TEST-" + name
    intent = dict(
        requestId=ident, expiresAt=expiry, maxFeeWei=GAS * MAX_PRICE, exitReserveWei=500
    )
    preview = dict(
        action=name,
        authorized=False,
        broadcast=False,
        version=36,
        chainId=CHAIN,
        nesp=CORE,
        proxy=config["proxy"],
        wallet=config["wallet"],
        block=hex(index),
        blockHash=block_hash(index),
        observedAt=ledger.times[index],
        calls=[dict(to=to, value="0x0", data=data)],
    )
    if name == "withdraw":
        intent.update(token=ZERO, expectedCredit=60)
        preview.update(asset=ZERO, withdrawable=60)
    else:
        intent.update(orderId=5, agentId=7)
        preview.update(orderId=5, authorizationTarget=target)
        if name == "delegate":
            preview.update(termsHash=block_hash(77), bondRequired=20000, escrow=100000)
    step = dict(
        requestId=ident,
        expiresAt=expiry,
        action=name,
        chainId=CHAIN,
        payer=config["wallet"],
        sender=config["wallet"],
        actor=config["wallet"],
        broadcaster="ows",
        to=to,
        data=data,
        valueWei=0,
        nonce=nonce,
        gasLimit=GAS,
        maxFeePerGas=MAX_PRICE,
        maxPriorityFeePerGas=TIP,
        gasCostLimitWei=GAS * MAX_PRICE,
        authorizationTarget=target,
        authorizationNonce=nonce + 1 if target else None,
    )
    body = dict(
        action=name,
        requestId=ident,
        expiresAt=expiry,
        preview=preview,
        scope=scope(config),
        intent=intent,
        step=step,
        exitReserveWei=500,
    )
    return body, dict(approved=True, expiresAt=expiry - 1, planRef=digest(body))


def readback(url, sender, index, txid):
    """Read the model back over the same loopback endpoint. No redirect following."""
    from http.client import HTTPConnection

    match = re.fullmatch(r"http://127\.0\.0\.1:([1-9][0-9]{3,4})", url)
    require(match and 1024 <= int(match[1]) <= 65535)

    def read(method, *params):
        conn = HTTPConnection("127.0.0.1", int(match[1]), timeout=4)
        try:
            payload = json.dumps(
                dict(jsonrpc="2.0", id=1, method=method, params=params)
            ).encode()
            conn.request("POST", "/", payload, {"Content-Type": "application/json"})
            response = conn.getresponse()
            require(response.status == 200)
            msg = json.loads(response.read(8193), object_pairs_hook=unique)
            require(msg["id"] == 1 and msg["jsonrpc"] == "2.0" and "error" not in msg)
            return msg["result"]
        finally:
            conn.close()

    to, data, target = envelope(index)
    require(read("eth_chainId") == hex(CHAIN) and read("web3_clientVersion") == CLIENT)
    require(read("eth_accounts") == [])
    block = read("eth_getBlockByNumber", "latest", False)
    tx = read("eth_getTransactionByHash", txid)
    receipt = read("eth_getTransactionReceipt", txid)
    require(
        block["transactions"] == [txid]
        and receipt["transactionHash"] == tx["hash"] == txid
    )
    require(receipt["status"] == "0x1" and block["number"] == hex(index + 1))
    for item in (tx, receipt):
        require(
            item["testSoftwareOnly"] is True
            and item["blockHash"] == block["hash"] == block_hash(index + 1)
        )
        require(
            item["from"] == sender
            and item["to"] == to
            and item["chainId"] == hex(CHAIN)
        )
        require(
            item["type"] == ("0x4" if target else "0x2")
            and item["blockNumber"] == block["number"]
        )
        require(item["transactionIndex"] == "0x0")
    require(tx["input"] == data and tx["nonce"] == hex(NONCES[index]))
    if target:
        (auth,) = tx["authorizationList"]
        require(
            auth
            == dict(chainId=hex(CHAIN), nonce=hex(NONCES[index] + 1), address=target)
        )
    else:
        require("authorizationList" not in tx)
    marker = read("eth_getCode", sender, block["number"])
    require(marker == (MARKER if ACTIONS[index] == "delegate" else "0x"))
    for tag in ("latest", "pending", block["number"]):
        require(read("eth_getTransactionCount", sender, tag) == hex(NONCES[index + 1]))
    return dict(
        action=ACTIONS[index],
        type=4 if target else 2,
        senderVerified=True,
        outerNonce=NONCES[index],
        afterNonce=NONCES[index + 1],
        authorizationNonce=NONCES[index] + 1 if target else None,
        authorizationVerified=True if target else None,
        simulatedDelegationRemaining=marker != "0x",
        hashMatched=True,
        softwareReceiptOnly=True,
    )


def experiment(binary, temp_parent, package):
    """Called by the explicit script only. No interactive account or arbitrary provider options."""
    import resource

    require(__debug__ and sys.flags.isolated and sys.dont_write_bytecode)
    require(
        package.is_absolute()
        and package.resolve(strict=True) == Path(__file__).resolve().parents[1] / "src"
    )
    require(
        temp_parent.is_absolute()
        and temp_parent.resolve(strict=True) == temp_parent
        and temp_parent.is_dir()
    )
    checked_binary(binary)
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    os.umask(0o077)
    sys.path.insert(0, str(package))
    from contextlib import closing
    from ravenport import journal
    from ravenport.common import database, rpc
    from ravenport.ows_live import Session, submit_approved

    with tempfile.TemporaryDirectory(
        prefix="TEST-loopback-", dir=temp_parent
    ) as directory:
        root = Path(directory)
        state = root / "TEST-state"
        state.mkdir(mode=0o700)
        home = Path(tempfile.mkdtemp(prefix="TEST-vault-", dir=root))
        sender = create_disposable(binary, home)
        ledger = Ledger(sender, home)
        records = []
        with serve(ledger) as url:
            base = dict(walletName=NAME, wallet=sender, chainId=CHAIN, rpc=url)
            marker = home / "TEST-local-31337.json"
            with marker.open("x") as stream:
                json.dump(base, stream)
            require(marker.stat().st_mode & 0o777 == 0o600)
            config = dict(
                base,
                local=True,
                softwareOnly=True,
                testFixture=True,
                index=0,
                walletProfile="ows-pipe",
                providerSha256=BINARY,
                stateDir=str(state),
                nesp=CORE,
                proxy=synthetic("proxy"),
                registry=synthetic("registry"),
                delegate=HELPER,
                executor=EXECUTOR,
            )
            session = Session(binary=binary, home=home, name=NAME, index=0)
            for i in range(len(ACTIONS)):
                body, permit = fixture(config, ledger, i)
                ref = permit["planRef"]
                with closing(database(config)) as db:
                    pending = journal.put(db, config, body)
                    require(pending["planRef"] == ref and pending["state"] == "planned")
                    journal.reserve(db, config, ref, body)
                    initial, _ = journal.lookup(db, config, ref=ref)
                    require(initial["tx"] is None and initial["state"] == "submitting")
                ledger.arm(i, ref)
                lost = False
                try:
                    txid = submit_approved(config, body, permit, session)
                except RuntimeError:
                    # A local hash without a matching independent receipt is not success.
                    require(
                        ACTIONS[i] == "delegate"
                        and ledger.dropped
                        and len(ledger.hashes) == i + 1
                    )
                    lost = True
                    txid = None
                require(lost == (ACTIONS[i] == "delegate"))
                with closing(database(config)) as db:
                    record, original = journal.lookup(
                        db, config, request=body["requestId"]
                    )
                    require(
                        original == body
                        and record["ref"] == ref
                        and record["tx"] is not None
                    )
                    if not lost:
                        require(record["tx"] == txid)
                    txid = record["tx"]
                require(
                    txid == ledger.hashes[i] == reserved_hash(home, ref)
                    and ledger.attempts == ledger.submissions == i + 1
                    and not ledger.armed
                )
                facts = readback(url, sender, i, txid)
                with closing(database(config)) as db:
                    row, original = journal.lookup(db, config, ref=ref)
                    check = journal.status(db, config, rpc(config), row, original)
                    require(check["txHash"] == txid)
                    if ACTIONS[i] == "withdraw":
                        # No contract ran. A software receipt cannot verify the core's credit ledger.
                        require(check["state"] == "unverified")
                    else:
                        require(
                            check["state"] == "confirmed"
                            and check["needsClear"] == (i == 0)
                        )
                    persisted, _ = journal.lookup(db, config, ref=ref)
                    require(
                        persisted["tx"] == txid and persisted["state"] == check["state"]
                    )
                facts.update(
                    journalState=check["state"],
                    journalOriginalHashMatched=True,
                    contractEffectVerified=False,
                    hashCommittedBeforeReceipt=True,
                    receiptReadOverLoopback=True,
                    replyDropped=lost,
                    unknownReconciledFromOriginalHash=lost,
                    resubmissions=0,
                )
                records.append(facts)
            require(
                len(set(ledger.hashes)) == ledger.attempts == ledger.submissions == 3
                and ledger.dropped
                and ledger.request("eth_getCode", [sender, "latest"]) == "0x"
            )
    require(not root.exists())
    return dict(
        name="TEST OWS 31337 software receipt model",
        chainId=CHAIN,
        softwareOnly=True,
        providerSha256=BINARY,
        evm=False,
        upstream=False,
        liveAccount=False,
        realBroadcast=False,
        productionAuthorized=False,
        records=records,
        index=0,
        simulatedSubmissions=3,
        temporaryVaultRemoved=True,
        loopbackStopped=True,
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--software-only", action="store_true", required=True)
    parser.add_argument("--ows", type=Path, required=True)
    parser.add_argument("--temp-parent", type=Path, required=True)
    parser.add_argument("--package", type=Path, required=True)
    args = parser.parse_args()
    result = experiment(args.ows, args.temp_parent, args.package)
    print(json.dumps(result, sort_keys=True))


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        import traceback

        where = [
            (Path(frame.f_code.co_filename).name, line)
            for frame, line in traceback.walk_tb(exc.__traceback__)
        ]
        print("TEST stopped", type(exc).__name__, where[-6:], file=sys.stderr)
        raise SystemExit(2) from None
