"""Pure preflight for one previously reviewed transaction. No provider, signer or dispatcher.

The caller must rebuild the plan at the current block, verify authority and balances,
compare independent public observations and reserve the intent/nonce before use.
A successful comparison never establishes that any of those checks happened.
"""

import re
from types import SimpleNamespace
from . import wallet
from .common import (
    ENDPOINTS,
    canonical,
    check_version,
    digest,
    ident,
    now,
    scope,
    strict,
)
from .market import listings, notes
from .market.listings import address, hexdata, uint
from .port import ZERO, listing_ref, quote, raw
from .port.issue36 import protocol as model
from .port.issue36.listing import _signed_terms
from .port.issue36.planner import allocation, forfeiture, exposure
from .profiles import RELEASE_CANDIDATE

_STEP = wallet._REQUIRED | set(
    "actor payer broadcaster requestId expiresAt gasCostLimitWei authorizationTarget authorizationNonce".split()
)


def _check(ok):
    if not ok:
        raise ValueError("Plan and approved business terms differ")


def _same(a, b):
    _check(canonical(a) == canonical(b))


def _profile(c):
    check_version(c)
    chain = uint(c["chainId"])
    _check(c.get("offlineRecords", False) is False and c.get("memory", False) is False)
    if chain == 31337:
        m = re.fullmatch(r"http://127\.0\.0\.1:([1-9][0-9]{3,4})", c["rpc"])
        _check(m and 1024 <= int(m[1]) <= 65535 and c["local"] is True)
        _check(re.fullmatch(r"TEST-[A-Za-z0-9_-]{1,64}", c["walletName"]))
    else:
        from .execution import validate_route

        validate_route(c)
        ident(c["walletName"])
        _check(
            all(
                c.get(k, False) is False
                for k in ("local", "testFixture", "softwareOnly")
            )
        )
    uint(c["index"], 31)
    _check(
        c["providerSha256"] == RELEASE_CANDIDATE and c["walletProfile"] == "ows-pipe"
    )
    _check(len({address(c[k]) for k in ("wallet", "proxy", "nesp")}) == 3)
    return (
        chain == 31337
        and c.get("testFixture") is True
        and c.get("softwareOnly") is True
    )


def fee_bounds(chain, intent, l2):
    """Price the complete fee ceiling once, independently of principal and exit costs."""
    uint(l2)
    cap = uint(intent["maxFeeWei"])
    if chain == 31337:
        _check(not {"l1MaxWei", "operatorMaxWei"} & intent.keys() and l2 <= cap)
        return None
    _check(chain in ENDPOINTS)
    l1, op = uint(intent.get("l1MaxWei")), uint(intent.get("operatorMaxWei"))
    total = uint(l2 + l1 + op)
    _check(l1 > 0 and total <= cap)
    return dict(l1MaxWei=l1, operatorMaxWei=op, totalMaxWei=total)


