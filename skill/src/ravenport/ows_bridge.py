"""TEST-only, in-memory OWS pipe contract. There is no executable provider here.

The caller must rebuild the plan from trusted observations, compare it with the
reserved request and handle unknown outcomes in the journal. This check only
compares an already reviewed body with a synthetic profile and a single approval.
"""

import re

import rlp
from eth_abi import decode

from . import wallet
from .common import check_version, digest, ident, now, scope, strict
from .profiles import describe

# Impossible ECDSA components. These are the *only* values the model accepts.
_INVALID = "0x" + "00" * 65
_SENTINEL = "0x" + digest("TEST in-memory dispatch, no transaction exists")
_STEP = wallet._REQUIRED | set(
    "actor payer broadcaster requestId expiresAt gasCostLimitWei authorizationTarget authorizationNonce".split()
)


def _check(ok):
    if not ok:
        raise ValueError("TEST bridge input rejected")


class MemoryProcess:
    """Single-use TEST double. No callback, command path, real provider or raw history."""

    __slots__ = ("sender", "nonce", "marker", "mode", "calls", "_used")

    def __init__(self, sender, nonce, *, marker="0x", mode="ok"):
        _check(wallet._address(sender) and wallet._uint(nonce, 64))
        _check(
            type(marker) is str
            and type(mode) is str
            and mode in {"ok", "lost", "invalid-auth", "invalid-reply"}
        )
        self.sender, self.nonce, self.marker, self.mode = sender, nonce, marker, mode
        self.calls = ()
        self._used = False

    def _exchange(self, args, stdin):
        # Only the two OWS shapes. No execution primitive or external callback.
        _check(type(args) is tuple and type(stdin) is bytes and self._used)
        _check(
            args[:1] == ("sign",)
            and args[2] == "--wallet"
            and args[4:6] == ("--chain", "31337")
        )
        if args[1] == "authorization":
            _check(
                not self.calls
                and not stdin
                and len(args) == 11
                and args[6] == "--address"
                and args[8:] == ("--nonce", str(self.nonce + 1), "--json")
            )
            self.calls += (("authorization", 0, 0),)
            return dict(
                signature="" if self.mode == "invalid-auth" else _INVALID, recovery_id=0
            )
        _check(
            args[1] == "send-tx"
            and args[6:] == ("--json", "--tx", "-", "--rpc-url", "memory://TEST")
        )
        _check(stdin.startswith(b"0x") and stdin.endswith(b"\n"))
        wire = bytes.fromhex(stdin[2:-1].decode("ascii"))
        fields = rlp.decode(wire[1:])
        kind = 4 if self.calls else 2
        _check(wire[0] == kind and len(fields) == (10 if kind == 4 else 9))
        _check(
            [int.from_bytes(x, "big") for x in fields[:2]] == [31337, self.nonce]
            and fields[8] == []
        )
        if kind == 4:
            (auth,) = fields[9]
            _check(
                int.from_bytes(auth[0], "big") == 31337
                and len(auth[1]) == 20
                and int.from_bytes(auth[2], "big") == self.nonce + 1
                and auth[3:] == [b"", b"", b""]
            )
        self.calls += (("send-tx", len(stdin), kind),)
        if self.mode == "lost":
            raise RuntimeError("TEST response unavailable")
        return {"tx_hash": "" if self.mode == "invalid-reply" else _SENTINEL}


