"""The party's own JSON-RPC: reads, signature verification by SPEC §2.3, and the NESP calls the CLI lacks.

Functions named in SPEC §9, contract spec §8 and ERC-721 / the 8004 stand-in are written out here. Any other
NESP function (cancelOrder) is looked up by name in ENV.nespArtifact's ABI at run time, never written here.
"""

import json
import time
import urllib.request
from dataclasses import dataclass

from eth_abi import decode, encode
from eth_account import Account
from eth_utils import keccak, to_checksum_address

from . import eip712

ERC1271_MAGIC = bytes.fromhex("1626ba7e") + bytes(28)
NESP_STATES = ("Initialized", "Executing", "Reviewing", "Disputing", "Settled", "Forfeited", "Cancelled")
ORDER_FIELDS = ("client", "contractor", "tokenAddr", "state", "dueSec", "revSec", "escrow", "startTime", "readyAt",
                "disputeStart", "disSec", "feeRecipient", "feeBps", "forfeitPolicy")
ORDER_TYPES = ["address", "address", "address", "uint8", "uint48", "uint48", "uint256", "uint48", "uint48", "uint48",
               "uint48", "address", "uint16", "uint8"]
ORDER_REGISTERED_TOPIC = "0x3ac1df4dd8ff70ba13def2e7cc17b770ce99fa0152f46df3d53550969aa63d55"


class RpcError(RuntimeError):
    def __init__(self, message: str, data: str | None = None):
        super().__init__(message)
        self.data = data


def word(n: int | str) -> str:
    v = int(n, 16) if isinstance(n, str) else n
    return "0x" + v.to_bytes(32, "big").hex()


@dataclass(frozen=True)
class Order:
    client: str
    contractor: str
    tokenAddr: str
    state: int
    dueSec: int
    revSec: int
    escrow: int
    startTime: int
    readyAt: int
    disputeStart: int
    disSec: int
    feeRecipient: str
    feeBps: int
    forfeitPolicy: int

    @property
    def exists(self) -> bool:
        return int(self.client, 16) != 0

    @property
    def state_name(self) -> str:
        return NESP_STATES[self.state] if self.state < len(NESP_STATES) else str(self.state)


