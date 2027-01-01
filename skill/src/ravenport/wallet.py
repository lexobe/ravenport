"""Pure wallet capability and step checks. No signer, process, credential or network I/O."""

import re
import time
from eth_abi import decode, encode

_CLI = "f20f667b130fc58524e25efc3153275e24fd31de497595dc6ae100d465347d4c"
_CHAINS = (31337, 84532, 8453)
_ZERO = "0x" + "00" * 20
_REQUIRED = frozenset(
    "action sender nonce chainId to data valueWei gasLimit maxFeePerGas maxPriorityFeePerGas".split()
)
_EXTRA = frozenset(
    "authorizationTarget authorizationNonce intentId requestId gasCostLimitWei planRef actor payer "
    "broadcaster expiresAt expectedCredit".split()
)
_CORE = {
    "create": ("19bdbcdb", "58063515"),
    "assign": ("e357b0d5",),
    "pay": ("44812d6b",),
    "cancel": ("b68fb020",),
    "fund": ("11e0003a",),
    "withdraw": ("51cff8d9",),
    "markReady": ("809587c2",),
    "raiseDispute": ("a5c1674e",),
    "extendDue": ("7c0f28ae",),
    "extendReview": ("ce1dc4f9",),
    "propose": ("18ecdf80",),
    "acceptProposal": ("d6b0f5e5",),
    "withdrawProposal": ("774c8be8",),
    "increasePrice": ("9402f0fa",),
    "increaseBond": ("68655c37",),
    "returnPrice": ("9d799247",),
    "releaseBond": ("65fcfcea",),
    "lateRefund": ("471de81a",),
    "timeoutDelivery": ("380a8436",),
    "timeoutSettle": ("1307a314",),
    "timeoutForfeit": ("cf33b16b",),
    "setBurn": ("e15f5748",),
    "retryBurn": ("c52b3049",),
}
_PROXY = {
    "register": ("598a6e7c",),
    "revoke": ("6ac3ece7",),
    "recordEvidence": ("2b02f46c",),
    "publish": ("2f788b2d", "3f7a8399"),
}


_TERMS = "(address,address,uint48,uint48,uint48,address,uint16,address,uint256,uint48,uint48,uint8)"
_SLOT = "(address,uint256,bytes32,bytes)"
_LISTING = "(uint8,string,bytes32)"
_LAYOUT = {
    "19bdbcdb": f"{_TERMS} uint256",
    "58063515": _TERMS,
    "e357b0d5": "uint256 address",
    "44812d6b": "uint256 uint8 uint256",
    "b68fb020": "uint256 bytes32",
    "11e0003a": "uint256 uint256",
    "51cff8d9": "address",
    "809587c2": "uint256",
    "a5c1674e": "uint256",
    "7c0f28ae": "uint256 uint48",
    "ce1dc4f9": "uint256 uint48",
    "18ecdf80": "uint256 bytes32 uint256 uint256",
    "d6b0f5e5": "uint256 bytes32",
    "774c8be8": "uint256 bytes32",
    "9402f0fa": "uint256 bytes32 uint256",
    "68655c37": "uint256 bytes32 uint256",
    "9d799247": "uint256 uint256 uint256",
    "65fcfcea": "uint256 uint256 uint256",
    "471de81a": "uint256 uint256",
    "380a8436": "uint256",
    "1307a314": "uint256",
    "cf33b16b": "uint256",
    "e15f5748": "uint256 bytes32",
    "c52b3049": "uint256 address bool",
    "598a6e7c": f"address uint256 {_SLOT} {_LISTING}",
    "6ac3ece7": "address uint256 bytes32",
    "2b02f46c": "address uint256 string bytes32",
    "2f788b2d": "address uint256 bytes32",
    "3f7a8399": "address uint256 bytes32 string bytes32",
    "a7476009": f"uint256 bytes32 {_SLOT} {_LISTING}",
    "853f3c1f": f"uint256 bytes32 {_SLOT} {_LISTING} string bytes32",
    "f2c298be": "string",
    "095ea7b3": "address uint256",
}


def _check(ok):
    if not ok:
        raise ValueError("TEST wallet precondition failed")


def _uint(n, bits=256):
    return type(n) is int and 0 <= n < 2**bits


def _address(v):
    return type(v) is str and v != _ZERO and bool(re.fullmatch(r"0x[0-9a-f]{40}", v))


def _delegation_config(c):
    return (
        _address(c.get("delegate"))
        and _address(c.get("executor"))
        and len({c["delegate"], c["executor"], c["wallet"]}) == 3
    )


