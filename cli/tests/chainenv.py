"""A fresh anvil per test with the real NESPCore, a Ravenport proxy, an identity registry and an ERC-20.

Ravenport and the mocks come from `forge build` in this repository. NESPCore comes from .nesp/NESPCore.json, which
script/build-nesp.sh writes from a local NESP checkout; it is never committed.
"""

import json
import os
import socket
import subprocess
import sys
import time
from pathlib import Path

from eth_abi import encode
from eth_account import Account

from ravenport_cli.chain import Fn, Rpc, RpcError, sign_tx

ROOT = Path(__file__).resolve().parents[2]
CLI_DIR = ROOT / "cli"
FOUNDRY = Path(os.environ.get("FOUNDRY_BIN", Path.home() / ".foundry" / "bin"))
NESP_ARTIFACT = ROOT / ".nesp" / "NESPCore.json"
SOURCES = ["src/Ravenport.sol", "test/mocks/MockIdentityRegistry.sol", "test/mocks/MockERC20.sol",
           "lib/openzeppelin-contracts/contracts/proxy/ERC1967/ERC1967Proxy.sol"]

MINT_721 = Fn("mint(address,uint256)")
MINT_20 = Fn("mint(address,uint256)")
TRANSFER_721 = Fn("transferFrom(address,address,uint256)")
INITIALIZE = Fn("initialize(address,address)")
ACCEPT_ORDER = Fn("acceptOrder(uint256)")
BALANCE_OF = Fn("balanceOf(address)", ["uint256"])

LISTING = ["--listing-kind", "service", "--listing-uri", "ipfs://listing-a", "--listing-hash", "0x" + "11" * 32]
OTHER_LISTING = ["--listing-kind", "service", "--listing-uri", "ipfs://listing-b", "--listing-hash", "0x" + "22" * 32]


def build() -> None:
    subprocess.run([FOUNDRY / "forge", "build", *SOURCES], cwd=ROOT, check=True, capture_output=True)


def nesp_commit() -> str | None:
    commit = ROOT / ".nesp" / "commit"
    return commit.read_text().strip() if NESP_ARTIFACT.exists() and commit.exists() else None


