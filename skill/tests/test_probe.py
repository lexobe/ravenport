"""Offline tests. No actual executable is launched."""

import os
from pathlib import Path
from types import SimpleNamespace
import pytest
from ravenport import cli, probe


@pytest.mark.parametrize(
    "fingerprint, pipe", [(probe.OFFICIAL, False), (probe._CLI, True)]
)
def test_help_only(monkeypatch, tmp_path, fingerprint, pipe):
    reads = []
    banner = "ows 1.4.6"
    monkeypatch.setenv("OWS_WALLET", "TEST-not-forwarded")
    monkeypatch.setenv("TEST_SENTINEL", "TEST-not-forwarded")
    monkeypatch.setattr(probe, "_identity", lambda _: (1, 2, 3, 4, fingerprint))

    def run(command, **kwargs):
        env = kwargs["env"]
        assert "OWS_WALLET" not in env and "TEST_SENTINEL" not in env
        home = Path(env["HOME"])
        assert home != Path.home() and home.is_dir() and not list(home.iterdir())
        assert (
            not kwargs["shell"]
            and kwargs["cwd"] == str(home)
            and kwargs["stdin"] == probe.subprocess.DEVNULL
        )
        args = tuple(command[1:])
        assert args in (probe.VERSION, probe.HELP, probe.SEND, probe.AUTH, probe.TX)
        reads.append((home, args))
        texts = {
            probe.VERSION: banner,
            probe.HELP: "authorization  sign" if pipe else "tx  sign",
            probe.AUTH: "--chain --wallet --nonce --address",
            probe.TX: "--tx <TX> piped hex" if pipe else "",
            probe.SEND: "--tx <TX> piped hex" if pipe else "",
        }
        return SimpleNamespace(stdout=texts[args].encode(), returncode=0)

    monkeypatch.setattr(probe.subprocess, "run", run)
    x = probe.probe(str(tmp_path / "TEST-ows"))
    assert len(reads) == (5 if pipe else 4) and all(not d.exists() for d, _ in reads)
    assert x["helpAdvertisesAuthorization"] == pipe and x["pipe"] == pipe
    assert x["helpOnly"] and not any(
        x[k]
        for k in [
            "signingEnabled",
            "walletScanned",
            "transactionTested",
            "accountVerified",
        ]
    )


def test_unknown_path_and_injection(monkeypatch, tmp_path):
    def fail(*a, **kw):
        pytest.fail("A process was started")

    monkeypatch.setattr(probe.subprocess, "run", fail)
    for path in ["ows", str(Path(os.path.realpath(os.sys.executable)))]:
        with pytest.raises(ValueError):
            probe.probe(path)
    config = tmp_path / "TEST.json"
    config.write_text('{"probeOws":"TEST-no"}')
    with pytest.raises(ValueError):
        cli.dispatch(cli.parser().parse_args(["--config", str(config), "status"]))
    with pytest.raises(ValueError):
        cli.dispatch(
            cli.parser().parse_args(
                ["--config", str(config), "status", "--probe-ows", "TEST-no"]
            )
        )


def test_changed_binary_and_bad_output(monkeypatch):
    monkeypatch.setattr(probe, "_identity", lambda _: (1, 2, 3, 4, probe._CLI))
    monkeypatch.setattr(
        probe.subprocess,
        "run",
        lambda *a, **kw: SimpleNamespace(
            stdout=b"not an expected version", returncode=0
        ),
    )
    with pytest.raises(ValueError):
        probe.probe("TEST")
    hits = iter([1, 2])
    monkeypatch.setattr(probe, "_identity", lambda _: (1, 2, 3, next(hits), probe._CLI))
    with pytest.raises(ValueError):
        probe.probe("TEST")
