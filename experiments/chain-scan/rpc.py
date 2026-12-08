"""Minimal JSON-RPC and HTTP helpers with timeouts and exponential backoff."""

import json
import os
import random
import time
import urllib.error
import urllib.request

UA = "Mozilla/5.0 (compatible; research-scan/0.1)"
PIN_BLOCK = 67112655
CHAIN_ID = 8453
IDENTITY_REGISTRY = "0x8004a169fb4a3325136eb29fa0ceb6d2e539a432"
STATE_RPC = os.environ.get("STATE_RPC", "https://mainnet.base.org")
LOGS_RPC = os.environ.get("LOGS_RPC", "https://base-rpc.publicnode.com")
HERE = os.path.dirname(os.path.abspath(__file__))
CACHE = os.path.join(HERE, "cache")
RESULTS = os.path.join(HERE, "results")


class RpcError(Exception):
    def __init__(self, error):
        super().__init__(str(error))
        self.error = error


def call(method, params, url=STATE_RPC, tries=8, timeout=60):
    body = json.dumps({"jsonrpc": "2.0", "id": 1, "method": method, "params": params}).encode()
    delay = 1.0
    for attempt in range(tries):
        req = urllib.request.Request(url, data=body, headers={"content-type": "application/json", "user-agent": UA})
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                out = json.loads(r.read())
        except (urllib.error.URLError, TimeoutError, ConnectionError, json.JSONDecodeError) as e:
            out = {"error": {"code": -1, "message": repr(e)}}
        if "result" in out:
            return out["result"]
        err = out.get("error", {})
        msg = str(err.get("message", "")).lower()
        retryable = err.get("code") in (-1, -32011, -32005, 429) or any(
            s in msg for s in ("limit", "rate", "timeout", "busy", "unavailable", "too many", "429", "503", "502")
        )
        if not retryable or attempt == tries - 1:
            raise RpcError(err)
        time.sleep(delay + random.random())
        delay = min(delay * 2, 60)
    raise RpcError({"message": "exhausted"})


def http_get(url, timeout=15, max_bytes=2_000_000):
    """Return (status, bytes or None, error str or None). Never raises."""
    req = urllib.request.Request(url, headers={"user-agent": UA, "accept": "application/json, */*"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            data = r.read(max_bytes + 1)
            if len(data) > max_bytes:
                return r.status, None, "too_large"
            return r.status, data, None
    except urllib.error.HTTPError as e:
        return e.code, None, f"http_{e.code}"
    except Exception as e:  # noqa: BLE001 - classify every network failure
        return None, None, type(e).__name__
