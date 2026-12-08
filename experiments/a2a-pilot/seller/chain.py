"""Our own JSON-RPC reads (and, for the stand-in buyer and tests, plain transactions).

Ravenport calls and events come from the contract spec; NESP calls and events from SPEC §9. Anything else on
NESP (its default windows, cancelOrder, depositEscrow) is looked up by name in the ABI at ENV.nespArtifact at run
time, so its signature never appears in this code.
"""

import json
import time
import urllib.request
from dataclasses import dataclass

from eth_abi import decode, encode
from eth_account import Account

from .codec import ZERO32, ZERO_ADDR, AgentRef, checksum, hx, keccak, unhex
from .eip712 import ecrecover

ERC1271_MAGIC = bytes.fromhex("1626ba7e") + bytes(28)
STATES = ("Initialized", "Executing", "Reviewing", "Disputing", "Settled", "Forfeited", "Cancelled")


def selector(sig: str) -> bytes:
    return keccak(sig.encode())[:4]


def topic(sig: str) -> str:
    return hx(keccak(sig.encode()))


def word(v: int | str) -> str:
    n = int(v, 16) if isinstance(v, str) else v
    return "0x" + n.to_bytes(32, "big").hex()


# SPEC §9 and contract spec §8/§9
GET_ORDER = "getOrder(uint256)"
ORDER_TYPES = ["address", "address", "address", "uint8", "uint48", "uint48", "uint256", "uint48", "uint48", "uint48",
               "uint48", "address", "uint16", "uint8"]
ORDER_CREATED = topic("OrderCreated(uint256,address,address,address,uint48,uint48,uint48,address,uint16)")
ACCEPTED = topic("Accepted(uint256,uint256)")
REGISTRATION = "registration(address,uint256)"
RAVENPORT_NESP = "nesp()"
ORDER_REGISTERED = topic("OrderRegistered(uint256,address,address,uint8,string,bytes32)")
AGENT_BOUND = topic("AgentBound(uint256,address,uint256,address,uint8,address,address)")


class RpcError(Exception):
    pass


@dataclass(frozen=True)
class NespOrder:
    """SPEC §9 getOrder, in its field order."""
    client: str
    contractor: str
    token: str
    state: int
    due: int
    rev: int
    escrow: int
    start_time: int
    ready_at: int
    dispute_start: int
    dis: int
    fee_recipient: str
    fee_bps: int
    forfeit_policy: int

    @property
    def exists(self) -> bool:
        return self.client != ZERO_ADDR


@dataclass(frozen=True)
class Registration:
    """Contract spec §3 Registration."""
    listing_digest: str
    client_registry: str
    contractor_bound: bool
    client_agent_id: int

    @property
    def registered(self) -> bool:
        return self.listing_digest != ZERO32


@dataclass(frozen=True)
class Bound:
    """One AgentBound log (contract spec §9)."""
    registry: str
    agent_id: int
    nesp: str
    role: int
    agent_owner: str
    wallet: str
    block: int
    log_index: int


