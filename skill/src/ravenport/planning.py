"""Build business calls from a trusted route. No transaction bytes from the caller."""

from eth_abi import decode
from ravenport.market import listings
from ravenport.market.listings import address, require, hexdata, uint
from ravenport.port import call, raw, ZERO
from ravenport.port.issue36 import plan as preview, verify_listing
from ravenport.port.issue36.protocol import Snapshot
from . import wallet, release_guard
from .common import (
    ENDPOINTS,
    check_version,
    canonical,
    ident,
    now,
    route,
    scope,
    strict,
)
from .contract import ACTIONS, OFFCHAIN, READ

ROUTE_FIELDS = set(
    (
        "chainId wallet proxy nesp implementation fromBlock runtimeKeccak256 registry registryHash "
        "registryImplementation registryImplementationHash delegate delegateHash validator validatorHash "
        "recipient bps maxBps noteImplementations"
    ).split()
)
POLICY = set(
    (
        "requestId expiresAt maxFeeWei l1MaxWei operatorMaxWei exitReserveWei sellerProof buyerId sellerId mode agreement "
        "prefundConsent exitTerms publicConsent profileText listingText evidenceDigest decision agentURI"
    ).split()
)
BUSINESS = set(
    (
        "amount token bondToken bondRequired policy dueSec maxDueSec revSec maxRevSec disSec consent "
        "agentId buyerRegistry listingKind listingUri listingHash sellerOwner expectedE escrow agreedPrice minNet "
        "contractor client orderId expectedPhase expectedQ expectedPending asset fromBond note expectedTermsHash "
        "expectedRevision expectedExposureHash releaseAmount x y seconds expectedCredit nonce gift "
        "publisherId publisherOwner publisherRegistry profileHash quantity"
    ).split()
)


def actor(c):
    return {k: c[k] for k in ROUTE_FIELDS if k in c}


def owner(s, i):
    return s.view(s.registry(), "ownerOf", ["uint256"], [uint(i)], "address")[0]


def _capabilities(c, session):
    if session is None:
        return wallet.capabilities(c)
    release_guard._profile(c)
    caps = session.inspect(c)
    require(
        type(caps) is dict
        and all(type(caps.get(k)) is bool for k in ("send", "delegate", "clear")),
        "Invalid wallet inspection result",
    )
    return {key: caps[key] for key in ("send", "delegate", "clear")}


def _require_capability(c, session, action):
    caps = _capabilities(c, session)
    require(
        caps["send"]
        and (
            action not in ("delegate", "accept", "clearDelegate")
            or (caps["delegate"] and caps["clear"])
        ),
        "Incompatible wallet: required action is unavailable",
    )


def capability(c, r, agent, *, session=None):
    s = route(c, r)
    who = owner(s, agent)
    if c.get("wallet") is not None:
        require(who == address(c["wallet"]), "Agent is not owned by this account")
    caps = _capabilities(c, session)
    if caps["delegate"]:
        s.pin(c["delegate"], c["delegateHash"])
    s.check()
    checked = now()
    return dict(
        chainId=s.chain,
        wallet=who,
        registry=c["registry"],
        agentId=agent,
        proxy=c["proxy"],
        nesp=c["nesp"],
        delegate=c.get("delegate"),
        checkedAt=checked,
        validUntil=checked + 600,
        capabilities=caps,
        authority=False,
    )


