"""All provider profiles are informational. No wallet or node may be invoked."""

from unittest.mock import patch
import pytest
from ravenport import wallet
from ravenport.profiles import describe, OFFICIAL


@pytest.mark.parametrize(
    "choice,auth",
    [
        ("none", False),
        ("basic", False),
        ("unknown", False),
        ("ows-1.4.6", False),
        ("ows-pipe", True),
    ],
)
def test_no_monetary_authority(choice, auth):
    with (
        patch("subprocess.Popen", side_effect=AssertionError),
        patch("socket.socket", side_effect=AssertionError),
    ):
        c = dict(walletProfile=choice, local=True, chainId=31337)
        report = describe(c)
        assert report["authorization7702"] == auth
        assert not report["publicExecution"] and not report["accountVerified"]
        assert not any(wallet.capabilities(c).values())
        with pytest.raises(ValueError):
            wallet.submit(c, {})


def test_fingerprint_and_claim_are_separate():
    assert describe(dict(providerSha256=OFFICIAL))["profile"] == "ows-1.4.6"
    with pytest.raises(ValueError):
        describe(dict(providerSha256=OFFICIAL), "ows-pipe")
    assert describe(dict(providerSha256="0" * 64))["profile"] == "unknown"


@pytest.mark.parametrize("chain", [31337, 84532, 8453])
def test_step_chain_scope_has_no_dispatch(chain):
    c = dict(
        wallet="0x" + "01" * 20,
        chainId=chain,
        local=chain == 31337,
        delegate="0x" + "02" * 20,
        executor="0x" + "03" * 20,
    )
    s = dict(
        action="delegate",
        sender=c["wallet"],
        chainId=chain,
        to=c["executor"],
        nonce=0,
        gasLimit=80000,
        valueWei=0,
        maxFeePerGas=10,
        maxPriorityFeePerGas=1,
        data="0x",
        authorizationTarget=c["delegate"],
        authorizationNonce=1,
    )
    assert wallet._step(c, s) == ()
    for other in (1, True, 31337, 84532, 8453):
        if other != chain:
            with pytest.raises(ValueError):
                wallet._step(c, dict(s, chainId=other))
    if chain != 31337:
        for key in ("local", "testFixture", "memory", "softwareOnly", "offlineRecords"):
            with pytest.raises(ValueError):
                wallet._step(dict(c, **{key: True}), s)
    assert not any(wallet.capabilities(c).values())
    with pytest.raises(ValueError):
        wallet.submit(c, s)
