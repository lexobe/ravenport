"""TEST software-only plans from static readers. No wallet, provider or dispatch."""

import json
import pytest

from ravenport import planning, release_guard, profiles, wallet
from ravenport.common import ENDPOINTS, digest, now
from ravenport.market.listings import REGISTRATION
from .test_preview import B, S, N, REG, BASE, ZERO, CODE, Reader, model, enc, sel, addr


class SessionStub:
    def __init__(self, **caps):
        self.result = {"send": True, "delegate": True, "clear": True, **caps}
        self.calls = 0

    def inspect(self, c):
        self.calls += 1
        return self.result.copy()


class Static(Reader):
    def __init__(self, chain):
        super().__init__()
        self.chain = chain
        self.pending = 3
        self.codes[S] = "0x"
        self.fields["tokenURI(uint256)"] = enc("string", "urn:example:TEST-publication")

    def __call__(self, method, *args):
        if method == "eth_chainId":
            return hex(self.chain)
        if method == "eth_getTransactionCount":
            return hex(self.pending if args[1] == "pending" else 3)
        if method == "eth_call" and args[0]["data"][:10] == sel("termsHash(uint256)"):
            return model.terms_hash(self.chain, N, 1, self.order, self.offer)
        if method == "eth_call" and args[0]["data"][:10] == sel("ownerOf(uint256)"):
            return enc("address", B if int(args[0]["data"][10:], 16) == 7 else S)
        return super().__call__(method, *args)


def context(chain):
    c = {k: v for k, v in BASE.items() if k in planning.ROUTE_FIELDS}
    c.update(
        wallet=S,
        walletName="TEST-pa",
        walletProfile="ows-pipe",
        providerSha256=profiles.RELEASE_CANDIDATE,
        index=0,
        executor=addr(151),
        gasLimit=80000,
        maxFeePerGas=10,
        maxPriorityFeePerGas=1,
        chainId=chain,
    )
    d = dict(
        requestId="TEST-approval",
        expiresAt=now() + 90,
        maxFeeWei=800000,
        exitReserveWei=500,
    )
    if chain == 31337:
        c.update(
            local=True,
            testFixture=True,
            softwareOnly=True,
            rpc="http://127.0.0.1:34100",
        )
    else:
        c.update(
            network="base-mainnet" if chain == 8453 else "base-sepolia",
            rpc=ENDPOINTS[chain][0],
            secondaryRpc=ENDPOINTS[chain][1],
        )
        if chain == 84532:
            from ravenport.execution import PROFILE, PAIR

            c.update(
                executionProfile=PROFILE, version=36, protocol=36, secondaryRpc=PAIR[1]
            )
        d.update(l1MaxWei=300, operatorMaxWei=4, maxFeeWei=800304)
    return c, d, Static(chain)


def review(c, b):
    release_guard.validate(
        c, b, dict(planRef=digest(b), approved=True, expiresAt=b["expiresAt"] - 1)
    )


@pytest.fixture(autouse=True)
def mock_files_only(monkeypatch):
    monkeypatch.setattr(model, "CORE", CODE)


@pytest.mark.parametrize("chain", [31337, 84532, 8453])
@pytest.mark.parametrize("index", [0, 5, 2**31 - 1])
def test_closed_fee_envelope(chain, index):
    c, d, r = context(chain)
    c.update(index=index)
    d.update(token=ZERO, expectedCredit=15)
    r.balance = d["maxFeeWei"] + d["exitReserveWei"]
    session = SessionStub()
    with pytest.raises(ValueError):
        planning.prepare(c, r, "withdraw", d)
    out = planning.prepare(c, r, "withdraw", d, dry=True, session=session)
    assert not out["executable"] and not session.calls
    b = planning.prepare(c, r, "withdraw", d, session=session)
    assert (
        session.calls == 1
        and b["step"]["chainId"] == chain
        and b["step"]["gasCostLimitWei"] == 800000
    )
    if chain == 31337:
        assert "feeBounds" not in b
    else:
        assert b["feeBounds"] == dict(
            l1MaxWei=300, operatorMaxWei=4, totalMaxWei=800304
        )
    review(c, b)
    r.balance -= 1
    with pytest.raises(ValueError):
        planning.prepare(c, r, "withdraw", d, session=session)
    r.balance += 1
    r.pending += 1
    with pytest.raises(ValueError):
        planning.prepare(c, r, "withdraw", d, session=session)


@pytest.mark.parametrize("index", [-1, True, 2**31])
def test_invalid_index_before_inspection(index):
    c, d, r = context(84532)
    c["index"] = index
    session = SessionStub()
    with pytest.raises(ValueError):
        planning.prepare(c, r, "withdraw", dict(d, token=ZERO), session=session)
    assert session.calls == 0


@pytest.mark.parametrize("chain", [31337, 84532, 8453])
@pytest.mark.parametrize("clearing", [False, True])
def test_delegation_binding(chain, clearing):
    c, d, r = context(chain)
    action = "clearDelegate" if clearing else "delegate"
    d.update(orderId=1, agentId=22)
    marker = "0xef0100" + c["delegate"][2:]
    if clearing:
        r.codes[S] = marker
    b = planning.prepare(c, r, action, d, session=SessionStub())
    assert b["step"]["authorizationNonce"] == 4 and b["step"]["nonce"] == 3
    assert b["preview"]["previousCode"] == r.codes[S]
    if not clearing:
        assert b["preview"]["agentId"] == 22 and b["preview"]["contractor"] == S
    review(c, b)
    r.codes[S] = "0x12"
    with pytest.raises(ValueError):
        planning.prepare(c, r, action, d, session=SessionStub())


