"""Fetch the primary sources this experiment relies on, pinned to commits, and check on-chain code.

Each file is downloaded from raw.githubusercontent.com at a fixed commit into cache/std, hashed, and
listed with the facts it backs. Every contract address taken from these sources is checked for
deployed code on Base at PIN_BLOCK. Writes results/sources.json.
"""

import hashlib
import json
import os
import shutil

from rpc import CACHE, PIN_BLOCK, RESULTS, call, http_get

RAW = "https://raw.githubusercontent.com/{repo}/{commit}/{path}"
FILES = [
    ("ethereum/ERCs", "503591a6e80e6e1affdd6403341e25269141f046", "ERCS/erc-8004.md", "ERC-8004 text: registration file structure, agentWallet, events"),
    ("erc-8004/erc-8004-contracts", "b9e466c250744a7e06b13dff9d3c2844ed64f825", "README.md", "Identity Registry address on Base mainnet"),
    ("erc-8004/erc-8004-contracts", "b9e466c250744a7e06b13dff9d3c2844ed64f825", "contracts/IdentityRegistryUpgradeable.sol", "agentId = _lastId++ from 0; storage slot; getAgentWallet"),
    ("erc-8004/best-practices", "8a99b86e9b3b518138187686fa8f757beb01cea8", "Registration.md", "no JSON schema published by the 8004 org"),
    ("coinbase/x402", "0e6e8c55d86b4f14234fb6e49a4052074fb93e57", "contracts/evm/README.md", "x402 Permit2 proxy and batch settlement addresses on Base"),
    ("coinbase/x402", "0e6e8c55d86b4f14234fb6e49a4052074fb93e57", "specs/schemes/exact/scheme_exact_evm.md", "x402 exact: EIP-3009 default, Permit2 fallback"),
    ("coinbase/x402", "0e6e8c55d86b4f14234fb6e49a4052074fb93e57", "DEFAULT_ASSETS.md", "USDC on Base is the x402 default asset"),
    ("coinbase/x402", "0e6e8c55d86b4f14234fb6e49a4052074fb93e57", "contracts/evm/src/x402BatchSettlement.sol", "batch settlement events"),
    ("Virtual-Protocol/acp-node", "49dafb4277de646c1c9956bbd74c2313e804de78", "src/configs/acpConfigs.ts", "ACP contract addresses on Base (v1/v2 configs)"),
    ("Virtual-Protocol/acp-node-v2", "392dcc6eb17a6884c214c21aff31afa1b99f45ae", "src/core/constants.ts", "ACP contract address on Base (node-v2 SDK)"),
    ("Virtual-Protocol/acp-node-v2", "392dcc6eb17a6884c214c21aff31afa1b99f45ae", "src/core/acpAbi.ts", "ACP job events"),
    ("agent0lab/agent0-py", "943433e0a1e4e0bc7164cbb46967521e9a604097", "agent0_sdk/core/models.py", "agent0-py RegistrationFile.from_dict (executed by compat.py)"),
    ("agent0lab/agent0-py", "943433e0a1e4e0bc7164cbb46967521e9a604097", "agent0_sdk/core/sdk.py", "agent0-py loadAgent calls from_dict"),
    ("agent0lab/agent0-ts", "a6fb48773cdeb02af77cccda2a610ec81049d4b2", "src/core/sdk.ts", "agent0-ts _transformEndpointLegacy keeps only name/endpoint/version"),
    ("agent0lab/subgraph", "909a9d4518432c641e06fdb731b480fb0e9340dd", "src/utils/registration-parser.ts", "subgraph keeps name/endpoint/version/capabilities/skills/domains per entry"),
]
CONTRACTS = {
    "erc8004_identity_registry": "0x8004A169FB4a3325136EB29fA0ceB6D2e539a432",
    "usdc": "0x833589fCD6eDb6E08f4c7C32D4f71b54bdA02913",
    "x402_exact_permit2_proxy": "0x402085c248EeA27D92E8b30b2C58ed07f9E20001",
    "x402_upto_permit2_proxy": "0x4020A4f3b7b90ccA423B9fabCc0CE57C6C240002",
    "x402_batch_settlement": "0x4020074e9dF2ce1deE5A9C1b5c3f541D02a10003",
    "acp_node_v1_cfg": "0x6a1FE26D54ab0d3E1e3168f2e0c0cDa5cC0A0A4A",
    "acp_node_v2_cfg": "0xa6C9BA866992cfD7fd6460ba912bfa405adA9df0",
    "acp_node_v2_sdk": "0x238E541BfefD82238730D00a2208E5497F1832E0",
}


def main():
    std = os.path.join(CACHE, "std", "pinned")
    os.makedirs(std, exist_ok=True)
    files = []
    for repo, commit, path, backs in FILES:
        url = RAW.format(repo=repo, commit=commit, path=path)
        status, data, err = http_get(url, timeout=30)
        if data is None:
            raise SystemExit(f"fetch failed {url}: {err}")
        local = os.path.join(std, repo.replace("/", "__") + "__" + path.replace("/", "__"))
        with open(local, "wb") as f:
            f.write(data)
        files.append({"repo": repo, "commit": commit, "path": path, "sha256": hashlib.sha256(data).hexdigest(), "backs": backs})
    vendor = os.path.join(CACHE, "vendor")
    os.makedirs(vendor, exist_ok=True)
    shutil.copy(os.path.join(std, "agent0lab__agent0-py__agent0_sdk__core__models.py"), os.path.join(vendor, "agent0py_models.py"))
    code = {name: (len(call("eth_getCode", [a, hex(PIN_BLOCK)])) - 2) // 2 for name, a in CONTRACTS.items()}
    os.makedirs(RESULTS, exist_ok=True)
    with open(os.path.join(RESULTS, "sources.json"), "w") as f:
        json.dump({"pin_block": PIN_BLOCK, "files": files, "contracts": CONTRACTS, "code_size_at_pin": code}, f, indent=1)
    print(json.dumps(code))


if __name__ == "__main__":
    main()