def _review(c, b, permit, process):
    _check(type(process) is MemoryProcess and process._used is False)
    _check(all(type(obj) is dict for obj in (c, b, permit)))
    check_version(c)
    _check(
        c.get("local") is True
        and c.get("testFixture") is True
        and c["chainId"] == 31337
        and not c.get("offlineRecords")
        and type(c["index"]) is int
        and c["index"] == 0
    )
    _check(
        c["walletProfile"] == "ows-pipe"
        and c["providerSha256"] == wallet._CLI
        and describe(c)["pipe"]
        and re.fullmatch("TEST-[A-Za-z0-9_-]{1,64}", c["walletName"])
    )
    _check(
        set(b)
        == {
            "scope",
            "requestId",
            "action",
            "expiresAt",
            "intent",
            "preview",
            "step",
            "exitReserveWei",
        }
    )
    _check(
        set(permit) == {"approved", "expiresAt", "planRef"}
        and permit["approved"] is True
        and permit["planRef"] == digest(b)
        and b["scope"] == scope(c)
    )
    intent, p, s = b["intent"], b["preview"], b["step"]
    _check(all(type(x) is dict for x in (intent, p, s)) and set(s) == _STEP)
    strict(intent)
    check_version(intent)
    check_version(p)
    _check(ident(b["requestId"]) == intent["requestId"] == s["requestId"])
    _check(
        wallet._uint(permit["expiresAt"], 64)
        and wallet._uint(b["expiresAt"], 64)
        and now()
        < permit["expiresAt"]
        <= b["expiresAt"]
        == intent["expiresAt"]
        == s["expiresAt"]
    )
    _check(
        s["action"] == p["action"] == b["action"]
        and p["version"] == 36
        and p["authorized"] is False
        and p["broadcast"] is False
    )
    _check(s["chainId"] == p["chainId"] == c["chainId"] and s["broadcaster"] == "ows")
    _check(
        c["wallet"]
        == s["sender"]
        == s["payer"]
        == s["actor"]
        == p["wallet"]
        == process.sender
    )
    _check(wallet._uint(process.nonce, 64) and process.nonce == s["nonce"])
    for key in (
        "wallet",
        "chainId",
        "nesp",
        "proxy",
        "registry",
        "delegate",
        "implementation",
        "validator",
        "recipient",
    ):
        if key in intent:
            _check(intent[key] == c[key])
    _check(
        wallet._address(c["proxy"])
        and wallet._address(c["nesp"])
        and c["nesp"] != c["proxy"]
        and p["proxy"] == c["proxy"]
        and p["nesp"] == c["nesp"]
    )
    _check(
        wallet._uint(intent["maxFeeWei"])
        and wallet._uint(intent["exitReserveWei"])
        and wallet._uint(b["exitReserveWei"])
        and b["exitReserveWei"] == intent["exitReserveWei"]
    )
    wallet._step(c, s)
    _check(
        s["gasCostLimitWei"] == s["gasLimit"] * s["maxFeePerGas"] <= intent["maxFeeWei"]
        and 0 < s["maxPriorityFeePerGas"]
        and s["gasLimit"] <= 5000000
    )
    _check(p["calls"] == [dict(to=s["to"], value=hex(s["valueWei"]), data=s["data"])])
    _check(p.get("authorizationTarget") == s["authorizationTarget"])
    action = s["action"]
    code = (
        "0xef0100" + c["delegate"][2:]
        if action in ("clearDelegate", "accept")
        else "0x"
    )
    _check(process.marker == code)
    if "orderId" in p or "orderId" in intent:
        _check(p.get("orderId") == intent.get("orderId"))
        if p.get("orderId") is not None:
            _check(wallet._uint(p["orderId"]) and p["orderId"] > 0)
    if action in ("delegate", "clearDelegate"):
        if action == "delegate":
            _check(p["orderId"] > 0 and wallet._uint(intent["agentId"]))
        return
    args = decode(
        wallet._LAYOUT[s["data"][2:10]].split(), bytes.fromhex(s["data"][10:])
    )
    if action == "withdraw":
        _check(
            args[0] == intent["token"] == p["asset"]
            and wallet._uint(p["withdrawable"])
            and p["withdrawable"] > 0
            and intent.get("expectedCredit", p["withdrawable"]) == p["withdrawable"]
        )
    elif action == "create":
        _check(
            args[0][1] == wallet._ZERO
            and p["gross"] == intent["amount"] == (args[1] if len(args) > 1 else 0)
        )
    elif action in ("registerIdentity", "publish"):
        _check(intent["publicConsent"] is True)
        if action == "registerIdentity":
            _check(intent["agentURI"] == args[0])
    elif action in wallet._CORE or action in ("accept", "recordEvidence", "register"):
        _check(
            args[1 if action in ("recordEvidence", "register") else 0] == p["orderId"]
        )
        if action == "accept":
            _check(p["atomic"] is True and p["commitment"] == "0x" + args[1].hex())
        if action in ("setBurn", "propose", "acceptProposal", "withdrawProposal"):
            _check(
                p["termsHash"] == intent["expectedTermsHash"] == "0x" + args[1].hex()
            )
    for key in ("x", "y", "agentId", "fromBond", "expectedPending", "expectedE"):
        if key in intent and key in p:
            _check(intent[key] == p[key])


def run(config, body, permit, process):
    """Return only a synthetic hash for a mock exchange. No live wallet capability."""
    try:
        _review(config, body, permit, process)
    except Exception:
        raise ValueError("TEST bridge input rejected") from None
    process._used = True
    try:
        s = body["step"]
        opts = ("--wallet", config["walletName"], "--chain", "31337")
        fields = [
            31337,
            s["nonce"],
            s["maxPriorityFeePerGas"],
            s["maxFeePerGas"],
            s["gasLimit"],
            bytes.fromhex(s["to"][2:]),
            s["valueWei"],
            bytes.fromhex(s["data"][2:]),
            [],
        ]
        kind = 2
        if s["authorizationTarget"] is not None:
            kind = 4
            target = s["authorizationTarget"]
            nonce = s["authorizationNonce"]
            reply = process._exchange(
                (
                    "sign",
                    "authorization",
                    *opts,
                    "--address",
                    target,
                    "--nonce",
                    str(nonce),
                    "--json",
                ),
                b"",
            )
            _check(reply == dict(signature=_INVALID, recovery_id=0))
            fields.append([[31337, bytes.fromhex(target[2:]), nonce, 0, 0, 0]])
        _check(now() < permit["expiresAt"])
        wire = bytes([kind]) + rlp.encode(fields)
        reply = process._exchange(
            (
                "sign",
                "send-tx",
                *opts,
                "--json",
                "--tx",
                "-",
                "--rpc-url",
                "memory://TEST",
            ),
            b"0x" + wire.hex().encode("ascii") + b"\n",
        )
        _check(reply == {"tx_hash": _SENTINEL})
        return _SENTINEL
    except Exception:
        raise RuntimeError("Unknown TEST outcome. Reconcile without retry.") from None
