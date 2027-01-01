"""Read-only release checks. Never open an external socket or start a wallet."""

import json
from pathlib import Path
from unittest.mock import patch
import sys
import pytest
from ravenport import cli
from ravenport.common import check_version
from ravenport.contract import contract

ROOT = Path(__file__).resolve().parents[1]


def command(*args):
    with (
        patch("socket.socket", side_effect=AssertionError),
        patch("subprocess.Popen", side_effect=AssertionError),
    ):
        return cli.dispatch(cli.parser().parse_args(list(args)))


@pytest.mark.parametrize(
    "term,ids",
    [
        ("36002", ["36002"]),
        ("36001", ["36001"]),
        ("3600", []),
        ("NOT-A-REAL-AGENT", []),
    ],
)
def test_filter(term, ids):
    args = [
        "find",
        "--snapshot",
        str(ROOT / "examples/TEST-snapshot.json"),
        "--archive",
        str(ROOT / "examples/TEST-archive"),
    ]
    all_rows = command(*args)
    assert len(all_rows["profiles"]) == 2
    offline = command(*args, "--text", term)
    assert [row["agentId"] for row in offline["profiles"]] == ids
    assert cli.filtered(all_rows, term)["profiles"] == offline["profiles"]
    assert offline["verifiedNetwork"] is False


@pytest.mark.parametrize(
    "fields",
    [
        {"version": 36, "protocol": 33},
        {"version": 33},
        {"protocol": False},
        {"protocol": 36.0},
        {"chainId": 8453},
    ],
)
def test_closed_routes(fields):
    with pytest.raises(ValueError):
        check_version(fields)


def test_fixed_status_only(tmp_path):
    c = tmp_path / "trace.json"
    c.write_text(
        json.dumps({"chainId": 84532, "version": 36, "rpc": "https://sepolia.base.org"})
    )

    class View:
        chain = 84532
        proxy = "TEST-proxy"
        core = "TEST-core"
        tag = "0x12"
        hash = "0x" + "12" * 32

        def fee(self, i):
            return ("TEST", 10, 2)

        def check(self):
            pass

    with (
        patch.object(cli, "rpc", return_value=None),
        patch.object(cli, "route", return_value=View()) as route,
    ):
        status = command("--config", str(c), "status", "--block", "18")
        assert status["blockNumber"] == 18 and route.call_args.args[-1] == "0x12"
        assert not status["publicExecution"]
    with pytest.raises(SystemExit):
        cli.parser().parse_args(["execute", "TEST", "--approval", "x", "--block", "18"])
    with pytest.raises(ValueError):
        command("--config", str(c), "execute", "TEST", "--approval", "x")


def test_public_preview_no_journal(tmp_path):
    from io import BytesIO
    from types import SimpleNamespace

    c = tmp_path / "test.json"
    c.write_text(json.dumps({"chainId": 84532, "rpc": "https://sepolia.base.org"}))
    with (
        patch.object(cli, "rpc", return_value=None),
        patch.object(cli, "prepare", return_value={"preview": {"calls": []}}) as plan,
        patch.object(cli, "database", side_effect=AssertionError),
        patch.object(sys, "stdin", SimpleNamespace(buffer=BytesIO(b"{}"))),
    ):
        result = command("--config", str(c), "plan", "pay")
        assert (
            not result["authorized"]
            and not result["executable"]
            and plan.call_args.kwargs["dry"]
        )
        assert not result.get("planRef")


def test_contract_in_wheel():
    import importlib.resources

    package = importlib.resources.files("ravenport")
    assert json.loads(package.joinpath("contract.json").read_bytes()) == contract()
    assert package.joinpath("SKILL.md").read_bytes() == (ROOT / "SKILL.md").read_bytes()