def eligibility(c, s, p):
    action = p["action"]
    if action not in ("create", "approve", "fund", "assign"):
        return
    if action == "approve" and not uint(p["amount"]):
        return
    if action == "assign" and p["contractor"] == ZERO:
        return
    require(
        ident(p["agreement"]) and owner(s, p["buyerId"]) == s.wallet,
        "Buyer identity mismatch",
    )
    require(p.get("mode") in ("selected", "bounty"), "Explicit selection mode required")
    if action in ("create", "approve"):
        require(
            p.get("contractor", ZERO) == ZERO,
            "Register before assigning any contractor",
        )
    if action == "fund":
        order = s.order(p["orderId"])[0]
        require(order["client"] == s.wallet, "Third-party gifts are not enabled")
    if p["mode"] == "bounty" and action != "assign":
        require(
            p.get("listingKind") == 1
            and p.get("prefundConsent") is True
            and isinstance(p.get("exitTerms"), str)
            and p["exitTerms"].strip(),
            "Explicit bounty prefunding and exit terms required",
        )
        require(
            not p.get("sellerOwner")
            and not p.get("sellerProof")
            and p.get("sellerId") is None,
            "A presale bounty has no selected seller",
        )
        if action == "fund":
            require(order["contractor"] == ZERO, "Already assigned: recheck the seller")
        return
    proof = p.get("sellerProof")
    require(
        isinstance(proof, dict)
        and canonical(proof) == canonical(c.get("trustedSeller")),
        "Pin an independently received seller capability before funding or assignment",
    )
    seller = address(p["sellerOwner"])
    if p.get("listingKind") == 0 and "publisherId" in p:
        require(
            uint(p["publisherId"]) == p["sellerId"],
            "Signed service author differs from seller",
        )
    require(
        uint(proof["checkedAt"])
        <= now()
        < uint(proof["validUntil"])
        <= proof["checkedAt"] + 600,
        "Expired seller checks",
    )
    require(
        all(
            proof["capabilities"].get(key) is True
            for key in ("send", "delegate", "clear")
        ),
        "The seller cannot delegate, accept and clear",
    )
    require(
        proof["wallet"] == seller == owner(s, p["sellerId"])
        and seller != s.wallet
        and uint(proof["agentId"]) == p["sellerId"] != p["buyerId"]
        and all(
            proof[k] == c[k]
            for k in ("chainId", "registry", "proxy", "nesp", "delegate")
        ),
        "Wrong seller or route",
    )
    s.pin(c["delegate"], c["delegateHash"])
    require(
        s.r("eth_getCode", seller, s.tag) == "0x",
        "Seller has existing code or an unresolved delegation",
    )
    if action == "assign":
        require(
            p["contractor"] == seller, "Assignment would change the approved seller"
        )
    if action == "fund":
        require(order["contractor"] in (ZERO, seller), "Other seller already assigned")


def auxiliary(c, s, p):
    action = p["action"]
    w = s.wallet
    base = dict(
        action=action,
        wallet=w,
        chainId=s.chain,
        version=36,
        block=s.tag,
        blockHash=s.hash,
        proxy=s.proxy,
        nesp=s.core,
        observedAt=s.now,
        calls=[],
        authorized=False,
        broadcast=False,
    )
    if action in OFFCHAIN:
        o, phase, _ = s.order(uint(p["orderId"]))
        require(
            phase in (1, 2, 3)
            and w == o["contractor" if action == "deliver" else "client"],
            "Wrong work role or phase",
        )
        base.update(
            orderId=p["orderId"],
            termsHash=s.observed_hash,
            evidenceDigest=hexdata(p["evidenceDigest"], 32),
        )
        if action == "review":
            require(
                p["decision"] in ("approve", "reject", "revise"),
                "Explicit review decision required",
            )
            base["decision"] = p["decision"]
        base["localOnly"] = True
        return base
    if action in ("delegate", "clearDelegate"):
        helper = address(c["delegate"])
        marker = s.r("eth_getCode", w, s.tag)
        clearing = action == "clearDelegate"
        require(
            marker == ("0xef0100" + helper[2:] if clearing else "0x"),
            "Delegation mismatch; never overwrite existing code",
        )
        base.update(previousCode=marker)
        if not clearing:
            s.pin(helper, c["delegateHash"])
            require(owner(s, p["agentId"]) == w, "Seller identity changed")
            o, phase, _ = s.order(uint(p["orderId"]))
            require(
                phase == 0 and o["contractor"] == w,
                "Seller not designated or order already accepted",
            )
            require(not s.view(s.core, "paused", returns="bool")[0], "Core paused")
            if "testRoles" in c:
                require(o["client"] == c["testRoles"]["buyer"], "Different TEST buyer")
                base["client"] = o["client"]
            registration = s.registration(p["orderId"])
            require(
                registration[0] != bytes(32)
                and registration[1] != ZERO
                and not registration[2],
                "Registration missing or bound",
            )
            if "executionProfile" in c:
                from .execution import requested_binding

                require(registration[1] == s.registry(), "Buyer registry changed")
                requested_binding(p, registration[3], registration[0])
                base.update(
                    buyerId=registration[3], listingDigest="0x" + registration[0].hex()
                )
            base.update(
                agentId=uint(p["agentId"]),
                contractor=o["contractor"],
                termsHash=s.observed_hash,
                escrow=o["escrow"],
                bondRequired=o["bondRequired"],
            )
        require(
            s.r("eth_getCode", c["executor"], s.tag) == "0x",
            "Expected a code-free outer target",
        )
        base.update(
            orderId=p.get("orderId"), authorizationTarget=ZERO if clearing else helper
        )
        tx = dict(to=address(c["executor"]), value="0x0", data="0x")
    else:
        require(
            p.get("publicConsent") is True,
            "Publication or identity disclosure was not authorized",
        )
        reg = s.registry()
        if action == "registerIdentity":
            uri = listings.endpoint(p["agentURI"])
            tx = call(reg, "register", ["string"], [uri])
        else:
            who = uint(p["agentId"])
            require(owner(s, who) == w, "Publisher does not own this identity")
            current = decode(
                ["string"],
                raw(s.r("eth_call", call(reg, "tokenURI", ["uint256"], [who]), s.tag)),
            )[0]
            key = (f"eip155:{s.chain}:{reg}", who)
            doc = listings.publish(
                key,
                p["profileText"].encode(),
                s.proxy,
                current,
                p["agentURI"],
                note=p.get("note"),
                deployment=p,
            )
            require(
                not doc["requiresAtomic7702"],
                "URI change requires an atomic publication adapter",
            )
            (tx,) = doc["calls"]
            base.update(
                agentId=who,
                contentHash=doc["contentHash"],
                registry=reg,
                previousURI=current,
            )
        s.r("eth_call", {**tx, "from": w}, s.tag)
    base["calls"] = [tx]
    return base