def _bounded(c, b):
    from .planning import ROUTE_FIELDS, POLICY, BUSINESS

    fixture = _profile(c)
    public = c["chainId"] in ENDPOINTS
    extra = {"feeBounds"} if public else set()
    _check(
        set(b)
        == set(
            "requestId expiresAt intent preview step scope action exitReserveWei".split()
        )
        | extra
    )
    _check(b["scope"] == scope(c))
    d, p, s = b["intent"], b["preview"], b["step"]
    _check(all(type(x) is dict for x in (d, p, s)) and set(s) == _STEP)
    strict(d)
    from .execution import business_roles

    business_roles(c, b["action"], d, p)
    _check(d.keys() <= ROUTE_FIELDS | POLICY | BUSINESS)
    for doc in (c, p):
        for key in ("version", "protocol"):
            if key in doc:
                _check(uint(doc[key]) == 36)
    if "buyerRegistry" in d:
        _check(d["buyerRegistry"] == c["registry"])
    for key in ROUTE_FIELDS:
        if key in d:
            _same(d[key], c[key])
        if key in p and key in c:
            _same(p[key], c[key])
    _check(ident(b["requestId"]) == d["requestId"] == s["requestId"])
    at = now()
    _check(
        at
        < uint(b["expiresAt"], 64)
        == uint(d["expiresAt"], 64)
        == s["expiresAt"]
        <= at + 3600
    )
    _check(
        p["version"] == 36
        and p["chainId"] == c["chainId"]
        and p["wallet"] == c["wallet"]
        and p["proxy"] == c["proxy"]
        and p["nesp"] == c["nesp"]
    )
    _check(p["authorized"] is False and p["broadcast"] is False)
    _check(not any(k in p for k in ("offlineRecord", "typedData", "localOnly")))
    _check(
        not set(p).intersection(
            {"privateKey", "signature", "authorizationList", "rawTransaction"}
        )
    )
    _check(re.fullmatch(r"0x(?:0|[1-9a-f][a-f0-9]*)", p["block"]))
    hexdata(p["blockHash"], 32)
    uint(p["observedAt"], 64)
    _check(b["action"] == p["action"] == s["action"] and s["broadcaster"] == "ows")
    _check(s["actor"] == s["payer"] == s["sender"] == c["wallet"])
    args = wallet._step(c, s)
    _check(s["gasLimit"] <= 5_000_000 and s["maxPriorityFeePerGas"] > 0)
    _check(
        s["gasCostLimitWei"]
        == s["gasLimit"] * s["maxFeePerGas"]
        <= uint(d["maxFeeWei"])
    )
    _same(b.get("feeBounds"), fee_bounds(c["chainId"], d, s["gasCostLimitWei"]))
    _check(uint(b["exitReserveWei"]) == uint(d["exitReserveWei"]) > 0)
    if "note" in d:
        _check(type(d["note"]) is dict)
    for k in ("gasLimit", "maxFeePerGas", "maxPriorityFeePerGas"):
        if k in c:
            _check(uint(c[k]) == s[k])
    _same(p["calls"], [dict(to=s["to"], data=s["data"], value=hex(s["valueWei"]))])
    _check(p.get("authorizationTarget") == s["authorizationTarget"])
    return fixture, args


def _selection(c, d, action, o):
    if (
        action not in {"create", "approve", "fund", "assign"}
        or action == "assign"
        and d["contractor"] == ZERO
    ):
        return
    ident(d["agreement"])
    bid = uint(d["buyerId"])
    if action in ("create", "approve"):
        _check(d.get("contractor", ZERO) == ZERO and uint(d.get("policy", 1)) == 1)
        _check(not {"expectedTermsHash", "expectedRevision"} & d.keys())
    if action == "fund":
        _check(o["client"] == c["wallet"])
    if d["mode"] == "bounty" and action != "assign":
        _check(
            d["prefundConsent"] is True
            and uint(d["listingKind"]) == 1
            and type(d["exitTerms"]) is str
            and d["exitTerms"].strip()
            and not d.get("sellerProof")
            and not d.get("sellerOwner")
            and d.get("sellerId") is None
        )
        _check(action != "fund" or o["contractor"] == ZERO)
        return
    _check(d["mode"] in ("selected", "bounty"))
    proof = d["sellerProof"]
    _same(proof, c["trustedSeller"])
    _check(
        uint(proof["checkedAt"])
        <= now()
        < uint(proof["validUntil"])
        <= proof["checkedAt"] + 600
    )
    _check(all(proof["capabilities"][k] is True for k in ("send", "delegate", "clear")))
    _check(
        all(
            proof[k] == c[k]
            for k in ("chainId", "registry", "proxy", "nesp", "delegate")
        )
    )
    _check(address(proof["wallet"]) == address(d["sellerOwner"]) != c["wallet"])
    _check(uint(proof["agentId"]) == uint(d["sellerId"]) != bid)
    if action == "assign":
        _check(d["contractor"] == proof["wallet"])
    if action == "fund":
        _check(o["contractor"] in (ZERO, proof["wallet"]))


