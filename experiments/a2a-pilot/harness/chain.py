"""The runner's own JSON-RPC client for anvil. The parties never import this."""

import json
import time
import urllib.request

from eth_abi import decode, encode
from eth_utils import function_signature_to_4byte_selector, keccak, to_checksum_address


class Chain:
    def __init__(self, url: str):
        self.url = url
        self._id = 0

    def rpc(self, method: str, *params):
        self._id += 1
        body = json.dumps({"jsonrpc": "2.0", "id": self._id, "method": method, "params": list(params)}).encode()
        req = urllib.request.Request(self.url, data=body, headers={"Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=30) as resp:
            out = json.loads(resp.read())
        if "error" in out:
            raise RuntimeError(f"{method}: {out['error']}")
        return out["result"]

    def send(self, frm: str, to: str | None, data: bytes, value: int = 0) -> dict:
        """Send from an anvil-unlocked account and return the receipt; raise if it reverted."""
        tx = {"from": frm, "data": "0x" + data.hex(), "value": hex(value)}
        if to:
            tx["to"] = to
        h = self.rpc("eth_sendTransaction", tx)
        receipt = self.receipt(h)
        if receipt["status"] != "0x1":
            raise RuntimeError(f"tx reverted: {h}")
        return receipt

    def receipt(self, tx_hash: str) -> dict:
        for _ in range(100):
            r = self.rpc("eth_getTransactionReceipt", tx_hash)
            if r:
                return r
            time.sleep(0.05)
        raise RuntimeError(f"no receipt for {tx_hash}")

    def deploy(self, frm: str, artifact: str, ctor_types: list[str] = (), ctor_args: list = ()) -> str:
        with open(artifact) as f:
            bytecode = bytes.fromhex(json.load(f)["bytecode"]["object"].removeprefix("0x"))
        receipt = self.send(frm, None, bytecode + encode(list(ctor_types), list(ctor_args)))
        return to_checksum_address(receipt["contractAddress"])

    def call(self, to: str, sig: str, types: list, args: list, out: list):
        data = calldata(sig, types, args)
        raw = self.rpc("eth_call", {"to": to, "data": "0x" + data.hex()}, "latest")
        return decode(out, bytes.fromhex(raw[2:]))

    def transact(self, frm: str, to: str, sig: str, types: list, args: list, value: int = 0) -> dict:
        return self.send(frm, to, calldata(sig, types, args), value)

    def timestamp(self) -> int:
        return int(self.rpc("eth_getBlockByNumber", "latest", False)["timestamp"], 16)

    def warp(self, seconds: int) -> None:
        self.rpc("evm_increaseTime", seconds)
        self.rpc("evm_mine")


def calldata(sig: str, types: list, args: list) -> bytes:
    return function_signature_to_4byte_selector(sig) + encode(types, args)


def topic(event_sig: str) -> str:
    return "0x" + keccak(text=event_sig).hex()


class Abi:
    """Functions and events of one artifact's ABI, looked up by name at run time.

    The runner reads every NESP signature outside SPEC §9 this way, so none is written into git.
    """

    def __init__(self, artifact: str):
        with open(artifact) as f:
            abi = json.load(f)["abi"]
        self.fns = {e["name"]: e for e in abi if e["type"] == "function"}
        self.events = {topic(f"{e['name']}({','.join(_type(i) for i in e['inputs'])})"): e
                       for e in abi if e["type"] == "event"}

    def sig(self, name: str) -> tuple[str, list[str]]:
        types = [_type(i) for i in self.fns[name]["inputs"]]
        return f"{name}({','.join(types)})", types

    def decode(self, log: dict) -> dict | None:
        """{"event", "address", "block", "logIndex", "tx", **args} for a log of this ABI, else None."""
        e = self.events.get(log["topics"][0])
        if e is None:
            return None
        indexed = [i for i in e["inputs"] if i["indexed"]]
        plain = [i for i in e["inputs"] if not i["indexed"]]
        args = {i["name"]: decode([_type(i)], bytes.fromhex(t[2:]))[0] for i, t in zip(indexed, log["topics"][1:])}
        args.update(zip([i["name"] for i in plain], decode([_type(i) for i in plain], bytes.fromhex(log["data"][2:]))))
        args = {k: v.lower() if isinstance(v, str) else "0x" + v.hex() if isinstance(v, bytes) else v
                for k, v in args.items()}
        return {"event": e["name"], "address": log["address"].lower(), "block": int(log["blockNumber"], 16),
                "logIndex": int(log["logIndex"], 16), "tx": log["transactionHash"], **args}


def _type(param: dict) -> str:
    if param["type"].startswith("tuple"):
        return "(" + ",".join(_type(c) for c in param["components"]) + ")" + param["type"][5:]
    return param["type"]