class Rpc:
    def __init__(self, url: str, timeout: float = 30):
        self.url, self.timeout, self._id, self._chain_id = url, timeout, 0, None

    def __call__(self, method: str, *params):
        self._id += 1
        body = json.dumps({"jsonrpc": "2.0", "id": self._id, "method": method, "params": list(params)}).encode()
        req = urllib.request.Request(self.url, data=body, headers={"Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=self.timeout) as resp:
            out = json.loads(resp.read())
        if "error" in out:
            err = out["error"]
            raise RpcError(f"{method}: {err.get('message')}", err.get("data"))
        return out["result"]

    def chain_id(self) -> int:
        if self._chain_id is None:
            self._chain_id = int(self("eth_chainId"), 16)
        return self._chain_id

    def call(self, to: str, sig: str, types: list[str], args: list, out: list[str]) -> tuple:
        data = keccak(text=sig)[:4] + encode(types, args)
        raw = self("eth_call", {"to": to, "data": "0x" + data.hex()}, "latest")
        return decode(out, bytes.fromhex(raw[2:]))

    def code(self, addr: str) -> bytes:
        return bytes.fromhex(self("eth_getCode", addr, "latest")[2:])

    def timestamp(self) -> int:
        return int(self("eth_getBlockByNumber", "latest", False)["timestamp"], 16)

    def logs(self, address: str, topics: list, from_block: int = 0) -> list[dict]:
        return self("eth_getLogs", {"address": address, "topics": topics, "fromBlock": hex(from_block),
                                    "toBlock": "latest"})

    # --- reads of public interfaces ---
    def get_order(self, nesp: str, order_id: int) -> Order:
        (t,) = self.call(nesp, "getOrder(uint256)", ["uint256"], [order_id], ["(" + ",".join(ORDER_TYPES) + ")"])
        return Order(*(v.lower() if isinstance(v, str) else v for v in t))

    def registration(self, ravenport: str, nesp: str, order_id: int) -> dict:
        (t,) = self.call(ravenport, "registration(address,uint256)", ["address", "uint256"], [nesp, order_id],
                         ["(bytes32,address,bool,uint256)"])
        return {"listingDigest": "0x" + t[0].hex(), "clientRegistry": t[1].lower(), "contractorBound": t[2],
                "clientAgentId": t[3]}

    def ravenport_nesp(self, ravenport: str) -> str:
        return self.call(ravenport, "nesp()", [], [], ["address"])[0].lower()

    def owner_of(self, registry: str, agent_id: int) -> str:
        return self.call(registry, "ownerOf(uint256)", ["uint256"], [agent_id], ["address"])[0].lower()

    def token_uri(self, registry: str, agent_id: int) -> str:
        return self.call(registry, "tokenURI(uint256)", ["uint256"], [agent_id], ["string"])[0]

    def agent_wallet(self, registry: str, agent_id: int) -> str:
        return self.call(registry, "getAgentWallet(uint256)", ["uint256"], [agent_id], ["address"])[0].lower()

    def registered_tx(self, ravenport: str, nesp: str, order_id: int) -> str | None:
        """The hash of the transaction that emitted OrderRegistered for (nesp, orderId) on this proxy."""
        logs = self.logs(ravenport, [ORDER_REGISTERED_TOPIC, word(order_id), word(nesp)])
        return logs[0]["transactionHash"] if logs else None

    # --- SPEC §2.3 ---
    def signature_valid(self, chain_id: int, signer: str, digest: bytes, sig_hex: str) -> bool:
        """ECDSA when the signer has no code on that chain, else ERC-1271 only. Only this RPC's chain is reachable."""
        if chain_id != self.chain_id():
            return False
        if not self.code(signer):
            return eip712.ecdsa_signer(digest, sig_hex) == signer.lower()
        data = keccak(text="isValidSignature(bytes32,bytes)")[:4] + encode(["bytes32", "bytes"],
                                                                         [digest, bytes.fromhex(sig_hex[2:])])
        try:
            raw = bytes.fromhex(self("eth_call", {"to": signer, "data": "0x" + data.hex()}, "latest")[2:])
        except RpcError:
            return False
        return raw[:32] == ERC1271_MAGIC

    # --- transactions the CLI does not offer ---
    def tx_receipt(self, tx_hash: str) -> dict | None:
        return self("eth_getTransactionReceipt", tx_hash)

    def sign_call(self, key: str, to: str, data: bytes) -> tuple[str, str, int]:
        """Estimate, then sign one call. Returns (raw tx, hash, nonce); raises RpcError if it would revert."""
        acct = Account.from_key(key)
        gas = int(self("eth_estimateGas", {"from": acct.address, "to": to, "data": "0x" + data.hex()}), 16)
        nonce = int(self("eth_getTransactionCount", acct.address, "pending"), 16)
        tx = {"to": to_checksum_address(to), "data": "0x" + data.hex(), "value": 0, "gas": gas * 13 // 10, "nonce": nonce,
              "chainId": self.chain_id(), **self.fees()}
        signed = acct.sign_transaction(tx)
        return "0x" + signed.raw_transaction.hex(), "0x" + signed.hash.hex(), nonce

    def fees(self) -> dict:
        """EIP-1559 fees paying the base fee plus the suggested tip. A legacy price derived from eth_gasPrice
        would feed anvil's gas oracle, which follows recent transaction prices."""
        base = int(self("eth_getBlockByNumber", "latest", False)["baseFeePerGas"], 16)
        tip = int(self("eth_maxPriorityFeePerGas"), 16)
        return {"maxFeePerGas": 2 * base + tip, "maxPriorityFeePerGas": tip, "type": 2}

    def broadcast_and_wait(self, raw: str, tx_hash: str, wait: float = 60) -> dict | None:
        """Send stored signed bytes (again, if needed) and wait for the receipt. None if still unknown."""
        if self.tx_receipt(tx_hash) is None:
            try:
                self("eth_sendRawTransaction", raw)
            except RpcError:
                pass
        deadline = time.time() + wait
        while time.time() < deadline:
            r = self.tx_receipt(tx_hash)
            if r:
                return r
            time.sleep(0.1)
        return None


def _abi_function(artifact: str, name: str, nargs: int) -> dict:
    with open(artifact) as f:
        abi = json.load(f)["abi"]
    matches = [e for e in abi if e.get("type") == "function" and e.get("name") == name
               and len(e.get("inputs", [])) == nargs]
    if len(matches) != 1:
        raise RpcError(f"NESP ABI has {len(matches)} functions named {name} taking {nargs} arguments")
    return matches[0]


def abi_calldata(artifact: str, name: str, args: list) -> bytes:
    """Calldata for the NESP function `name`, taken from the build artifact's ABI at run time."""
    types = [i["type"] for i in _abi_function(artifact, name, len(args))["inputs"]]
    return keccak(text=f"{name}({','.join(types)})")[:4] + encode(types, args)


def abi_read(rpc: Rpc, artifact: str, to: str, name: str, args: list) -> tuple:
    """Call a NESP view outside SPEC §9 (for example a default window), found by name in the ABI at run time."""
    fn = _abi_function(artifact, name, len(args))
    raw = rpc("eth_call", {"to": to, "data": "0x" + abi_calldata(artifact, name, args).hex()}, "latest")
    return decode([o["type"] for o in fn["outputs"]], bytes.fromhex(raw[2:]))
