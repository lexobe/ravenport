"""Minimal JSON-RPC and HTTP helpers shared by the 8004-trust experiments (stdlib only)."""

import json
import os
import time
import urllib.error
import urllib.request

USER_AGENT = "generic-client"
DEFAULT_RPC = "https://mainnet.base.org"

REGISTRY = "0x8004a169fb4a3325136eb29fa0ceb6d2e539a432"
PINNED_BLOCK = 67112655

IMPL_SLOT = "0x360894a13ba1a3210667c828492db98dca3e2076cc3735a920a3ca505d382bbc"
ADMIN_SLOT = "0xb53127684a568b3173ae13b9f8a6016e243e63b6e8ee1178d6a717850b5d6103"
BEACON_SLOT = "0xa3f0ad74e5423aebfd80d3ef4346578335a9a72aeaee59ff6cb3582b35133d50"
UPGRADED_TOPIC = "0xbc7cd75a20ee27fd9adebab32041f755214dbc6bffa90cc0225b39da2e5c2d3b"


def rpc_url():
    return os.environ.get("BASE_RPC_URL") or DEFAULT_RPC


class RpcError(Exception):
    pass


class Rpc:
    def __init__(self, url):
        self.url = url
        self.calls = 0

    def __call__(self, method, params):
        body = json.dumps({"jsonrpc": "2.0", "id": 1, "method": method, "params": params}).encode()
        for attempt in range(8):
            req = urllib.request.Request(
                self.url, data=body, headers={"content-type": "application/json", "User-Agent": USER_AGENT}
            )
            try:
                with urllib.request.urlopen(req, timeout=60) as r:
                    reply = json.loads(r.read())
            except urllib.error.HTTPError as e:
                if e.code == 429:
                    time.sleep(2**attempt)
                    continue
                raise
            self.calls += 1
            if "error" in reply:
                err = reply["error"]
                if err.get("code") == -32011 and attempt < 3:
                    time.sleep(2**attempt)
                    continue
                raise RpcError(f"{method}: {err}")
            return reply["result"]
        raise RpcError(f"{method}: rate limited")

    def storage(self, addr, slot, block):
        return "0x" + self("eth_getStorageAt", [addr, slot, hex(block)])[2:].rjust(64, "0")

    def code(self, addr, block):
        return self("eth_getCode", [addr, hex(block)])

    def nonce(self, addr, block):
        return int(self("eth_getTransactionCount", [addr, hex(block)]), 16)

    def call(self, to, data, block):
        return self("eth_call", [{"to": to, "data": data}, hex(block)])


def slot_address(word):
    return "0x" + word[-40:]


def get_json(url):
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, "Accept": "application/json"})
    with urllib.request.urlopen(req, timeout=120) as r:
        return json.loads(r.read())


def get_raw(url, accept="application/vnd.github.raw"):
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, "Accept": accept})
    with urllib.request.urlopen(req, timeout=120) as r:
        return r.read()
