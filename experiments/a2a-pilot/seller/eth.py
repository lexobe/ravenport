"""Chain access: a JSON-RPC client over urllib, local transaction signing, and ABI helpers.

Ravenport's interface is written here from specs/spec-contract.md (§4-§8); NESP's comes only from the
`abi` key of the NESPCore artifact.
"""

import json
import time
import urllib.request

from Crypto.Hash import keccak as _keccak
from eth_abi import decode, encode
from eth_account import Account

ZERO_ADDR = "0x" + "00" * 20
ZERO32 = "0x" + "00" * 32


def keccak(data: bytes) -> bytes:
    h = _keccak.new(digest_bits=256)
    h.update(data)
    return h.digest()


def checksum(addr: str) -> str:
    a = addr.lower().removeprefix("0x")
    h = keccak(a.encode()).hex()
    return "0x" + "".join(c.upper() if int(h[i], 16) >= 8 else c for i, c in enumerate(a))


def word(value) -> str:
    """An indexed event argument (uint or address) as a log topic."""
    n = int(value, 16) if isinstance(value, str) else value
    return "0x" + n.to_bytes(32, "big").hex()


def split_types(s: str) -> list[str]:
    """Split 'a,(b,c),d[]' at top-level commas."""
    out, depth, cur = [], 0, ""
    for ch in s:
        if ch == "," and depth == 0:
            out.append(cur)
            cur = ""
            continue
        depth += ch == "("
        depth -= ch == ")"
        cur += ch
    return out + [cur] if cur else out


class Fn:
    """A function signature 'name(types)' with its output types."""

    def __init__(self, sig: str, out: list[str] = ()):
        self.sig, self.out = sig, list(out)
        self.args = split_types(sig[sig.index("(") + 1:-1])
        self.selector = keccak(sig.encode())[:4]

    def calldata(self, *args) -> bytes:
        return self.selector + encode(self.args, list(args))

    def decode_input(self, data: bytes):
        return decode(self.args, data[4:])


class Event:
    """An event: signature plus (name, type, indexed) for each argument."""

    def __init__(self, name: str, params: list[tuple[str, str, bool]]):
        self.params = params
        self.topic = "0x" + keccak(f"{name}({','.join(t for _, t, _ in params)})".encode()).hex()

    def decode(self, log: dict) -> dict:
        out, topics = {}, log["topics"][1:]
        data = decode([t for _, t, ix in self.params if not ix], bytes.fromhex(log["data"][2:]))
        di = ti = 0
        for name, typ, ix in self.params:
            if ix:
                v = decode([typ], bytes.fromhex(topics[ti][2:]))[0]
                ti += 1
            else:
                v = data[di]
                di += 1
            out[name] = v.lower() if typ == "address" else "0x" + v.hex() if typ == "bytes32" else v
        return out


def _typestr(p: dict) -> str:
    if p["type"].startswith("tuple"):
        return "(" + ",".join(_typestr(c) for c in p["components"]) + ")" + p["type"][5:]
    return p["type"]


class Abi:
    """Functions, events and error selectors from a Solidity ABI JSON list."""

    def __init__(self, abi: list[dict]):
        self.fns, self.events, self.errors = {}, {}, {}
        for e in abi:
            sig = f"{e.get('name')}({','.join(_typestr(i) for i in e.get('inputs', []))})"
            if e["type"] == "function":
                self.fns[e["name"]] = Fn(sig, [_typestr(o) for o in e.get("outputs", [])])
                self.fns[e["name"]].out_names = [c["name"] for o in e.get("outputs", []) for c in o.get("components", [])]
            elif e["type"] == "event":
                self.events[e["name"]] = Event(e["name"], [(i["name"], _typestr(i), i["indexed"]) for i in e["inputs"]])
            elif e["type"] == "error":
                self.errors["0x" + keccak(sig.encode())[:4].hex()] = e["name"]


