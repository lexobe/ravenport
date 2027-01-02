"""Offline authority proofs and live public checks. No authority is shipped with the client."""

from eth_account import Account
import os
from pathlib import Path
from eth_account.messages import encode_defunct
from . import execution
from .common import canonical, digest, now, rpc, scope, route
from .market.listings import address, hexdata, require, uint, parse
from .profiles import RELEASE_CANDIDATE
from .public_receipt import _Pair, _ORACLE, _word
from .common import read_file
from .port import ZERO


def trusted(home, c, admission):
    # Trust roots belong to the operator. Never load them from an incoming order, RPC or route.
    root = Path(home)
    require(
        root.is_absolute()
        and root.resolve(strict=True) == root
        and root.stat().st_uid == os.getuid()
        and not root.stat().st_mode & 0o077,
        "Expected an operator-owned home",
    )
    path = root / "ravenport-trust.json"
    require(
        not path.is_symlink()
        and path.is_file()
        and path.stat().st_uid == os.getuid()
        and not path.stat().st_mode & 0o077,
        "Missing protected trust file",
    )
    registry = read_file(path)
    expected = dict(
        chainId=c["chainId"],
        reviewer=admission["reviewer"],
        authority=admission["release"]["record"]["authority"],
        testReviewer=admission["testReviewer"],
    )
    execution.validate_route(c)
    roles = execution.test_roles(c)
    if roles is not None:
        require(
            expected["reviewer"] == roles["reviewer"]
            and expected["authority"] == roles["authority"],
            "TEST trust signers differ from the role table",
        )
        expected = execution.role_trust(roles)
    key = str(c["chainId"])
    if c["chainId"] == 84532:
        key = execution.TRUST_KEY
        expected[execution.KEY] = execution.PROFILE
        require(
            admission["testReviewer"] is None,
            "Separate profile cannot inherit another witness",
        )
    require(
        key in registry
        and canonical(registry[key]) == canonical(expected)
        and digest(expected) == c["trustDigest"],
        "Public authority is not locally trusted",
    )


def check_fees(pair, tag, body):
    from .ows_live import _unsigned

    step = body["step"]
    # Only a length goes to the oracle. Use a maximum-width authorization tuple.
    auth = None
    if step["authorizationTarget"] is not None:
        auth = [
            step["chainId"],
            bytes(20),
            step["authorizationNonce"],
            1,
            bytes(32),
            bytes(32),
        ]
    size = len(_unsigned(step, auth))
    limits = body["feeBounds"]
    l1 = _word(pair, _ORACLE, "getL1FeeUpperBound", ["uint256"], [size], tag)
    op = _word(pair, _ORACLE, "getOperatorFee", ["uint256"], [step["gasLimit"]], tag)
    require(
        0 < l1 <= limits["l1MaxWei"] and op <= limits["operatorMaxWei"],
        "Fee observation is missing or exceeds the approval",
    )
    return dict(l1UpperWei=l1, operatorUpperWei=op, unsignedBytesUpper=size)


def seller_check(s, body):
    d = body["intent"]
    proof = d.get("sellerProof")
    if not proof:
        return
    seller = address(proof["wallet"])
    require(
        uint(proof["checkedAt"]) <= now() < uint(proof["validUntil"])
        and proof["agreement"] == d["agreement"],
        "Expired or unrelated seller approval",
    )
    require(
        s.view(s.registry(), "ownerOf", ["uint256"], [uint(d["sellerId"])])[0] == seller
        and s.r("eth_getCode", seller, s.tag) == "0x",
        "Seller changed",
    )
    order = body["preview"].get("order") or body["preview"].get("initial") or d
    asset = hexdata(order["bondToken"], 20)
    bond = uint(order["bondRequired"])
    costs = [
        uint(proof[k])
        for k in ("setupMaxWei", "acceptMaxWei", "clearMaxWei", "exitReserveWei")
    ]
    require(
        all(costs)
        and uint(proof["bondRequired"]) == bond
        and proof["bondToken"] == asset,
        "Missing seller budget",
    )
    require(
        int(s.r("eth_getBalance", seller, s.tag), 16)
        >= sum(costs) + (bond if asset == ZERO else 0),
        "Insufficient seller gas or native bond",
    )
    if asset != ZERO and bond:
        require(
            s.view(asset, "balanceOf", ["address"], [seller], "uint256")[0] >= bond,
            "Insufficient seller token bond",
        )


def message(kind, record):
    return "Ravenport/v36/" + kind + "\n" + canonical(record)


def _verify(kind, record, proof, who):
    require(address(who) == who, "Use a verified lowercase authority address")
    recovered = Account.recover_message(
        encode_defunct(text=message(kind, record)), signature=hexdata(proof, 65)
    )
    require(recovered.lower() == who, "Proof does not match the expected signer")