def _listing(c, d, p, fixture):
    if p["action"] not in (
        "create",
        "approve",
        "fund",
        "register",
        "assign",
        "accept",
        "approveBond",
    ):
        return
    if fixture and not {"listingText", "profileText"} & d.keys():
        return
    check = p["listingCheck"]
    _check(check["status"] == "verified" and check["registry"] == c["registry"])
    _check(check["block"] == p["block"] and check["blockHash"] == p["blockHash"])
    agent = uint(d["publisherId"])
    _check(uint(check["publisherId"]) == agent)
    kind, uri, h = listing_ref(d)
    _check(check["listingKind"] == kind and check["listingUri"] == uri)
    _check(
        check["listingHash"]
        == listings.digest(d["listingText"].encode())
        == "0x" + h.hex()
    )
    _check(check["profileHash"] == listings.digest(d["profileText"].encode()))
    _check(d.get("profileHash", check["profileHash"]) == check["profileHash"])
    _check(d.get("publisherOwner", check["owner"]) == address(check["owner"]))
    key = (f'eip155:{c["chainId"]}:{c["registry"]}', agent)
    profile = listings.registration(listings.parse(d["profileText"].encode()), key)
    _check(profile.get("active", True) is True)
    entries = [
        row
        for row in profile.get(listings.SIDES[kind], [])
        if row.get("name") == "Ravenport" and row.get("endpoint") == uri
    ]
    _check(
        entries
        and all(
            row.get("version") == "1"
            and row.get("contentHash") == check["listingHash"]
            and address(row["signer"]) == check["owner"]
            for row in entries
        )
    )
    doc = listings.listing(d["listingText"].encode(), key, kind)
    _check(doc.get("active", True) is True and uint(doc.get("remaining", 1)) > 0)
    if "expiresAt" in doc:
        _check(p["observedAt"] < uint(doc["expiresAt"]))
    context = SimpleNamespace(
        chain=c["chainId"], core=c["nesp"], p=dict(d, action=p["action"])
    )
    _same(check["signedTerms"], _signed_terms(context, doc, kind))
    _check(check["signedSellerWallet"] == (doc.get("contractor") if not kind else None))
    _check(
        check["advertisedAmount"] == doc.get("price")
        and check["priceMode"] == ("budget" if kind == 1 else listings.price_mode(doc))
    )
    if kind == 1:
        _check(agent == uint(d["buyerId"]))
        if p["action"] in ("create", "fund", "register", "approve", "assign"):
            _check(check["owner"] == c["wallet"])
    elif "sellerId" in d:
        _check(agent == uint(d["sellerId"]))
    if not kind and p["action"] in ("accept", "approveBond"):
        _check(agent == uint(d["agentId"]))
    if not kind and d.get("sellerOwner"):
        _check(check["owner"] == d["sellerOwner"])
    if "order" in p:
        _check(
            check["orderChecked"] is True
            and check["orderId"] == p["orderId"]
            and check["escrow"] == p["order"]["escrow"]
            and check["actualBond"] == p["order"]["bond"]
        )


def _order(c, d, p):
    o, offer = p["order"], p["proposal"]
    i = uint(d["orderId"])
    _check(i == uint(p["orderId"]) > 0 and set(o) == set(model.FIELDS.split()))
    _check(
        o["client"] != o["contractor"]
        and address(o["client"])
        and o["policy"] in (1, 2)
    )
    _check(
        o["recipient"] == c["recipient"]
        and o["bps"] == uint(c["bps"]) == 10 <= uint(c["maxBps"]) < 10000
    )
    phase, deadline = model.phase_at(o, p["observedAt"])
    _check(
        (p["phase"], p["deadline"]) == (phase, deadline) and type(p["paused"]) is bool
    )
    _check(p["revision"] == o["revision"] and p["consent"] == o["consent"])
    _check(uint(o["revision"]) > 0 and o["consent"] in (1, 3, 5, 7))
    _check(
        0 < o["dueSec"] <= o["maxDueSec"]
        and 0 < o["revSec"] <= o["maxRevSec"]
        and o["disSec"] > 0
        and 0 < o["choiceSec"] <= o["revSec"]
    )
    if phase in (1, 2, 3, 9, 10, 11, 12):
        _check(o["contractor"] != ZERO)
    observed = model.terms_hash(c["chainId"], c["nesp"], i, o, offer)
    if p["commitmentVerified"] is True:
        _check(p["termsHash"] == observed)
    else:
        _check(
            p["commitmentVerified"] is False
            and phase in (9, 10, 11, 12)
            and offer == model.empty_proposal()
            and p["termsHash"] != observed
        )
    if offer["maker"] != ZERO:
        _check(
            phase in (1, 2, 3)
            and offer["maker"] in (o["client"], o["contractor"])
            and uint(offer["x"]) <= o["escrow"]
            and uint(offer["y"]) <= o["bond"]
        )
    else:
        _same(offer, model.empty_proposal())
    for key, val in (
        ("expectedRevision", o["revision"]),
        ("policy", o["policy"]),
        ("expectedTermsHash", p["termsHash"]),
    ):
        if key in d:
            _same(d[key], val)
    for k, v in quote(o["escrow"], o["bps"]).items():
        _same(p[k], v)
    if p["action"] not in ("increasePrice", "increaseBond"):
        _same(
            p["exposure"],
            exposure(o, o["escrow"], o["bondRequired"] if phase == 0 else o["bond"]),
        )
    return o, i, phase