def _bytecode(path: Path) -> bytes:
    return bytes.fromhex(json.loads(path.read_text())["bytecode"]["object"].removeprefix("0x"))


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class Env:
    """Accounts: deployer, client, contractor, owner (an agent owner with no order role), other (a second client)."""

    def __init__(self, tmp: Path):
        self.tmp, port = tmp, _free_port()
        config = tmp / "anvil.json"
        self.proc = subprocess.Popen([FOUNDRY / "anvil", "--port", str(port), "--silent", "--config-out", str(config)],
                                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        self.url = f"http://127.0.0.1:{port}"
        self.rpc = Rpc(self.url, 10)
        for _ in range(100):
            try:
                self.chain_id = int(self.rpc("eth_chainId"), 16)
                break
            except Exception:
                time.sleep(0.05)
        keys = json.loads(config.read_text())["private_keys"]
        self.keys = dict(zip(("deployer", "client", "contractor", "owner", "other"), keys))
        self.addr = {name: Account.from_key(k).address.lower() for name, k in self.keys.items()}

        deployer = self.keys["deployer"]
        self.nesp = self.deploy(deployer, _bytecode(NESP_ARTIFACT) + encode(["address"], [self.addr["deployer"]]))
        impl = self.deploy(deployer, _bytecode(ROOT / "out/Ravenport.sol/Ravenport.json"))
        init = INITIALIZE.calldata(self.nesp, self.addr["deployer"])
        self.ravenport = self.deploy(deployer, _bytecode(ROOT / "out/ERC1967Proxy.sol/ERC1967Proxy.json")
                                     + encode(["address", "bytes"], [impl, init]))
        self.registry = self.deploy(deployer, _bytecode(ROOT / "out/MockIdentityRegistry.sol/MockIdentityRegistry.json"))
        self.token = self.deploy(deployer, _bytecode(ROOT / "out/MockERC20.sol/MockERC20.json"))
        for agent_id, holder in ((1, "client"), (2, "contractor"), (3, "owner"), (4, "other")):
            self.send(deployer, self.registry, MINT_721.calldata(self.addr[holder], agent_id))
        for holder in ("client", "other"):
            self.send(deployer, self.token, MINT_20.calldata(self.addr[holder], 10 ** 24))

    def close(self) -> None:
        self.proc.terminate()
        self.proc.wait(5)

    def agent(self, agent_id: int) -> str:
        return f"{self.registry}:{agent_id}"

    def send(self, key: str, to: str | None, data: bytes, value: int = 0) -> dict:
        frm = Account.from_key(key).address
        nonce = int(self.rpc("eth_getTransactionCount", frm, "pending"), 16)
        call = {"from": frm, "data": "0x" + data.hex(), "value": hex(value), **({"to": to} if to else {})}
        gas = int(self.rpc("eth_estimateGas", call), 16) * 2
        if to is None:
            signed = Account.sign_transaction({"chainId": self.chain_id, "nonce": nonce, "data": data, "value": value,
                                               "gas": gas, "gasPrice": int(self.rpc("eth_gasPrice"), 16) * 2}, key)
            raw = "0x" + bytes(signed.raw_transaction).hex()
        else:
            raw, _ = sign_tx(key, self.chain_id, nonce, to, data, value, gas, int(self.rpc("eth_gasPrice"), 16) * 2)
        h = self.rpc("eth_sendRawTransaction", raw)
        receipt = self.rpc("eth_getTransactionReceipt", h)
        if receipt is None:
            self.rpc("evm_mine")
            receipt = self.rpc("eth_getTransactionReceipt", h)
        if receipt["status"] != "0x1":
            raise RpcError(f"setup tx to {to} reverted")
        return receipt

    def deploy(self, key: str, initcode: bytes) -> str:
        return self.send(key, None, initcode)["contractAddress"].lower()

    def logs(self, address: str, event, *topics) -> list[dict]:
        found = self.rpc("eth_getLogs", {"address": address, "topics": [event.topic, *topics], "fromBlock": "0x0",
                                         "toBlock": "latest"})
        return [event.decode(log) for log in found]

    def nonce(self, who: str) -> int:
        return int(self.rpc("eth_getTransactionCount", self.addr[who], "latest"), 16)

    def cli(self, who: str, *args: str, rpc: str | None = None, fault: str | None = None, wait: float = 10,
            extra_env: dict | None = None) -> subprocess.CompletedProcess:
        """Run the CLI as `who`, with that party's own state directory and key in the environment."""
        env = {**os.environ, "RAVENPORT_KEY": self.keys[who], **(extra_env or {})}
        env.pop("RAVENPORT_FAULT", None)
        if fault:
            env["RAVENPORT_FAULT"] = fault
        cmd = [sys.executable, "-m", "ravenport_cli", *args, "--rpc", rpc or self.url, "--ravenport", self.ravenport,
               "--state-dir", str(self.tmp / f"state-{who}"), "--wait", str(wait), "--rpc-timeout", "2"]
        out = subprocess.run(cmd, cwd=CLI_DIR, env=env, capture_output=True, text=True, timeout=120)
        print(f"$ {who}: {' '.join(args)} -> {out.returncode}\n{out.stdout}{out.stderr}")
        return out

    def state_dir(self, who: str) -> Path:
        return self.tmp / f"state-{who}"


def create_args(env, intent: str, *extra: str) -> list[str]:
    return ["client", "create", "--intent", intent, "--contractor", env.addr["contractor"], "--amount", "1000", *extra]


def status(env, who: str, *args: str) -> dict:
    out = env.cli(who, "status", "--json", *args)
    assert out.returncode == 0
    return json.loads(out.stdout)


def rows(st: dict) -> dict[str, str]:
    return {r[0]: r[2] for r in st["rows"]}


def nesp_fn(name: str) -> Fn:
    """A NESP function outside the public ABI, read from the local artifact so its signature never enters git."""
    abi = json.loads(NESP_ARTIFACT.read_text())["abi"]
    (item,) = [x for x in abi if x.get("type") == "function" and x["name"] == name]
    return Fn(f"{name}({','.join(i['type'] for i in item['inputs'])})")