def check_release(c, admission, action=None):
    """Verify an independently pinned release, including the exact account registration."""
    chain = uint(c["chainId"])
    execution.validate_route(c)
    require(
        c.get("network") == {84532: "base-sepolia", 8453: "base-mainnet"}[chain]
        and c.get("version") == 36
        and c.get("protocol") == 36
        and c.get("providerSha256") == RELEASE_CANDIDATE,
        "Wrong public route",
    )
    r = admission["release"]
    require(set(r) == {"record", "proof"}, "Unexpected release material")
    record = r["record"]
    if chain == 84532:
        require(
            record.get(execution.KEY) == execution.PROFILE,
            "A new execution release is required",
        )
    require(
        set(record)
        == {
            "scope",
            "chainId",
            "validFrom",
            "expiresAt",
            "actions",
            "defaultAccount",
            "checkpoint",
            "testAcceptance",
            "sellerDigest",
            "authority",
        }
        | ({execution.KEY} if chain == 84532 else set()),
        "Unexpected release fields",
    )
    require(
        record["chainId"] == chain
        and scope(c) == record["scope"]
        and uint(record["validFrom"]) <= now() < uint(record["expiresAt"])
        and record["sellerDigest"] == digest(c.get("trustedSeller")),
        "Admission is stale or scoped to a different account",
    )
    require(
        type(record["actions"]) is list
        and (action is None or action in record["actions"]),
        "Action outside admission",
    )
    reviewer = address(admission["reviewer"])
    roles = execution.test_roles(c)
    if roles is not None:
        require(
            reviewer == roles["reviewer"]
            and record["authority"] == roles["authority"]
            and c.get("trustDigest") == digest(execution.role_trust(roles)),
            "TEST signature roles differ from approved scope",
        )
    require(
        reviewer not in (address(c["wallet"]), address(record["authority"])),
        "Reviewer address must differ from the sender and spending authority",
    )
    _verify(
        "execution-release" if chain == 84532 else "release",
        record,
        r["proof"],
        reviewer,
    )
    cp = record["checkpoint"]
    require(
        set(cp) == {"height", "blockHash", "stateRoot"}
        and uint(cp["height"]) >= uint(c["fromBlock"]) > 0,
        "Missing deployment evidence",
    )
    for k in ("blockHash", "stateRoot"):
        hexdata(cp[k], 32)
    require(
        (address(record["defaultAccount"]) == address(c["wallet"]))
        == (uint(c["index"], 31) == 0),
        "Incorrect default address binding",
    )
    test = record["testAcceptance"]
    if chain == 8453:
        require(
            type(test) is dict
            and set(test)
            == {"chainId", "evidenceSha256", "acceptedAt", "releaseScope", "proof"}
            and test["chainId"] == 84532
            and 0 < uint(test["acceptedAt"]) <= record["validFrom"]
            and test["releaseScope"] == scope(c)
            and len(test["evidenceSha256"]) == 64
            and int(test["evidenceSha256"], 16) > 0,
            "Missing prior Sepolia acceptance",
        )
        witness = address(admission["testReviewer"])
        require(
            witness not in (reviewer, record["authority"], c["wallet"]),
            "Independent test acceptance required",
        )
        _verify(
            "test-acceptance",
            {k: v for k, v in test.items() if k != "proof"},
            test["proof"],
            witness,
        )
    else:
        require(test is None, "Do not mix network permissions")
    return record


def registered(c, admission, default):
    record = check_release(c, admission)
    require(
        address(record["defaultAccount"]) == default != address(c["wallet"])
        and uint(c["index"], 31) > 0,
        "No matching reviewed nondefault address",
    )


def consent(c, body, permit, admission):
    record = check_release(c, admission, body["action"])
    require(
        permit["planRef"] == digest(body)
        and permit["approved"] is True
        and now()
        < uint(permit["expiresAt"])
        <= min(record["expiresAt"], body["expiresAt"]),
        "Approval window or reference differs",
    )
    _verify(
        "execution-approve" if c["chainId"] == 84532 else "approve",
        dict(releaseDigest=digest(record), **permit),
        admission["consentProof"],
        record["authority"],
    )
    return record


