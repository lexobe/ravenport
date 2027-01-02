# SPDX-License-Identifier: MIT
"""Market execution requires an independent trust entry, release and per-step approval."""

from .market.listings import require, uint
from .paired import PAIR

PROFILE = "base-sepolia-reviewed-v1"
KEY = "executionProfile"
TRUST_KEY = "84532:" + PROFILE


def check(config):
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
        "Select the independently reviewed execution profile with its fixed ordered endpoints",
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
