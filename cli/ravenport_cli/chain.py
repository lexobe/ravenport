"""JSON-RPC over urllib, ABI helpers and local transaction signing. Nothing here knows about orders."""

import http.client
import json
import time
import urllib.request

from Crypto.Hash import keccak as _keccak
from eth_abi import decode, encode
from eth_account import Account

ZERO_ADDR = "0x" + "00" * 20


def keccak(data: bytes) -> bytes:
    return _keccak.new(digest_bits=256, data=data).digest()


def hexbytes(h: str) -> bytes:
    return bytes.fromhex(h.removeprefix("0x"))


def address(value: str) -> str:
    """Parse an address at a boundary into the lowercase form used everywhere inside."""
    raw = hexbytes(value)
    if len(raw) != 20:
        raise ValueError(f"not an address: {value}")
    return "0x" + raw.hex()


def word(value: int | str) -> str:
    """A uint or address as a 32-byte log topic."""
    n = int(value, 16) if isinstance(value, str) else value
    return "0x" + n.to_bytes(32, "big").hex()


def _split(types: str) -> list[str]:
    out, depth, cur = [], 0, ""
    for ch in types:
        if ch == "," and depth == 0:
            out.append(cur)
            cur = ""
            continue
        depth += ch == "("
        depth -= ch == ")"
        cur += ch
    return out + [cur] if cur else out


class Fn:
    """A function 'name(types)' with its output types."""

    def __init__(self, sig: str, out: list[str] = ()):
        self.sig, self.out = sig, list(out)
        self.args = _split(sig[sig.index("(") + 1:-1])
        self.selector = keccak(sig.encode())[:4]

    def calldata(self, *args) -> bytes:
        return self.selector + encode(self.args, list(args))


class Event:
    """An event signature with (name, type, indexed) per argument."""

    def __init__(self, name: str, params: list[tuple[str, str, bool]]):
        self.name, self.params = name, params
        self.topic = "0x" + keccak(f"{name}({','.join(t for _, t, _ in params)})".encode()).hex()

    def decode(self, log: dict) -> dict:
        data = decode([t for _, t, ix in self.params if not ix], hexbytes(log["data"]))
        topics, out, di, ti = log["topics"][1:], {}, 0, 0
        for name, typ, ix in self.params:
            if ix:
                v = decode([typ], hexbytes(topics[ti]))[0]
                ti += 1
            else:
                v = data[di]
                di += 1
            out[name] = v.lower() if typ == "address" else v
        out["tx"], out["block"], out["logIndex"] = log["transactionHash"], int(log["blockNumber"], 16), int(log["logIndex"], 16)
        return out


class RpcUnavailable(Exception):
    """The node did not answer: timeout, refused or dropped connection. The outcome of a write is unknown."""


class RpcError(Exception):
    """The node answered with an error. `data` holds revert data when the node gave any."""

    def __init__(self, message: str, data: bytes = b""):
        super().__init__(message)
        self.data = data


class Rpc:
    def __init__(self, url: str, timeout: float):
        self.url, self.timeout, self._id = url, timeout, 0

    def __call__(self, method: str, *params):
        self._id += 1
        body = json.dumps({"jsonrpc": "2.0", "id": self._id, "method": method, "params": list(params)}).encode()
        req = urllib.request.Request(self.url, data=body, headers={"Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                out = json.loads(resp.read())
        except (OSError, http.client.HTTPException, json.JSONDecodeError) as e:
            raise RpcUnavailable(f"{method}: {e.__class__.__name__}: {e}") from None
        if "error" in out:
            err = out["error"]
            data = err.get("data")
            if isinstance(data, dict):
                data = data.get("data")
            raw = hexbytes(data) if isinstance(data, str) and data.startswith("0x") else b""
            raise RpcError(f"{method}: {err.get('message')}", raw)
        return out["result"]

    def call(self, to: str, fn: Fn, *args, block: str = "latest"):
        raw = hexbytes(self("eth_call", {"to": to, "data": "0x" + fn.calldata(*args).hex()}, block))
        out = decode(fn.out, raw)
        return out[0] if len(out) == 1 else out

    def nonce(self, account: str, block: str) -> int:
        return int(self("eth_getTransactionCount", account, block), 16)

    def logs(self, address_: str, topics: list, from_block: int) -> list[dict]:
        return self("eth_getLogs", {"address": address_, "topics": topics, "fromBlock": hex(from_block),
                                    "toBlock": "latest"})

    def fees(self) -> tuple[int, int]:
        """(maxFeePerGas, maxPriorityFeePerGas). Paying the suggested tip, not a multiple of eth_gasPrice, keeps
        the price from feeding on our own past tips; twice the base fee covers its rise over a few blocks."""
        base = int(self("eth_getBlockByNumber", "latest", False)["baseFeePerGas"], 16)
        tip = int(self("eth_maxPriorityFeePerGas"), 16)
        return 2 * base + tip, tip

    def timestamp(self) -> int:
        return int(self("eth_getBlockByNumber", "latest", False)["timestamp"], 16)


def sign_tx(key: str, chain_id: int, nonce: int, to: str, data: bytes, value: int, gas: int, max_fee: int, tip: int):
    """An EIP-1559 transaction signed locally. Returns (raw hex, hash hex)."""
    signed = Account.sign_transaction({
        "type": 2, "chainId": chain_id, "nonce": nonce, "to": _checksum(to), "data": data, "value": value,
        "gas": gas, "maxFeePerGas": max_fee, "maxPriorityFeePerGas": tip}, key)
    return "0x" + bytes(signed.raw_transaction).hex(), "0x" + bytes(signed.hash).hex()


def _checksum(addr: str) -> str:
    low = addr.lower().removeprefix("0x")
    h = keccak(low.encode()).hex()
    return "0x" + "".join(c.upper() if int(h[i], 16) >= 8 else c for i, c in enumerate(low))


def revert_name(data: bytes, errors: dict[bytes, str]) -> str:
    if data[:4] in errors:
        return errors[data[:4]]
    if data[:4] == keccak(b"Error(string)")[:4]:
        return "Error: " + decode(["string"], data[4:])[0]
    if data[:4] == keccak(b"Panic(uint256)")[:4]:
        return f"Panic 0x{decode(['uint256'], data[4:])[0]:x}"
    return "revert 0x" + data.hex() if data else "revert without data"


def poll(fn, seconds: float, every: float = 0.2):
    """Call fn until it returns something other than None or the time runs out."""
    deadline = time.monotonic() + seconds
    while True:
        out = fn()
        if out is not None or time.monotonic() >= deadline:
            return out
        time.sleep(every)