def verify_commit(c, body, permit, admission, session):
    """Recheck both endpoints at a common block. Never take the signer or amounts from a listing."""
    trusted(session.home, c, admission)
    record = consent(c, body, permit, admission)
    require(session.registration == admission, "Different release selected")
    reads = (rpc(c), execution.secondary(c, rpc))
    pair = _Pair(reads, c["chainId"])
    heads = pair.heads()
    cp = record["checkpoint"]
    latest = min(x[2] for x in heads)
    require(
        cp["height"] <= min(x[0] for x in heads)
        and latest >= int(body["preview"]["block"], 16),
        "Checkpoint or plan not observed",
    )
    origin = pair.block(int(body["preview"]["block"], 16))[0]
    require(
        origin["hash"] == body["preview"]["blockHash"]
        and int(origin["timestamp"], 16) == body["preview"]["observedAt"],
        "Different preview anchor",
    )
    anchored = pair.block(cp["height"])[0]
    require(
        anchored["hash"] == cp["blockHash"]
        and anchored["stateRoot"] == cp["stateRoot"],
        "Different deployment anchor",
    )
    tag = hex(latest)
    header = pair.block(latest)[0]
    step = body["step"]
    check_fees(pair, tag, body)
    s = route(c, pair, tag)
    s.registry()
    if c.get("delegate") and (
        body["action"] in ("delegate", "accept") or body["intent"].get("sellerProof")
    ):
        s.pin(c["delegate"], c["delegateHash"])
    if body["action"] in ("delegate", "accept", "clearDelegate") or body["intent"].get(
        "sellerProof"
    ):
        require(c.get("delegate") and c.get("delegateHash"), "Unverified helper")
    require(
        s.view(s.core, "paused", returns="bool")[0] is False
        or body["action"] in ("withdraw", "clearApproval", "clearDelegate", "cancel"),
        "Paused",
    )
    order = body["preview"].get("orderId")
    if order and body["preview"].get("termsHash"):
        _, phase, deadline = s.order(uint(order))
        if "phase" in body["preview"]:
            require(
                phase == body["preview"]["phase"]
                and deadline == body["preview"]["deadline"],
                "Order phase changed",
            )
        require(s.observed_hash == body["preview"]["termsHash"], "Order changed")
    p = body["preview"]
    if body["action"] == "withdraw":
        credit = s.view(
            s.core,
            "withdrawableOf",
            ["address", "address"],
            [p["asset"], step["sender"]],
            "uint256",
        )[0]
        require(credit == uint(p["withdrawable"]) > 0, "Withdrawal changed")
    if body["action"] in ("approve", "approveBond", "clearApproval"):
        prior = s.view(
            p["asset"],
            "allowance",
            ["address", "address"],
            [step["sender"], s.core],
            "uint256",
        )[0]
        require(prior == uint(p["previousAllowance"]), "Allowance changed")
    if body["action"] == "retryBurn":
        d = body["intent"]
        pending = s.view(
            s.core,
            "pendingBurn",
            ["uint256", "address", "bool"],
            [p["orderId"], d["asset"], d["fromBond"]],
            "uint256",
        )[0]
        require(pending == uint(d["expectedPending"]) > 0, "Pending credit changed")
    if c["chainId"] == 84532:
        execution.current_business(s, body)
    seller_check(s, body)
    if body["preview"].get("listingCheck", {}).get("status") == "verified":
        evidence = body["preview"]["listingCheck"]
        owner = s.view(
            s.registry(), "ownerOf", ["uint256"], [uint(evidence["publisherId"])]
        )[0]
        require(owner == evidence["owner"], "Listing owner changed")
        from .market.discovery import PUBLISHED, URI_EVENTS

        start = int(body["preview"]["block"], 16) + 1
        if start <= latest:
            agent = hexdata(f'0x{evidence["publisherId"]:064x}', 32)
            for contract, topics in (
                (s.proxy, [PUBLISHED, None, agent]),
                (c["registry"], [URI_EVENTS, agent]),
            ):
                changes = pair(
                    "eth_getLogs",
                    dict(
                        address=contract,
                        topics=topics,
                        fromBlock=hex(start),
                        toBlock=tag,
                    ),
                )
                require(changes == [], "Publication changed after review")
        expiry = parse(body["intent"]["listingText"].encode()).get("expiresAt")
        if expiry is not None:
            require(
                permit["expiresAt"] <= uint(expiry), "Approval exceeds listing lifetime"
            )
    if body["action"] == "delegate":
        require(
            s.view(
                s.registry(), "ownerOf", ["uint256"], [uint(body["intent"]["agentId"])]
            )[0]
            == step["sender"],
            "Seller identity changed",
        )
    sender = step["sender"]
    for read in reads:
        for t in ("latest", "pending"):
            require(
                int(read("eth_getTransactionCount", sender, t), 16) == step["nonce"],
                "Nonce changed",
            )
        require(
            int(read("eth_getBalance", sender, "latest"), 16)
            >= step["valueWei"]
            + body["feeBounds"]["totalMaxWei"]
            + body["exitReserveWei"],
            "Exit reserve not covered",
        )
        expected = (
            "0xef0100" + c["delegate"][2:]
            if step["action"] in ("accept", "clearDelegate")
            else "0x"
        )
        require(read("eth_getCode", sender, "latest") == expected, "Code changed")
        if step["authorizationTarget"] is not None:
            require(
                read("eth_getCode", step["to"], "latest") == "0x",
                "Outer target changed",
            )
        else:
            call = {
                **body["preview"]["calls"][0],
                "from": sender,
                "gas": hex(step["gasLimit"]),
            }
            require(
                int(read("eth_estimateGas", call, "latest"), 16) <= step["gasLimit"],
                "Gas exceeds review",
            )
    s.check()
    pair.finish(heads, latest, cp["height"])
    require(
        -5 <= now() - int(header["timestamp"], 16) < 60
        and int(header["baseFeePerGas"], 16) <= step["maxFeePerGas"],
        "Stale head or fee exceeds cap",
    )
    if body["intent"].get("sellerProof"):
        require(
            now() < body["intent"]["sellerProof"]["validUntil"],
            "Seller approval expired",
        )
    trusted(session.home, c, admission)
    consent(c, body, permit, admission)
