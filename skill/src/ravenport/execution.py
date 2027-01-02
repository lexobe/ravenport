# SPDX-License-Identifier: MIT
"""Check the registered execution scope separately from each spending decision."""

from .market.listings import address, require, uint
from .paired import PAIR

PROFILE = "base-sepolia-reviewed-v1"
KEY = "executionProfile"
TRUST_KEY = "84532:" + PROFILE


def _route(config):
    require(
        config.get(KEY) == PROFILE
        and not {"readerProfile", "readerPin", "readPin"}.intersection(config)
        and uint(config["chainId"]) == 84532
        and config.get("network") == "base-sepolia"
        and uint(config.get("version")) == uint(config.get("protocol")) == 36
        and (config.get("rpc"), config.get("secondaryRpc")) == PAIR
        and all(
            config.get(k, False) is False
            for k in (
                "local",
                "testFixture",
                "softwareOnly",
                "memory",
                "offlineRecords",
            )
        ),
        "Select the approved execution profile with its fixed ordered endpoints",
    )


ROLE_FIELDS = ("reviewer", "authority", "buyer", "seller")


def test_roles(config):
    """Return the explicit TEST mapping. No inference from network, labels or location."""
    if "testRoles" not in config:
        return None
    _route(config)
    roles = config["testRoles"]
    require(
        type(roles) is dict and set(roles) == set(ROLE_FIELDS),
        "Expected all four TEST role fields",
    )
    for key in ROLE_FIELDS:
        require(address(roles[key]) == roles[key], "Use lowercase TEST addresses")
    require(
        len(set(roles.values())) == 4, "TEST role addresses must be pairwise distinct"
    )
    require(
        config.get("wallet") in (roles["buyer"], roles["seller"]),
        "Unknown TEST trading address",
    )
    require(
        address(config.get("recipient")) == config["recipient"]
        and config["recipient"] not in roles.values(),
        "Do not use the platform fee recipient as a TEST participant",
    )
    return dict(roles)


def check(config):
    if test_roles(config) is None:
        _route(config)


def role_trust(roles):
    return dict(
        chainId=84532,
        executionProfile=PROFILE,
        testReviewer=None,
        reviewer=roles["reviewer"],
        authority=roles["authority"],
        testRoles=roles,
    )


def check_test_pair(buyer, seller):
    """Compare two public configurations offline, without looking up a wallet or trust file."""
    from .common import digest, scope

    roles = test_roles(buyer)
    require(
        roles is not None and roles == test_roles(seller), "Different TEST role tables"
    )
    trust = digest(role_trust(roles))
    for cfg, side in ((buyer, "buyer"), (seller, "seller")):
        for key in ("proxy", "nesp", "registry", "implementation", "validator"):
            require(
                address(cfg.get(key)) == cfg[key], "Missing or noncanonical TEST route"
            )
        require(
            cfg["proxy"] != cfg["nesp"] and uint(cfg.get("fromBlock")) > 0,
            "Invalid TEST deployment",
        )
        uint(cfg.get("index"), 31)
        require(
            cfg["wallet"] == roles[side] and cfg.get("trustDigest") == trust,
            "Wrong TEST side or trust digest",
        )

    def shared(c):
        return scope(
            {
                k: v
                for k, v in c.items()
                if k not in {"wallet", "index", "walletName", "executor"}
            }
        )

    require(shared(buyer) == shared(seller), "Different TEST route scopes")
    return roles


def business_roles(c, action, intent, preview):
    """Tie actual participants and spending steps to the reviewed TEST addresses."""
    from .port import ZERO

    roles = test_roles(c)
    if roles is None:
        return
    buyer, seller = roles["buyer"], roles["seller"]
    if action in (
        "create",
        "register",
        "assign",
        "fund",
        "approve",
        "pay",
        "increasePrice",
        "extendDue",
        "releaseBond",
        "lateRefund",
    ):
        require(c["wallet"] == buyer, "Expected the TEST buyer")
    if action in (
        "delegate",
        "approveBond",
        "accept",
        "clearDelegate",
        "markReady",
        "increaseBond",
        "extendReview",
        "returnPrice",
    ):
        require(c["wallet"] == seller, "Expected the TEST seller")
    if action == "delegate":
        require(
            preview.get("client") == buyer,
            "Delegation requires the designated TEST buyer",
        )
    for item in (intent, preview, preview.get("order", {}), preview.get("initial", {})):
        if "client" in item:
            require(item["client"] == buyer, "Different TEST buyer")
        for field in ("contractor", "newContractor"):
            if field in item:
                require(item[field] in (ZERO, seller), "Different TEST contractor")
        if "sellerOwner" in item:
            require(item["sellerOwner"] == seller, "Different TEST seller")
    if action in ("delegate", "approveBond", "accept"):
        require(preview.get("buyerOwnerAtPlan") == buyer, "Unexpected TEST buyer owner")
    if intent.get("sellerProof") is not None:
        require(
            intent["sellerProof"]["wallet"] == seller, "Different TEST seller evidence"
        )