class Chain:
    def __init__(self, url: str, chain_id: int, nesp_artifact: str | None = None):
        self.url, self.chain_id, self._id = url, chain_id, 0
        self._abi = json.load(open(nesp_artifact))["abi"] if nesp_artifact else []

    def rpc(self, method: str, *params):
        self._id += 1
        body = json.dumps({"jsonrpc": "2.0", "id": self._id, "method": method, "params": list(params)}).encode()
        req = urllib.request.Request(self.url, data=body, headers={"Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=30) as resp:
            out = json.loads(resp.read())
        if "error" in out:
            raise RpcError(f"{method}: {out['error']}")
        return out["result"]

    def call(self, to: str, data: bytes) -> bytes:
        return unhex(self.rpc("eth_call", {"to": to, "data": hx(data)}, "latest"))

    def view(self, to: str, sig: str, types: list, args: list, out: list):
        return decode(out, self.call(to, selector(sig) + encode(types, args)))

    def code(self, addr: str) -> bytes:
        return unhex(self.rpc("eth_getCode", addr, "latest"))

    def timestamp(self) -> int:
        return int(self.rpc("eth_getBlockByNumber", "latest", False)["timestamp"], 16)

    def logs(self, address: str, topics: list, from_block: int = 0) -> list[dict]:
        return self.rpc("eth_getLogs", {"address": address, "topics": topics, "fromBlock": hex(from_block),
                                        "toBlock": "latest"})

    # --- NESP by ABI name (outside SPEC §9) ---

    def abi_signature(self, name: str) -> str:
        entry = next(e for e in self._abi if e.get("type") == "function" and e.get("name") == name)
        return f"{name}({','.join(i['type'] for i in entry['inputs'])})"

    def abi_view_uint(self, to: str, name: str) -> int:
        return decode(["uint256"], self.call(to, selector(self.abi_signature(name))))[0]

    def abi_calldata(self, name: str, *args) -> bytes:
        entry = next(e for e in self._abi if e.get("type") == "function" and e.get("name") == name)
        return selector(self.abi_signature(name)) + encode([i["type"] for i in entry["inputs"]], list(args))

    def nesp_defaults(self, nesp: str) -> tuple[int, int, int]:
        """The windows NESP records when 0 is passed. Not in SPEC §9: read by ABI name."""
        return tuple(self.abi_view_uint(nesp, f"DEFAULT_{w}_SEC") for w in ("DUE", "REV", "DIS"))

    # --- SPEC §9 / contract spec reads ---

    def order(self, nesp: str, order_id: int) -> NespOrder:
        out = decode(["(" + ",".join(ORDER_TYPES) + ")"], self.call(nesp, selector(GET_ORDER) + encode(["uint256"], [order_id])))[0]
        return NespOrder(*(v.lower() if isinstance(v, str) else v for v in out))

    def registration(self, ravenport: str, nesp: str, order_id: int) -> Registration:
        d, reg, bound, aid = self.view(ravenport, REGISTRATION, ["address", "uint256"], [nesp, order_id],
                                       ["(bytes32,address,bool,uint256)"])[0]
        return Registration(hx(d), reg.lower(), bound, aid)

    def supported_nesp(self, ravenport: str) -> str:
        return self.view(ravenport, RAVENPORT_NESP, [], [], ["address"])[0].lower()

    def agent_bounds(self, ravenport: str, nesp: str, order_id: int) -> list[Bound]:
        out = []
        for log in self.logs(ravenport, [AGENT_BOUND, word(order_id)]):
            try:
                n, role, owner, wallet = decode(["address", "uint8", "address", "address"], unhex(log["data"]))
                registry = decode(["address"], unhex(log["topics"][2]))[0]
                agent_id = decode(["uint256"], unhex(log["topics"][3]))[0]
            except Exception:
                continue  # SPEC §7.4: a log that does not decode strictly does not exist
            if n.lower() == nesp:
                out.append(Bound(registry.lower(), agent_id, n.lower(), role, owner.lower(), wallet.lower(),
                                 int(log["blockNumber"], 16), int(log["logIndex"], 16)))
        return out

    def accepted(self, nesp: str, order_id: int) -> bool:
        return bool(self.logs(nesp, [ACCEPTED, word(order_id)]))

    def orders_for_contractor(self, nesp: str, contractor: str) -> list[int]:
        return sorted({int(log["topics"][1], 16) for log in self.logs(nesp, [ORDER_CREATED, None, None, word(contractor)])})

    # --- 8004 identity registry ---

    def owner_of(self, agent: AgentRef) -> str | None:
        try:
            return self.view(agent.registry, "ownerOf(uint256)", ["uint256"], [agent.agent_id], ["address"])[0].lower()
        except RpcError:
            return None

    def token_uri(self, agent: AgentRef) -> str:
        return self.view(agent.registry, "tokenURI(uint256)", ["uint256"], [agent.agent_id], ["string"])[0]

    def agent_wallet(self, agent: AgentRef) -> str:
        return self.view(agent.registry, "getAgentWallet(uint256)", ["uint256"], [agent.agent_id], ["address"])[0].lower()

    # --- SPEC §2.3 ---

    def signature_valid(self, signer: str, digest: bytes, sig: bytes) -> bool:
        """ECDSA when the signer has no code, else only ERC-1271 (EIP-7702 delegated accounts included)."""
        if not self.code(signer):
            return ecrecover(digest, sig) == signer
        try:
            out = self.call(signer, selector("isValidSignature(bytes32,bytes)") + encode(["bytes32", "bytes"], [digest, sig]))
        except RpcError:
            return False
        return out[:32] == ERC1271_MAGIC

    def signer_of(self, agent: AgentRef | None, wallet: str) -> str | None:
        """negotiation §4: an agent's side signs with the agent's current owner, a side without one with its wallet."""
        return self.owner_of(agent) if agent else wallet

    # --- transactions (stand-in buyer, runner-like test steps) ---

    def send(self, key: str, to: str, data: bytes, value: int = 0) -> dict:
        frm = Account.from_key(key).address
        tx = {"chainId": self.chain_id, "nonce": int(self.rpc("eth_getTransactionCount", frm, "pending"), 16),
              "to": checksum(to), "data": data, "value": value,
              "gasPrice": int(self.rpc("eth_gasPrice"), 16) * 2}
        tx["gas"] = int(self.rpc("eth_estimateGas", {"from": frm, "to": tx["to"], "data": hx(data), "value": hex(value)}), 16) * 2
        signed = Account.sign_transaction(tx, key)
        h = self.rpc("eth_sendRawTransaction", hx(bytes(signed.raw_transaction)))
        for _ in range(200):
            r = self.rpc("eth_getTransactionReceipt", h)
            if r:
                if r["status"] != "0x1":
                    raise RpcError(f"tx {h} reverted")
                return r
            time.sleep(0.05)
        raise RpcError(f"no receipt for {h}")