# Ravenport, from specs/spec-contract.md
AUTH_TUPLE = "(uint8,address,uint256,address,address,address,address,uint48,uint48,uint48,uint8,string,bytes32,bytes32)"
RAVENPORT = {
    "placeOrder": Fn("placeOrder((address,address,uint48,uint48,uint48),(address,uint256,bytes32,bytes),"
                     "(address,uint256,bytes32,bytes),(uint8,string,bytes32),uint256)", ["uint256"]),
    "authDigest": Fn(f"authDigest({AUTH_TUPLE})", ["bytes32"]),
    "usedNonce": Fn("usedNonce(address,uint256,bytes32)", ["bool"]),
    "nesp": Fn("nesp()", ["address"]),
}
ORDER_PLACED = Event("OrderPlaced", [
    ("orderId", "uint256", True), ("clientAgentId", "uint256", True), ("contractorAgentId", "uint256", True),
    ("nesp", "address", False), ("client", "address", False), ("contractor", "address", False),
    ("clientRegistry", "address", False), ("contractorRegistry", "address", False),
    ("clientOwner", "address", False), ("contractorOwner", "address", False),
    ("listingKind", "uint8", False), ("listingUri", "string", False), ("listingHash", "bytes32", False),
])
RAVENPORT_ERRORS = ["ErrBadListingKind", "ErrListingOwnerMissing", "ErrSameAgent", "ErrBadAuth", "ErrNonceUsed",
                    "ErrNotAgentOwner", "ErrValueMismatch", "ErrTransferMismatch"]
# The pilot 8004 registry (control-api.md): ERC-721 plus tokenURI and getAgentWallet
REGISTRY = {
    "ownerOf": Fn("ownerOf(uint256)", ["address"]),
    "tokenURI": Fn("tokenURI(uint256)", ["string"]),
    "getAgentWallet": Fn("getAgentWallet(uint256)", ["address"]),
}
ERC1271 = Fn("isValidSignature(bytes32,bytes)", ["bytes4"])


class ChainError(Exception):
    pass


class Chain:
    def __init__(self, url: str, chain_id: int, error_names: dict[str, str] = None):
        self.url, self.chain_id, self._id = url, chain_id, 0
        self.error_names = dict(error_names or {})
        for name in RAVENPORT_ERRORS:
            self.error_names["0x" + keccak(f"{name}()".encode())[:4].hex()] = name

    def rpc(self, method: str, *params):
        self._id += 1
        body = json.dumps({"jsonrpc": "2.0", "id": self._id, "method": method, "params": list(params)}).encode()
        req = urllib.request.Request(self.url, data=body, headers={"Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=30) as resp:
            out = json.loads(resp.read())
        if "error" in out:
            err = out["error"]
            data = err.get("data") if isinstance(err.get("data"), str) else ""
            name = self.error_names.get((data or "")[:10], data or err.get("message"))
            raise ChainError(f"{method}: {err.get('message')} ({name})")
        return out["result"]

    def call(self, to: str, fn: Fn, *args):
        raw = self.rpc("eth_call", {"to": to, "data": "0x" + fn.calldata(*args).hex()}, "latest")
        out = decode(fn.out, bytes.fromhex(raw[2:]))
        return out[0] if len(out) == 1 else out

    def send(self, key: str, to: str, data: bytes, value: int = 0) -> dict:
        """Sign locally, send, wait for the receipt. Raise ChainError if it would revert or did."""
        sender = Account.from_key(key).address
        tx = {"from": sender, "to": checksum(to), "data": "0x" + data.hex(), "value": hex(value)}
        gas = int(self.rpc("eth_estimateGas", tx), 16)
        signed = Account.sign_transaction({
            "to": checksum(to), "data": data, "value": value, "gas": gas * 12 // 10,
            "gasPrice": int(self.rpc("eth_gasPrice"), 16), "chainId": self.chain_id,
            "nonce": int(self.rpc("eth_getTransactionCount", sender, "pending"), 16),
        }, key)
        h = self.rpc("eth_sendRawTransaction", "0x" + bytes(signed.raw_transaction).hex())
        receipt = self.receipt(h)
        if receipt["status"] != "0x1":
            raise ChainError(f"transaction {h} reverted")
        return receipt

    def receipt(self, tx_hash: str) -> dict:
        for _ in range(200):
            r = self.rpc("eth_getTransactionReceipt", tx_hash)
            if r:
                return r
            time.sleep(0.05)
        raise ChainError(f"no receipt for {tx_hash}")

    def logs(self, address: str, topics: list) -> list[dict]:
        return self.rpc("eth_getLogs", {"address": address, "topics": topics, "fromBlock": "0x0", "toBlock": "latest"})

    def has_code(self, addr: str) -> bool:
        return self.rpc("eth_getCode", addr, "latest") not in ("0x", "0x0")

    def timestamp(self) -> int:
        return int(self.rpc("eth_getBlockByNumber", "latest", False)["timestamp"], 16)
