"""Deploy the pilot chain state on a running anvil and write env.json (control-api.md describes it).

Deploys the pilot 8004 registry, the real NESPCore from .nesp/, a mock ERC-20, and the Ravenport proxy
owned by a 7-day timelock. Registers the buyer's agent (id 0, owned by the buyer wallet) and the
seller's agent (id 1, owned by a separate owner key, with the seller wallet as its agentWallet).

Usage: setup.py --rpc URL --out env.json --state-root DIR [--ports SELLER,BIDDER,BUYER]
The repository root (out/, .nesp/, cli/) is PILOT_ROOT, or the checkout this file sits in.
"""

import argparse
import json
import os
import pathlib
import socket
import sys
import time

from chain import Chain, calldata
from eth_account import Account

ROOT = pathlib.Path(os.environ.get("PILOT_ROOT") or pathlib.Path(__file__).resolve().parents[3])
OUT = ROOT / "out"

# anvil's default mnemonic, accounts 0-5
KEYS = [
    "0xac0974bec39a17e36ba4a6b4d238ff944bacb478cbed5efcae784d7bf4f2ff80",
    "0x59c6995e998f97a5a0044966f0945389dc9e86dae88c7a8412f4603b6b78690d",
    "0x5de4111afa1a4b94908f83103eb1f1706367c2e68ca870fc3fb9a804cdab365a",
    "0x7c852118294e51e653712a81e05800f419141751be58f605c371e15141b007a6",
    "0x47e179ec197488593b187f80a00eb0da91f1b9d0b13f8733639f19c30a34926a",
    "0x8b3a350cf5c34c9194ca85829a2df0ec3153be0318b5e2d3348e872092edffba",
]
DEPLOYER, SELLER_OWNER, SELLER_WALLET, BUYER, BIDDER_WALLET, STRANGER = KEYS
TOKENS = 10**24


def addr(key: str) -> str:
    return Account.from_key(key).address


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def register(chain: Chain, registry: str, owner_key: str, wallet_key: str, uri: str) -> int:
    owner = addr(owner_key)
    agent_id = chain.call(registry, "nextAgentId()", [], [], ["uint256"])[0]
    chain.transact(owner, registry, "register(string)", ["string"], [uri])
    chain.transact(owner, registry, "setAgentWallet(uint256,address)", ["uint256", "address"],
                   [agent_id, addr(wallet_key)])
    return agent_id


def main() -> None:
    p = argparse.ArgumentParser()
    p.add_argument("--rpc", required=True)
    p.add_argument("--out", required=True)
    p.add_argument("--state-root", required=True)
    p.add_argument("--ports", help="SELLER,BIDDER,BUYER; free ports when omitted")
    a = p.parse_args()
    ports = [int(x) for x in a.ports.split(",")] if a.ports else [free_port() for _ in range(3)]
    chain = Chain(a.rpc)
    me = addr(DEPLOYER)

    registry = chain.deploy(me, OUT / "MiniIdentityRegistry.sol/MiniIdentityRegistry.json")
    nesp = chain.deploy(me, ROOT / ".nesp/NESPCore.json", ["address"], [me])
    token = chain.deploy(me, OUT / "MockERC20.sol/MockERC20.json")
    timelock = chain.deploy(me, OUT / "TimelockController.sol/TimelockController.json",
                            ["uint256", "address[]", "address[]", "address"], [7 * 86400, [me], [me], "0x" + "00" * 20])
    impl = chain.deploy(me, OUT / "Ravenport.sol/Ravenport.json")
    init = calldata("initialize(address,address)", ["address", "address"], [nesp, timelock])
    proxy = chain.deploy(me, OUT / "ERC1967Proxy.sol/ERC1967Proxy.json", ["address", "bytes"], [impl, init])
    for holder in (BUYER, STRANGER):
        chain.transact(me, token, "mint(address,uint256)", ["address", "uint256"], [addr(holder), TOKENS])

    seller_port, bidder_port, buyer_port = ports
    base = "http://127.0.0.1:{}".format
    buyer_id = register(chain, registry, BUYER, BUYER, base(buyer_port) + "/registration.json")
    seller_id = register(chain, registry, SELLER_OWNER, SELLER_WALLET, base(seller_port) + "/registration.json")
    state = pathlib.Path(a.state_root).resolve()

    def party(port, owner, wallet, agent_id, role):
        return {"port": port, "baseUrl": base(port), "ownerKey": owner, "walletKey": wallet,
                "agentId": None if agent_id is None else str(agent_id), "stateDir": str(state / role)}

    env = {
        "rpcUrl": a.rpc,
        "chainId": int(chain.rpc("eth_chainId"), 16),
        "startTime": int(time.time()),
        "contracts": {"ravenport": proxy, "nesp": nesp, "identityRegistry": registry, "token": token,
                      "ravenportImplementation": impl, "timelock": timelock},
        "nespArtifact": str(ROOT / ".nesp/NESPCore.json"),
        "nespCommit": (ROOT / ".nesp/commit").read_text().strip(),
        "cli": {"argv": [sys.executable, "-m", "ravenport_cli"], "cwd": str(ROOT / "cli")},
        "parties": {
            "seller": party(seller_port, SELLER_OWNER, SELLER_WALLET, seller_id, "seller"),
            "bidder": party(bidder_port, None, BIDDER_WALLET, None, "bidder"),
            "buyer": party(buyer_port, BUYER, BUYER, buyer_id, "buyer"),
        },
        "stranger": {"key": STRANGER},
    }
    pathlib.Path(a.out).write_text(json.dumps(env, indent=2) + "\n")
    print(json.dumps(env["contracts"]))


if __name__ == "__main__":
    main()
