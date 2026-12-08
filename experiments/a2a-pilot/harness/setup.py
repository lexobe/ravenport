"""Deploy the pilot chain state on a running anvil and write env.json.

Deploys the pilot 8004 registry, the real NESPCore from .nesp/, and the Ravenport proxy behind a 7-day
timelock; registers the buyer's agent (id 0) and the seller's agent (id 1).

Usage: setup.py --rpc URL --ports SELLER,BIDDER,BUYER --out env.json
"""

import argparse
import json
import pathlib

from chain import Chain, calldata
from eth_account import Account

ROOT = pathlib.Path(__file__).resolve().parents[3]
OUT = ROOT / "out"

# anvil's default mnemonic, accounts 0-6
KEYS = [
    "0xac0974bec39a17e36ba4a6b4d238ff944bacb478cbed5efcae784d7bf4f2ff80",
    "0x59c6995e998f97a5a0044966f0945389dc9e86dae88c7a8412f4603b6b78690d",
    "0x5de4111afa1a4b94908f83103eb1f1706367c2e68ca870fc3fb9a804cdab365a",
    "0x7c852118294e51e653712a81e05800f419141751be58f605c371e15141b007a6",
    "0x47e179ec197488593b187f80a00eb0da91f1b9d0b13f8733639f19c30a34926a",
    "0x8b3a350cf5c34c9194ca85829a2df0ec3153be0318b5e2d3348e872092edffba",
    "0x92db14e403b83dfe3df233f83dfa3a0d7096f21ca9b0d6d6b8d88b2b4ec1564e",
]
DEPLOYER, SELLER_OWNER, SELLER_WALLET, BUYER_OWNER, BUYER_WALLET, BIDDER_WALLET, RUNNER = KEYS


def addr(key: str) -> str:
    return Account.from_key(key).address


def register(chain: Chain, registry: str, owner_key: str, wallet_key: str, uri: str) -> int:
    owner = addr(owner_key)
    agent_id = chain.call(registry, "nextAgentId()", [], [], ["uint256"])[0]
    chain.transact(owner, registry, "register(string)", ["string"], [uri])
    chain.transact(owner, registry, "setAgentWallet(uint256,address)", ["uint256", "address"],
                   [agent_id, addr(wallet_key)])
    return agent_id


def main() -> None:
    p = argparse.ArgumentParser()
    p.add_argument("--rpc", default="http://127.0.0.1:8545")
    p.add_argument("--ports", default="8711,8712,8721")
    p.add_argument("--out", required=True)
    a = p.parse_args()
    seller_port, bidder_port, buyer_port = (int(x) for x in a.ports.split(","))
    chain = Chain(a.rpc)
    me = addr(DEPLOYER)

    registry = chain.deploy(me, OUT / "MiniIdentityRegistry.sol/MiniIdentityRegistry.json")
    nesp = chain.deploy(me, ROOT / ".nesp/NESPCore.json", ["address"], [me])
    timelock = chain.deploy(me, OUT / "TimelockController.sol/TimelockController.json",
                            ["uint256", "address[]", "address[]", "address"], [7 * 86400, [me], [me], "0x" + "00" * 20])
    impl = chain.deploy(me, OUT / "Ravenport.sol/Ravenport.json")
    init = calldata("initialize(address,address)", ["address", "address"], [nesp, timelock])
    proxy = chain.deploy(me, OUT / "ERC1967Proxy.sol/ERC1967Proxy.json", ["address", "bytes"], [impl, init])

    base = "http://127.0.0.1:{}".format
    buyer_id = register(chain, registry, BUYER_OWNER, BUYER_WALLET, base(buyer_port) + "/registration.json")
    seller_id = register(chain, registry, SELLER_OWNER, SELLER_WALLET, base(seller_port) + "/registration.json")

    env = {
        "rpcUrl": a.rpc,
        "chainId": int(chain.rpc("eth_chainId"), 16),
        "contracts": {
            "ravenport": proxy, "nesp": nesp, "identityRegistry": registry,
            "ravenportImplementation": impl, "timelock": timelock,
        },
        "nespAbi": str(ROOT / ".nesp/NESPCore.json"),
        "parties": {
            "seller": {"port": seller_port, "baseUrl": base(seller_port), "ownerKey": SELLER_OWNER,
                       "walletKey": SELLER_WALLET, "agentId": str(seller_id)},
            "bidder": {"port": bidder_port, "baseUrl": base(bidder_port), "ownerKey": None,
                       "walletKey": BIDDER_WALLET, "agentId": None},
            "buyer": {"port": buyer_port, "baseUrl": base(buyer_port), "ownerKey": BUYER_OWNER,
                      "walletKey": BUYER_WALLET, "agentId": str(buyer_id)},
        },
        "runner": {"key": RUNNER},
    }
    pathlib.Path(a.out).write_text(json.dumps(env, indent=2) + "\n")
    print(json.dumps(env["contracts"]))


if __name__ == "__main__":
    main()
