"""Fixtures for the self-test: a fresh devchain, the seller and bidder as real processes, the stand-in buyer."""

import json
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

PILOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(PILOT))

import transport  # noqa: E402

PY = sys.executable
PORT = int(os.environ.get("SELLER_TEST_ANVIL_PORT", "18845"))
DIR = PILOT / os.environ.get("SELLER_TEST_DIR", "dev")


class Proc:
    """One party process, started with `PY -m seller --env ENV --role ROLE` as the runner would."""

    def __init__(self, env_path: Path, env: dict, role: str):
        self.env_path, self.env, self.role = env_path, env, role
        self.base = env["parties"][role]["baseUrl"]
        self.p = None
        self.log = open(DIR / f"{role}.log", "a")

    def start(self) -> None:
        self.p = subprocess.Popen([PY, "-m", "seller", "--env", str(self.env_path), "--role", self.role], cwd=PILOT,
                                  stdout=self.log, stderr=subprocess.STDOUT)
        for _ in range(100):
            try:
                if transport.request("GET", self.base + "/control/state", sender="test")[0] == 200:
                    return
            except OSError:
                time.sleep(0.1)
        raise RuntimeError(f"{self.role} did not start")

    def stop(self) -> None:
        if self.p and self.p.poll() is None:
            self.p.kill()
            self.p.wait()

    def ctl(self, op: str, body: dict | None = None, timeout: float = 120) -> dict:
        if op == "state":
            raw = transport.request("GET", self.base + "/control/state", sender="test", timeout=timeout)[1]
        else:
            raw = transport.request("POST", f"{self.base}/control/{op}", json.dumps(body or {}).encode(), sender="test",
                                    timeout=timeout)[1]
        return json.loads(raw)

    def order(self, order_id: int) -> dict | None:
        return next((o for o in self.ctl("state")["orders"] if o["orderId"] == str(order_id)), None)

    def wait_order(self, order_id: int, statuses=("accepted", "refused", "waiting"), timeout: float = 90) -> dict:
        end = time.time() + timeout
        while time.time() < end:
            o = self.order(order_id)
            if o and o["status"] in statuses:
                return o
            time.sleep(0.3)
        raise AssertionError(f"order {order_id}: {self.order(order_id)}")


@pytest.fixture(scope="session")
def env():
    root = os.environ.get("PILOT_ROOT", "/home/lexobe/workspaces/ravenport/.claude/worktrees/agent-a9ca07c5f4388d01e")
    subprocess.run(["sh", "harness/devchain.sh", str(PORT), str(DIR)], cwd=PILOT, check=True, capture_output=True,
                   env={**os.environ, "PILOT_ROOT": root, "PILOT_PYTHON": PY})
    yield json.loads((DIR / "env.json").read_text())


@pytest.fixture(autouse=True)
def flush_fee_history(request):
    """The CLI signs at 2 x eth_gasPrice and anvil suggests the next price from recent tips, so the price doubles
    with every CLI transaction until wallets run dry. Empty blocks reset the suggestion between tests."""
    if "env" in request.fixturenames:
        env = request.getfixturevalue("env")
        transport.request("POST", env["rpcUrl"], json.dumps({"jsonrpc": "2.0", "id": 1, "method": "anvil_mine",
                                                              "params": ["0x40"]}).encode(), sender="test")


@pytest.fixture(scope="session")
def seller(env):
    p = Proc(DIR / "env.json", env, "seller")
    p.start()
    yield p
    p.stop()


@pytest.fixture(scope="session")
def bidder(env):
    p = Proc(DIR / "env.json", env, "bidder")
    p.start()
    yield p
    p.stop()


@pytest.fixture(scope="session")
def buyer(env):
    from seller.standin import Buyer
    b = Buyer(env)
    yield b
    b.close()