def _preview_with_listing(r, p, originals):
    if p["action"] == "fund" and originals:
        evidence = verify_listing(r, p, **originals)
        result = preview(r, p)
        require(
            evidence["blockHash"] == result["blockHash"]
            and evidence["block"] == result["block"],
            "Publication and funding snapshots differ",
        )
        result["listingCheck"] = evidence
        return result
    return preview(r, p, **originals)


def prepare(c, r, action, data, *, dry=False, session=None):
    check_version(c)
    require(
        type(data) is dict and "network" not in data,
        "Choose the network only in the configuration",
    )
    check_version({**data, "network": c.get("network")} if "chainId" in data else data)
    strict(data)
    data = {k: v for k, v in data.items() if k not in ("version", "protocol")}
    require(action in ACTIONS, "Unsupported action")
    require(set(data) <= ROUTE_FIELDS | POLICY | BUSINESS, "Unknown intent field")
    require(
        all(
            k in c and canonical(c[k]) == canonical(data[k])
            for k in data.keys() & ROUTE_FIELDS
        ),
        "An intent cannot replace the configured route",
    )
    p = {**actor(c), **data, "action": action}
    if "buyerId" in p:
        require(
            p.get("buyerRegistry", c["registry"]) == c["registry"],
            "Wrong buyer registry",
        )
        p["buyerRegistry"] = c["registry"]
    originals = {
        key: p[field].encode()
        for key, field in [
            ("profile_bytes", "profileText"),
            ("listing_bytes", "listingText"),
        ]
        if field in p
    }
    if action == "verifyListing":
        return verify_listing(r, p, **originals)
    if action in READ:
        return preview(r, p)
    if dry:
        require(
            action not in ("delegate", "clearDelegate") or c.get("delegate"),
            "Missing verified helper. No authorization requested",
        )
        if action in OFFCHAIN | {
            "delegate",
            "clearDelegate",
            "registerIdentity",
            "publish",
        }:
            snap = Snapshot(r, p)
            result = auxiliary(c, snap, p)
            snap.check()
        else:
            if action in ("create", "approve"):
                require(
                    p.get("contractor", ZERO) == ZERO,
                    "The on-chain contractor must start empty",
                )
            result = _preview_with_listing(r, p, originals)
        if action in ("create", "fund", "assign", "accept", "delegate"):
            result["sellerGate"] = (
                "No verified setup, acceptance and removal capability. No funding or assignment authority."
            )
            if action in ("create", "fund") and p.get("mode") == "bounty":
                result["sellerGate"] = (
                    "Unassigned bounty. Approval must cover prefunding and exit, then verify the seller before assignment."
                )
        return dict(
            preview=result,
            action=action,
            executable=False,
            authorized=False,
            missing=[
                "Read-only simulation. No approval or execution reference created.",
                "Verify identities, seller capability, listing, terms and exit costs independently.",
            ],
        )
    local = c["chainId"] == 31337 and c.get("local") is True
    if not local:
        require(
            c["chainId"] in ENDPOINTS and session is not None,
            "A reviewed public wallet session is required",
        )
    if action not in OFFCHAIN and session is not None:
        release_guard._profile(c)
    req = ident(data["requestId"])
    expiry = uint(data["expiresAt"], 64)
    require(
        now() < expiry <= now() + 3600,
        "Approval window must be live and at most one hour",
    )
    if c.get("offlineRecords") is True:
        require(
            local
            and action in OFFCHAIN
            and not c.get("rpc")
            and set(data)
            <= {"requestId", "expiresAt", "orderId", "evidenceDigest", "decision"},
            "Offline records cannot contain transaction instructions",
        )
        order = uint(data["orderId"])
        require(
            order > 0 and address(c["proxy"]) != address(c["nesp"]),
            "Provide the full local order scope",
        )
        info = dict(
            action=action,
            orderId=order,
            evidenceDigest=hexdata(data["evidenceDigest"], 32),
            offlineRecord=True,
            localOnly=True,
            verifiedOnChain=False,
            calls=[],
            authorized=False,
            proxy=c["proxy"],
            nesp=c["nesp"],
            chainId=31337,
        )
        if action == "review":
            require(
                data.get("decision") in ("approve", "reject", "revise"),
                "Missing review decision",
            )
            info["decision"] = data["decision"]
        else:
            require("decision" not in data, "Delivery cannot decide its own quality")
        return dict(
            requestId=req,
            action=action,
            scope=scope(c),
            intent=data,
            expiresAt=expiry,
            preview=info,
        )
    s = Snapshot(r, p)
    if action not in ("clearDelegate", "clearApproval", "withdraw", "cancel"):
        s.market()
        s.validator()
    eligibility(c, s, p)
    if action in OFFCHAIN | {
        "delegate",
        "clearDelegate",
        "registerIdentity",
        "publish",
    }:
        info = auxiliary(c, s, p)
    else:
        if (
            action
            in (
                "create",
                "approve",
                "fund",
                "register",
                "assign",
                "approveBond",
                "accept",
            )
            and not originals
        ):
            require(
                local
                and c.get("testFixture") is True
                and c.get("softwareOnly") is True,
                "A verified publication is required",
            )
        info = _preview_with_listing(r, p, originals)
    if "executionProfile" in c and action in ("delegate", "accept", "approveBond"):
        buyer = info["buyerId"] if action == "delegate" else uint(p["buyerId"])
        info["buyerOwnerAtPlan"] = address(owner(s, buyer))
    require(info["blockHash"] == s.hash, "Snapshot advanced during planning")
    s.check()
    base = dict(
        requestId=req,
        action=action,
        scope=scope(c),
        intent=data,
        expiresAt=expiry,
        preview=info,
    )
    if action in OFFCHAIN:
        return base
    if session is None:
        _require_capability(c, session, action)
    (tx,) = info["calls"]
    w = c["wallet"]
    nonce = int(r("eth_getTransactionCount", w, s.tag), 16)
    require(
        int(r("eth_getTransactionCount", w, "pending"), 16) == nonce,
        "Pending nonce differs",
    )
    gas = uint(c.get("gasLimit", 900000), 64)
    price = uint(c.get("maxFeePerGas", 11000000))
    priority = uint(c.get("maxPriorityFeePerGas", 1000000))
    worst = gas * price
    bounds = release_guard.fee_bounds(c["chainId"], data, worst)
    if bounds is not None:
        base["feeBounds"] = bounds
    total = worst if bounds is None else bounds["totalMaxWei"]
    reserve = uint(data["exitReserveWei"])
    require(reserve > 0, "An explicit positive exit reserve is required")
    value = int(tx["value"], 16)
    require(
        21000 <= gas <= 5000000
        and 0 < priority <= price
        and worst <= uint(data["maxFeeWei"]),
        "Maximum fee exceeds the agreed limit",
    )
    require(
        int(r("eth_getBalance", w, s.tag), 16) >= value + total + reserve,
        "Insufficient balance after reserving exit costs",
    )
    extra = info.get("authorizationTarget")
    step = dict(
        action=action,
        chainId=c["chainId"],
        sender=w,
        payer=w,
        actor=w,
        broadcaster="ows",
        nonce=nonce,
        data=tx["data"],
        to=tx["to"],
        valueWei=value,
        gasLimit=gas,
        maxFeePerGas=price,
        maxPriorityFeePerGas=priority,
        gasCostLimitWei=worst,
        authorizationTarget=extra,
        authorizationNonce=nonce + 1 if extra else None,
        requestId=req,
        expiresAt=expiry,
    )
    base["step"] = step
    base["exitReserveWei"] = reserve
    if session is not None:
        release_guard.review_plan(c, base)
        _require_capability(c, session, action)
        s.check()
        require(now() < expiry, "The plan expired during wallet inspection")
    return base