@pytest.mark.parametrize("chain", [84532, 8453])
def test_incompatible_or_unfunded_session(chain):
    c, d, r = context(chain)
    d.update(orderId=1, agentId=22)
    for flag in ("send", "clear", "delegate"):
        with pytest.raises(ValueError):
            planning.prepare(c, r, "delegate", d, session=SessionStub(**{flag: False}))
    for missing in ("l1MaxWei", "operatorMaxWei"):
        form = d.copy()
        del form[missing]
        with pytest.raises(ValueError):
            planning.prepare(c, r, "delegate", form, session=SessionStub())
    for caps in (
        dict(l1MaxWei=0),
        dict(maxFeeWei=800303),
        dict(operatorMaxWei=True),
        dict(exitReserveWei=0),
    ):
        with pytest.raises(ValueError):
            planning.prepare(c, r, "delegate", dict(d, **caps), session=SessionStub())


@pytest.mark.parametrize("chain", [31337, 84532, 8453])
def test_publication_session(chain):
    c, d, r = context(chain)
    profile = dict(
        type=REGISTRATION,
        name="TEST",
        description="TEST metadata only",
        registrations=[dict(agentRegistry=f"eip155:{chain}:{REG}", agentId=22)],
    )
    d.update(
        publicConsent=True,
        profileText=json.dumps(profile),
        agentId=22,
        agentURI="urn:example:TEST-publication",
    )
    b = planning.prepare(c, r, "publish", d, session=SessionStub())
    assert b["preview"]["previousURI"] == d["agentURI"]
    review(c, b)
    for update in (dict(publicConsent=False), dict(agentURI="urn:example:TEST-other")):
        with pytest.raises(ValueError):
            planning.prepare(c, r, "publish", dict(d, **update), session=SessionStub())


def test_probe_is_not_inspection():
    c, d, r = context(31337)
    c.update(providerSha256=wallet._CLI)
    session = SessionStub()
    with pytest.raises(ValueError):
        planning.prepare(c, r, "withdraw", dict(d, token=ZERO), session=session)
    assert session.calls == 0


def test_capability_requires_explicit_session():
    c, _, r = context(84532)
    assert not any(planning.capability(c, r, 22)["capabilities"].values())
    session = SessionStub()
    result = planning.capability(c, r, 22, session=session)
    assert all(result["capabilities"].values()) and result["authority"] is False
    with pytest.raises(ValueError):
        planning.capability(c, r, 7, session=session)
    assert session.calls == 1


def test_funding_matches_originals_and_balance():
    from .test_listing import offer

    c, d, r = context(31337)
    c.update(wallet=B)
    r.order.update(contractor=ZERO)
    reader, shared, profile, doc = offer(r, kind=1, price="150250")
    r.fields["registration(address,uint256)"] = enc(
        "bytes32 address bool uint256",
        model._reference(
            (1, shared["listingUri"], bytes.fromhex(shared["listingHash"][2:]))
        ),
        REG,
        False,
        7,
    )
    d.update({k: v for k, v in shared.items() if k not in planning.ROUTE_FIELDS})
    d.update(
        profileText=profile.decode(),
        listingText=doc.decode(),
        agreement="TEST-bounty",
        mode="bounty",
        prefundConsent=True,
        exitTerms="TEST cancel if unassigned",
        amount=250,
        contractor=ZERO,
        orderId=1,
    )
    d.pop("sellerOwner")
    r.balance = d["amount"] + d["exitReserveWei"] + d["maxFeeWei"]
    session = SessionStub()
    b = planning.prepare(c, reader, "fund", d, session=session)
    review(c, b)
    assert (
        b["preview"]["listingCheck"]["status"] == "verified"
        and b["step"]["valueWei"] == 250
    )
    r.balance -= 1
    prior = session.calls
    with pytest.raises(ValueError, match="balance"):
        planning.prepare(c, reader, "fund", d, session=session)
    assert session.calls == prior
    r.balance += 1
    with pytest.raises(ValueError):
        planning.prepare(
            c,
            reader,
            "fund",
            dict(d, listingText=d["listingText"] + " "),
            session=session,
        )


def test_mainnet_is_configured_not_self_declared():
    c, d, r = context(8453)
    d.update(chainId=8453, token=ZERO)
    session = SessionStub()
    b = planning.prepare(c, r, "withdraw", d, session=session)
    assert b["step"]["chainId"] == 8453
    review(c, b)
    for change in (
        dict(network="base-mainnet"),
        dict(network="base-sepolia"),
        dict(chainId=84532),
    ):
        with pytest.raises(ValueError):
            planning.prepare(c, r, "withdraw", dict(d, **change), session=session)
    del c["network"]
    with pytest.raises(ValueError):
        planning.prepare(c, r, "withdraw", d, session=session)
    assert session.calls == 1
