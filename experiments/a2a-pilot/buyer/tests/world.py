"""Test helpers: start the devchain and the parties as the runner would, and call their control operations."""

import json
import os
import signal
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

from eth_abi import decode
from eth_account import Account
from eth_utils import keccak

ROOT = Path(__file__).resolve().parents[2]
PY = sys.executable
PORT = 18745


class World:
    def __init__(self, run_dir: Path):
        self.dir = run_dir
        self.env_path = run_dir / "env.json"
        self.env = json.loads(self.env_path.read_text())
        self.procs: dict[str, subprocess.Popen] = {}
        self.reg = f"eip155:{self.env['chainId']}:{self.env['contracts']['identityRegistry'].lower()}"

    @classmethod
    def fresh(cls, run_dir: Path) -> "World":
        pid = run_dir / "anvil.pid"
        if pid.exists():
            try:
                os.kill(int(pid.read_text()), signal.SIGTERM)
            except (ProcessLookupError, ValueError):
                pass
            time.sleep(0.5)
        for name in ("wire.jsonl", "cli.jsonl"):
            (run_dir / name).unlink(missing_ok=True)
        env = {**os.environ, "PILOT_PYTHON": PY}
        env.setdefault("PILOT_ROOT", str(Path(os.environ["PILOT_ROOT"])))
        subprocess.run(["sh", "harness/devchain.sh", str(PORT), str(run_dir)], cwd=ROOT, env=env, check=True,
                       capture_output=True)
        return cls(run_dir)

    def agent(self, role: str) -> dict:
        return {"agentRegistry": self.reg, "agentId": self.env["parties"][role]["agentId"]}

    def listing_uri(self, name: str) -> str:
        return self.env["parties"]["seller"]["baseUrl"] + f"/listings/{name}.json"

    def start(self, role: str) -> None:
        module = "buyer" if role == "buyer" else "buyer.standin"
        log = open(self.dir / f"{role}.out", "a")
        env = {**os.environ, "PILOT_WIRE_LOG": str(self.dir / "wire.jsonl"), "PILOT_CLI_LOG": str(self.dir / "cli.jsonl")}
        self.procs[role] = subprocess.Popen([PY, "-m", module, "--env", str(self.env_path), "--role", role], cwd=ROOT,
                                            stdout=log, stderr=subprocess.STDOUT, env=env)
        for _ in range(100):
            try:
                self.ctl(role, "state")
                return
            except (urllib.error.URLError, ConnectionError):
                time.sleep(0.1)
        raise RuntimeError(f"{role} did not start")

    def stop(self, role: str) -> None:
        p = self.procs.pop(role, None)
        if p and p.poll() is None:
            p.kill()
            p.wait()

    def close(self) -> None:
        for role in list(self.procs):
            self.stop(role)
        pid = self.dir / "anvil.pid"
        if pid.exists():
            try:
                os.kill(int(pid.read_text()), signal.SIGTERM)
            except ProcessLookupError:
                pass

    def ctl(self, role: str, op: str, body: dict | None = None, timeout: float = 300) -> dict:
        url = self.env["parties"][role]["baseUrl"] + "/control/" + op
        data = None if body is None else json.dumps(body).encode()
        req = urllib.request.Request(url, data=data, method="GET" if body is None else "POST",
                                     headers={"Content-Type": "application/json"})
        return json.loads(urllib.request.urlopen(req, timeout=timeout).read())

    def get_raw(self, role: str, path: str) -> bytes:
        return urllib.request.urlopen(self.env["parties"][role]["baseUrl"] + path, timeout=30).read()

    def post_raw(self, role: str, body: bytes) -> dict:
        req = urllib.request.Request(self.env["parties"][role]["baseUrl"] + "/a2a", data=body, method="POST",
                                     headers={"Content-Type": "application/json"})
        return json.loads(urllib.request.urlopen(req, timeout=60).read())

    # ---- chain, as the runner does it ----
    def rpc(self, method: str, *params):
        body = json.dumps({"jsonrpc": "2.0", "id": 1, "method": method, "params": list(params)}).encode()
        req = urllib.request.Request(self.env["rpcUrl"], data=body, headers={"Content-Type": "application/json"})
        out = json.loads(urllib.request.urlopen(req, timeout=30).read())
        if "error" in out:
            raise RuntimeError(out["error"])
        return out["result"]

    def send_tx(self, key: str, to: str, data: bytes, value: int = 0) -> dict:
        acct = Account.from_key(key)
        tx = {"to": to, "data": "0x" + data.hex(), "value": value, "chainId": self.env["chainId"],
              "nonce": int(self.rpc("eth_getTransactionCount", acct.address, "pending"), 16),
              "gas": 1_000_000, "type": 2, "maxPriorityFeePerGas": 10**9,
              "maxFeePerGas": 2 * int(self.rpc("eth_getBlockByNumber", "latest", False)["baseFeePerGas"], 16) + 10**9}
        h = self.rpc("eth_sendRawTransaction", "0x" + acct.sign_transaction(tx).raw_transaction.hex())
        for _ in range(100):
            r = self.rpc("eth_getTransactionReceipt", h)
            if r:
                return r
            time.sleep(0.05)
        raise RuntimeError("no receipt")

    def created_orders(self) -> list[int]:
        """Every order id in NESP's OrderCreated logs (a SPEC §9 event; its signature comes from the ABI)."""
        with open(self.env["nespArtifact"]) as f:
            (event,) = [e for e in json.load(f)["abi"] if e.get("type") == "event" and e.get("name") == "OrderCreated"]
        inputs = event["inputs"]
        topic = "0x" + keccak(text=f"OrderCreated({','.join(i['type'] for i in inputs)})").hex()
        logs = self.rpc("eth_getLogs", {"address": self.env["contracts"]["nesp"], "fromBlock": "0x0",
                                        "toBlock": "latest", "topics": [topic]})
        indexed = [i for i in inputs if i.get("indexed")]
        plain = [i for i in inputs if not i.get("indexed")]
        out = []
        for log in logs:
            row = {i["name"]: decode([i["type"]], bytes.fromhex(t[2:]))[0] for i, t in zip(indexed, log["topics"][1:])}
            row.update(zip([i["name"] for i in plain], decode([i["type"] for i in plain], bytes.fromhex(log["data"][2:]))))
            out.append(row["orderId"])
        return out