def capabilities(config):
    """Operational capabilities, never inferred from a version or a user flag."""
    return {"send": False, "delegate": False, "clear": False}


def submit(config, step):
    """No implicit provider. Only an explicit approved session may use ows_live."""
    raise ValueError("Explicit reviewed wallet session required")


def _step(c, s):
    _check(type(s) is dict and _REQUIRED <= s.keys() <= _REQUIRED | _EXTRA)
    _check(
        _uint(s["chainId"])
        and _uint(c.get("chainId"))
        and s["chainId"] == c["chainId"]
        and s["chainId"] in _CHAINS
        and _address(s["sender"])
        and s["sender"] == c["wallet"]
    )
    if s["chainId"] != 31337:
        _check(
            all(
                c.get(key, False) is False
                for key in (
                    "softwareOnly",
                    "local",
                    "testFixture",
                    "memory",
                    "offlineRecords",
                )
            )
        )
    else:
        _check(c.get("local") is True)
    _check(_address(s["to"]) and _uint(s["nonce"], 64) and s["nonce"] < 2**64 - 1)
    _check(
        all(
            _uint(s[k])
            for k in ("gasLimit", "maxFeePerGas", "maxPriorityFeePerGas", "valueWei")
        )
    )
    _check(
        21000 <= s["gasLimit"] < 2**64
        and 0 < s["maxFeePerGas"]
        and s["maxPriorityFeePerGas"] <= s["maxFeePerGas"]
    )
    if "gasCostLimitWei" in s:
        _check(
            _uint(s["gasCostLimitWei"])
            and s["gasLimit"] * s["maxFeePerGas"] <= s["gasCostLimitWei"]
        )
    if "expiresAt" in s:
        _check(_uint(s["expiresAt"], 64) and int(time.time()) < s["expiresAt"])
    action, data, destination = s["action"], s["data"], s["to"]
    if action in ("delegate", "clearDelegate"):
        _check(
            _delegation_config(c)
            and destination == c["executor"]
            and data == "0x"
            and s["valueWei"] == 0
        )
        _check(
            s["authorizationTarget"]
            == (_ZERO if action == "clearDelegate" else c["delegate"])
        )
        _check(
            _uint(s["authorizationNonce"], 64)
            and s["authorizationNonce"] == s["nonce"] + 1 < 2**64 - 1
        )
        return ()
    _check(s.get("authorizationTarget") is None and s.get("authorizationNonce") is None)
    _check(
        type(data) is str
        and 10 <= len(data) <= 131072
        and (len(data) - 10) % 64 == 0
        and re.fullmatch("0x[0-9a-f]+", data)
    )
    selector = data[2:10]
    if action in _CORE:
        _check(destination == c["nesp"] and selector in _CORE[action])
    elif action in _PROXY:
        _check(destination == c["proxy"] and selector in _PROXY[action])
    elif action == "accept":
        _check(
            destination == c["wallet"]
            and selector in ("a7476009", "853f3c1f")
            and _address(c["delegate"])
        )
    elif action == "registerIdentity":
        _check(destination == c["registry"] and selector == "f2c298be")
    elif action in ("approve", "approveBond", "clearApproval"):
        assets = (
            {c.get("token"), c.get("bondToken")}
            if action == "clearApproval"
            else {c.get("bondToken" if action == "approveBond" else "token")}
        )
        _check(destination in assets and selector == "095ea7b3" and len(data) == 138)
        _check(int(data[10:74], 16) == int(c["nesp"], 16))
        amount = int(data[74:], 16)
        _check(amount == 0 if action == "clearApproval" else 0 < amount < 2**256 - 1)
    else:
        _check(False)
    layout = _LAYOUT[selector].split()
    body = bytes.fromhex(data[10:])
    values = decode(layout, body)
    _check(encode(layout, values) == body)
    if action in ("register", "recordEvidence"):
        _check(values[0] == c["nesp"])
    if action in ("publish", "revoke"):
        _check(values[0] == c["registry"])
    if action in ("accept", "register"):
        _check(values[2][0] == c["registry"])
    if selector == "19bdbcdb":
        _check(s["valueWei"] == (values[1] if values[0][0] == _ZERO else 0))
    _check(
        s["valueWei"] == 0
        or selector
        in ("19bdbcdb", "11e0003a", "9402f0fa", "68655c37", "a7476009", "853f3c1f")
    )
    return values
