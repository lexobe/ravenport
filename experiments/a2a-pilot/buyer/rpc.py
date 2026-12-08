"""JSON-RPC to anvil: reads, locally signed transactions, receipts, revert names.

The Ravenport interface is written from specs/spec-contract.md §3-§8; NESP calls come from the
`abi` key of the NESPCore artifact.
"""

import json
import threading
import time
import urllib.request

from eth_abi import decode, encode
from eth_account import Account

from .eip712 import address_of, checksum, hexbytes, keccak

AUTH_TUPLE = "(uint8,address,uint256,address,address,address,address,uint48,uint48,uint48,uint8,string,bytes32,bytes32)"
PLACE_ORDER = ("placeOrder((address,address,uint48,uint48,uint48),(address,uint256,bytes32,bytes),"
               "(address,uint256,bytes32,bytes),(uint8,string,bytes32),uint256)")
ORDER_PLACED = ("OrderPlaced(uint256,uint256,uint256,address,address,address,address,address,address,address,"
                "uint8,string,bytes32)")
ORDER_PLACED_DATA = ["address"] * 7 + ["uint8", "string", "bytes32"]
RAVENPORT_ERRORS = ["ErrBadListingKind", "ErrListingOwnerMissing", "ErrSameAgent", "ErrBadAuth", "ErrNonceUsed",
                    "ErrNotAgentOwner", "ErrValueMismatch", "ErrTransferMismatch"]


def selector(sig: str) -> bytes:
    return keccak(sig.encode())[:4]


def topic(sig: str) -> str:
    return "0x" + keccak(sig.encode()).hex()


assert selector("authDigest(" + AUTH_TUPLE + ")").hex() == "8e1bd350"  # contract spec §6


class Revert(Exception):
    """A call or transaction reverted; the message names the error when it is known."""


def _abi_type(i: dict) -> str:
    if i["type"].startswith("tuple"):
        return "(" + ",".join(_abi_type(c) for c in i["components"]) + ")" + i["type"][5:]
    return i["type"]


class Nesp:
    """Signatures and event topics of NESPCore, built from its ABI."""

    def __init__(self, abi: list):
        self.fn = {e["name"]: e for e in abi if e["type"] == "function"}
        self.events = {e["name"]: e for e in abi if e["type"] == "event"}
        self.errors = [e for e in abi if e["type"] == "error"]

    def sig(self, entry: dict) -> str:
        return entry["name"] + "(" + ",".join(_abi_type(i) for i in entry["inputs"]) + ")"

    def calldata(self, name: str, args: list) -> bytes:
        e = self.fn[name]
        return selector(self.sig(e)) + encode([_abi_type(i) for i in e["inputs"]], args)

    def outputs(self, name: str) -> list[str]:
        return [_abi_type(o) for o in self.fn[name]["outputs"]]

    def topic(self, name: str) -> str:
        return topic(self.sig(self.events[name]))


class Rpc:
    def __init__(self, url: str, chain_id: int, nesp: Nesp):
        self.url, self.chain_id = url, chain_id
        self._id, self._send_lock = 0, threading.Lock()
        self.errors = {selector(n + "()"): n for n in RAVENPORT_ERRORS}
        self.errors.update({selector(nesp.sig(e)): "NESP." + e["name"] for e in nesp.errors})

    def call(self, method: str, *params):
        self._id += 1
        body = json.dumps({"jsonrpc": "2.0", "id": self._id, "method": method, "params": list(params)}).encode()
        req = urllib.request.Request(self.url, data=body, headers={"Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=30) as resp:
            out = json.loads(resp.read())
        if "error" in out:
            raise Revert(self._name(out["error"]))
        return out["result"]

    def _name(self, err: dict) -> str:
        data = err.get("data")
        if isinstance(data, dict):
            data = data.get("data")
        if isinstance(data, str) and data.startswith("0x") and len(data) >= 10:
            raw = hexbytes(data)
            if raw[:4] in self.errors:
                return self.errors[raw[:4]]
            if raw[:4] == selector("Error(string)"):
                return "Error: " + decode(["string"], raw[4:])[0]
            if raw[:4] == selector("Panic(uint256)"):
                return f"Panic 0x{decode(['uint256'], raw[4:])[0]:x}"
            return "revert data " + data
        return err.get("message", "unknown error")

    def eth_call(self, to: str, data: bytes, frm: str | None = None, value: int = 0) -> bytes:
        tx = {"to": to, "data": "0x" + data.hex(), "value": hex(value)}
        if frm:
            tx["from"] = frm
        return hexbytes(self.call("eth_call", tx, "latest"))

    def view(self, to: str, sig: str, types: list, args: list, out: list) -> tuple:
        return decode(out, self.eth_call(to, selector(sig) + encode(types, args)))

    def code(self, addr: str) -> bytes:
        return hexbytes(self.call("eth_getCode", addr, "latest"))

    def timestamp(self) -> int:
        return int(self.call("eth_getBlockByNumber", "latest", False)["timestamp"], 16)

    def transact(self, key: str, to: str, data: bytes, value: int = 0) -> dict:
        """Simulate (to name a revert), sign locally, send, and return the receipt."""
        frm = address_of(key)
        self.eth_call(to, data, frm, value)
        with self._send_lock:
            tx = {"from": frm, "to": to, "data": "0x" + data.hex(), "value": hex(value)}
            signed = Account.sign_transaction({
                "chainId": self.chain_id, "to": checksum(to), "value": value, "data": data,
                "nonce": int(self.call("eth_getTransactionCount", frm, "pending"), 16),
                "gas": int(self.call("eth_estimateGas", tx), 16) * 3 // 2,
                "gasPrice": int(self.call("eth_gasPrice"), 16) * 2,
            }, key)
            h = self.call("eth_sendRawTransaction", "0x" + signed.raw_transaction.hex())
        for _ in range(200):
            receipt = self.call("eth_getTransactionReceipt", h)
            if receipt:
                if receipt["status"] != "0x1":
                    raise Revert(f"transaction {h} reverted")
                return receipt
            time.sleep(0.05)
        raise Revert(f"no receipt for {h}")