def _approval(p, asset, amount):
    _check(
        amount == uint(p["allowance"])
        and p["asset"] == p["calls"][0]["to"] == address(asset)
    )
    _check(not uint(p["previousAllowance"]) or not amount)
    return (p["nesp"], amount), 0


def _open(c, d, p, o, i):
    action, w = p["action"], c["wallet"]
    _check(
        o["state"] == 0
        and not any(o[k] for k in ("bond", "startTime", "readyAt", "disputeStart"))
    )
    _check(0 < uint(p["firstOrderId"]) <= i)
    kind, uri, h = ref = listing_ref(d)
    if action in ("register", "accept"):
        _check(raw(d.get("nonce", "0x" + "00" * 32), 32) == bytes(32))
    if action == "register":
        _check(
            w == o["client"]
            and uint(d["agentId"]) == p["agentId"]
            and p["registry"] == c["registry"]
        )
        _check(p["listingDigest"] == "0x" + model._reference(ref).hex())
        _check(
            p["listingKind"] == kind
            and p["listingUri"] == uri
            and p["listingHash"] == "0x" + h.hex()
        )
        _check(
            d.get("buyerRegistry", c["registry"]) == c["registry"]
            and d.get("buyerId", d["agentId"]) == d["agentId"]
        )
        return (c["nesp"], i, (c["registry"], d["agentId"], bytes(32), b""), ref), 0
    for k, v in dict(
        token=d["token"],
        bondToken=d["bondToken"],
        bondRequired=d["bondRequired"],
        policy=d["policy"],
        **model.windows(d),
    ).items():
        _same(o[k], v)
    if action == "assign":
        _check(
            w == o["client"]
            and o["escrow"] == uint(d["escrow"])
            and d["contractor"] == p["newContractor"] != w
        )
        return (i, d["contractor"]), 0
    _check(
        w == o["contractor"] == d.get("contractor", w) == d["sellerOwner"]
        and o["client"] == d["client"]
    )
    _check(
        uint(d["expectedE"]) == o["escrow"] >= uint(d["agreedPrice"])
        and p["net"] >= uint(d["minNet"])
    )
    aid, bid = uint(d["agentId"]), uint(d["buyerId"])
    _check(aid != bid and d.get("buyerRegistry", c["registry"]) == c["registry"])
    q, token = o["bondRequired"], o["bondToken"]
    _check(q == 0 or not p["paused"])
    if action == "approveBond":
        _check(q > 0)
        return _approval(p, token, q)
    _check(
        p["atomic"] is True
        and p["sellerOwner"] == w
        and p["registry"] == p["buyerRegistry"] == c["registry"]
    )
    _check(
        p["agentId"] == aid
        and p["buyerId"] == bid
        and p["agreedPrice"] == d["agreedPrice"]
        and p["expectedE"] == o["escrow"]
        and p["listingDigest"] == "0x" + model._reference(ref).hex()
    )
    commitment = model.commitment(p, o, c["registry"], bid, w)
    _check(p["commitment"] == "0x" + commitment.hex())
    args = (i, commitment, (c["registry"], aid, bytes(32), b""), ref)
    if "note" in d:
        _same(p["note"], d["note"])
        args += tuple(notes.fields(d["note"]))
    return args, q if token == ZERO else 0