def validate_route(c, *, historical=False):
    from .common import ENDPOINTS

    chain = uint(c["chainId"])
    require(
        "readerProfile" not in c, "Inspection cannot authorize execution or recovery"
    )
    if KEY in c or (chain == 84532 and not historical):
        check(c)
    else:
        require(
            chain in ENDPOINTS
            and {c["rpc"], c["secondaryRpc"]} == set(ENDPOINTS[chain]),
            "Different original endpoints",
        )


def secondary(c, factory, *, historical=False):
    """Do not substitute an endpoint in the authorized configuration."""
    validate_route(c, historical=historical)
    if KEY in c:
        return factory(c, secondary_source=True)
    return factory({**c, "rpc": c["secondaryRpc"]})


def current_business(snapshot, body):
    """Re-read changing business facts on the joint block before each boundary."""
    from eth_abi import decode
    from .port import ZERO, call, raw, listing_ref
    from .port.issue36.protocol import _reference

    s = snapshot
    p, d, step = body["preview"], body["intent"], body["step"]
    action = body["action"]
    who = step["sender"]

    def holder(agent):
        return s.view(s.p["registry"], "ownerOf", ["uint256"], [uint(agent)])[0]

    if action in ("publish", "revoke"):
        require(holder(d["agentId"]) == who, "Publisher changed")
        if action == "publish":
            uri = decode(
                ["string"],
                raw(
                    s.r(
                        "eth_call",
                        call(s.p["registry"], "tokenURI", ["uint256"], [d["agentId"]]),
                        s.tag,
                    )
                ),
            )[0]
            require(uri == p["previousURI"] == d["agentURI"], "Publication URI changed")
    if action in ("approve", "create", "fund", "register", "assign") and "buyerId" in d:
        require(holder(d["buyerId"]) == who, "Buyer identity changed")
    if action in ("register", "assign", "fund", "approveBond", "accept", "delegate"):
        oid = uint(p["orderId"])
        commitment, registry, bound, buyer = s.registration(oid)
        require(not bound, "Seller already bound")
        if action == "register":
            require(
                commitment == bytes(32)
                and registry == ZERO
                and buyer == 0
                and holder(d["agentId"]) == who,
                "Unregistered purchase expected",
            )
        elif action == "delegate":
            require(
                commitment != bytes(32)
                and registry == s.p["registry"]
                and commitment == raw(p["listingDigest"], 32)
                and buyer == uint(p["buyerId"]),
                "Assignment changed before delegation",
            )
        else:
            require(
                commitment == _reference(listing_ref(d))
                and registry == s.p["registry"]
                and buyer == uint(d["buyerId"]),
                "Buyer binding or listing changed",
            )
            if action in ("accept", "approveBond"):
                require(
                    holder(d["agentId"]) == d["sellerOwner"] == who,
                    "Direct seller identity changed",
                )
    if action in ("delegate", "accept", "approveBond"):
        require(holder(buyer) == p["buyerOwnerAtPlan"] != ZERO, "Buyer control changed")

    if (
        action in ("create", "register", "assign", "accept", "approveBond")
        and "firstOrderId" in p
    ):
        current = s.fee(p.get("orderId", 0), p.get("order"))
        require(current[2] == uint(p["firstOrderId"]), "Fee tier changed")
    if action in (
        "create",
        "fund",
        "increasePrice",
        "approveBond",
        "accept",
        "increaseBond",
    ):
        order = p.get("initial") or p["order"]
        collateral = action in ("approveBond", "accept", "increaseBond")
        token = order["bondToken" if collateral else "token"]
        amount = (
            order["bondRequired"]
            if action in ("accept", "approveBond")
            else p["gross"] if action == "create" else p["increment"]
        )
        if token != ZERO and uint(amount):
            require(
                s.view(token, "balanceOf", ["address"], [who], "uint256")[0] >= amount,
                "Asset balance changed",
            )
            if action != "approveBond":
                require(
                    s.view(
                        token,
                        "allowance",
                        ["address", "address"],
                        [who, s.core],
                        "uint256",
                    )[0]
                    == amount,
                    "Unexpected token allowance",
                )


def requested_binding(intent, buyer, commitment):
    """A preview may fill missing evidence but must not replace an explicit selection."""
    from .port import listing_ref
    from .port.issue36.protocol import _reference

    if "buyerId" in intent:
        require(uint(intent["buyerId"]) == uint(buyer), "Different buyer identity")
    keys = {"listingUri", "listingKind", "listingHash"}
    if keys.intersection(intent):
        require(
            keys.issubset(intent) and _reference(listing_ref(intent)) == commitment,
            "Different or incomplete listing reference",
        )