def _expected(c, d, p, fixture):
    action, w, core = p["action"], c["wallet"], c["nesp"]
    _listing(c, d, p, fixture)
    if action in ("delegate", "clearDelegate"):
        setting = action == "delegate"
        expected = "0x" if setting else "0xef0100" + c["delegate"][2:]
        if not fixture or "previousCode" in p:
            _check(p["previousCode"] == expected)
        _check(p.get("orderId") == d.get("orderId"))
        if setting:
            if "executionProfile" in c:
                from .execution import requested_binding

                address(p["buyerOwnerAtPlan"])
                requested_binding(d, uint(p["buyerId"]), raw(p["listingDigest"], 32))
            _check(
                uint(d["orderId"]) > 0
                and uint(d["agentId"])
                == uint(p.get("agentId", d["agentId"] if fixture else None))
            )
            _check(
                w
                == d.get("contractor", w)
                == p.get("contractor", w if fixture else None)
            )
            hexdata(p["termsHash"], 32)
            for k, v in (
                ("expectedTermsHash", "termsHash"),
                ("expectedE", "escrow"),
                ("bondRequired", "bondRequired"),
            ):
                if k in d:
                    _same(d[k], p[v])
            uint(p["escrow"])
            uint(p["bondRequired"])
        return (), 0
    if action == "withdraw":
        _check(hexdata(d["token"], 20) == p["asset"] and uint(p["withdrawable"]) > 0)
        _check(uint(d.get("expectedCredit", p["withdrawable"])) == p["withdrawable"])
        return (p["asset"],), 0
    if action == "clearApproval":
        return _approval(p, d["token"], 0)
    if action == "registerIdentity":
        _check(d["publicConsent"] is True)
        return (listings.endpoint(d["agentURI"]),), 0
    if action in ("publish", "revoke"):
        _check(uint(d["agentId"]) == p["agentId"] and p["registry"] == c["registry"])
        if action == "revoke":
            _check(p["nonce"] == d["nonce"])
            return (c["registry"], d["agentId"], raw(d["nonce"], 32)), 0
        _check(d["publicConsent"] is True)
        if not fixture or "previousURI" in p:
            _check(p["previousURI"] == listings.endpoint(d["agentURI"]))
        key = (f'eip155:{c["chainId"]}:{c["registry"]}', d["agentId"])
        profile = d["profileText"].encode()
        listings.registration(listings.parse(profile), key)
        _check(p["contentHash"] == listings.digest(profile))
        note = tuple(notes.fields(d["note"])) if "note" in d else ()
        return (c["registry"], d["agentId"], raw(p["contentHash"], 32), *note), 0
    if action in ("create", "approve"):
        _selection(c, d, action, None)
        _check(
            p["paused"] is False and uint(c["bps"]) == 10 <= uint(c["maxBps"]) < 10000
        )
        amount = uint(d["amount"])
        if action == "approve":
            return _approval(p, d["token"], amount)
        o = model.initial({**d, "wallet": w, "recipient": c["recipient"]})
        _same(o, p["initial"])
        _check(
            p["recipient"] == c["recipient"]
            and p["bps"] == 10
            and uint(p["firstOrderId"]) > 0
        )
        _same(p["exposure"], exposure(o, amount, o["bondRequired"]))
        for k, v in quote(amount, 10).items():
            _same(p[k], v)
        terms = tuple(
            o[k]
            for k in "token contractor dueSec revSec disSec recipient bps bondToken bondRequired maxDueSec maxRevSec consent".split()
        )
        return ((terms, amount) if amount else (terms,)), (
            amount if o["token"] == ZERO else 0
        )

    o, i, phase = _order(c, d, p)
    _selection(c, d, action, o)
    if action in ("register", "assign", "accept", "approveBond"):
        return _open(c, d, p, o, i)
    if action == "recordEvidence":
        _check(w in (o["client"], o["contractor"]))
        _same(d["note"], p["note"])
        return (core, i, *notes.fields(d["note"])), 0
    if action == "fund":
        amount = uint(d["amount"])
        _check(
            phase == 0
            and not p["paused"]
            and amount == p["increment"] > 0
            and o["token"] == d["token"]
        )
        _same(p["after"], quote(o["escrow"] + amount, o["bps"]))
        return (i, amount), amount if d["token"] == ZERO else 0
    if action == "retryBurn":
        side = d["fromBond"]
        _check(
            type(side) is bool
            and side is p["fromBond"]
            and o["policy"] == 2
            and (phase == 5 or (phase == 8 and side))
        )
        leg = p["burn"]["bond" if side else "price"]
        _check(
            p["burn"]["sink"] == model.BURN_SINK
            and leg["fromBond"] is side
            and p["asset"]
            == d["asset"]
            == leg["asset"]
            == o["bondToken" if side else "token"]
            and uint(d["expectedPending"]) == p["expectedPending"] == leg["pending"] > 0
            and uint(leg["sent"]) == 0
        )
        return (i, d["asset"], side), 0

    _check(action in model.candidates(o, w, phase, p["proposal"], p["paused"]))
    e, q = o["escrow"], o["bond"]
    if action in model.TIMEOUTS.values() or action in ("markReady", "raiseDispute"):
        if action in model.TIMEOUTS.values():
            _same(
                p["allocation"],
                (
                    allocation(o, e, 0)
                    if action == "timeoutSettle"
                    else forfeiture(o, action == "timeoutForfeit")
                ),
            )
        return (i,), 0
    if action == "setBurn":
        _check(p["newPolicy"] == 2 and p["sink"] == model.BURN_SINK)
        return (i, raw(d["expectedTermsHash"], 32)), 0
    if action == "cancel":
        _check(uint(d["expectedE"]) == e == p["refund"])
        return (i, raw(p["termsHash"], 32)), 0
    if action in ("pay", "lateRefund"):
        _check(uint(d["expectedE"]) == e)
        if action == "pay":
            _check(uint(d["expectedPhase"]) == phase)
            _same(p["allocation"], allocation(o, e, 0))
            return (i, phase, e), 0
        _same(p["allocation"], forfeiture(o, False))
        return (i, e), 0
    if action in ("extendDue", "extendReview"):
        key, cap, bit = (
            ("dueSec", "maxDueSec", 2)
            if action == "extendDue"
            else ("revSec", "maxRevSec", 4)
        )
        _check(
            o["consent"] & bit
            and o[key] < uint(d["seconds"], 48) == p["seconds"] <= o[cap]
        )
        return (i, d["seconds"]), 0
    if action in ("propose", "acceptProposal", "withdrawProposal"):
        x, y = uint(d["x"]), uint(d["y"])
        _check((x, y) == (p["x"], p["y"]))
        _same(p["allocation"], allocation(o, x, y))
        args = (i, raw(d["expectedTermsHash"], 32))
        if action == "propose":
            return (*args, x, y), 0
        _check((x, y) == (p["proposal"]["x"], p["proposal"]["y"]))
        return args, 0

    side = action in ("increaseBond", "releaseBond")
    key = "bondToken" if side else "token"
    before = q if side else e
    amount = uint(
        d["releaseAmount"]
        if action == "releaseBond" and "releaseAmount" in d
        else d["amount"]
    )
    _check(
        uint(d["expectedQ" if side else "expectedE"]) == before
        and p["asset"] == d[key] == o[key]
    )
    _check(amount == p["amount"] > 0)
    if action in ("increasePrice", "increaseBond"):
        expected = model.exposure_hash(c["chainId"], core, i, o, phase, side)
        _check(
            d.get("expectedExposureHash", expected) == p["exposureHash"] == expected
            and uint(d["consent"]) == o["consent"]
            and p["increment"] == amount
        )
        _same(
            p["exposure"],
            exposure(o, e if side else e + amount, q + amount if side else q),
        )
        return (i, raw(expected, 32), amount), amount if o[key] == ZERO else 0
    _check(
        action in ("releaseBond", "returnPrice")
        and amount <= before
        and before - amount == p["remaining"]
    )
    if side:
        _check(p["releaseAmount"] == amount and p["remainingBond"] == before - amount)
    else:
        _same(p["after"], quote(before - amount, o["bps"]))
    return (i, before, amount), 0


def review_plan(config, body):
    """Compare intent, preview and exact step before exposing a plan for approval."""
    try:
        fixture, decoded = _bounded(config, body)
        d, p = body["intent"], body["preview"]
        if "note" in d:
            _check(p["action"] in ("accept", "publish", "recordEvidence"))
            notes.check_route(config["chainId"], config["proxy"], config)
        args, value = _expected(config, d, p, fixture)
        _check(decoded == args and body["step"]["valueWei"] == value)
    except Exception:
        raise ValueError(
            "Release check failed. Review the original intent and current route."
        ) from None


def validate(config, body, permit):
    """Review the original approved plan. A match grants no authority."""
    try:
        _check(
            set(permit) == {"planRef", "approved", "expiresAt"}
            and permit["approved"] is True
        )
        _check(now() < uint(permit["expiresAt"], 64) <= uint(body["expiresAt"], 64))
        _check(digest(body) == permit["planRef"])
        review_plan(config, body)
        _check(now() < permit["expiresAt"] and digest(body) == permit["planRef"])
    except Exception:
        raise ValueError(
            "Release check failed. Review the original plan and approval."
        ) from None
