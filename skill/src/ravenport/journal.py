"""One submission per approved local step. Only public receipt facts survive a crash."""

import json
import sqlite3
from ravenport.market.listings import require, hexdata
from ravenport.port import ZERO
from ravenport.port.issue36 import confirm_effect
from eth_utils import keccak
from .common import canonical, digest, now, scope
from .planning import prepare
from . import wallet


def lookup(db, c, ref=None, request=None):
    row = db.execute(
        "SELECT * FROM requests WHERE ref=? OR request=?", (ref, request)
    ).fetchone()
    require(row and row["scope"] == scope(c), "No such request in this scope")
    body = json.loads(row["body"])
    require(
        digest(body) == row["ref"] and body["scope"] == scope(c),
        "Plan integrity mismatch",
    )
    return row, body


def put(db, c, body):
    ref = digest(body)
    with db:
        try:
            db.execute(
                "INSERT INTO requests(ref,request,scope,body,state) VALUES(?,?,?,?,?)",
                (ref, body["requestId"], scope(c), canonical(body), "planned"),
            )
        except sqlite3.IntegrityError:
            row, old = lookup(db, c, request=body["requestId"])
            require(
                old == body and row["state"] == "planned",
                "Request already exists. Use status to recover",
            )
    return dict(planRef=ref, plan=body, state="planned", authorized=False)


def stable(body):
    p = dict(body["preview"])
    if "listingCheck" in p:
        p["listingCheck"] = {
            k: v
            for k, v in p["listingCheck"].items()
            if k not in ("block", "blockHash")
        }
    return canonical(
        {
            **body,
            "preview": {
                k: v
                for k, v in p.items()
                if k not in ("block", "blockHash", "observedAt", "followup")
            },
        }
    )


def approve(record, ref, body):
    require(
        record.get("approved") is True
        and type(record.get("expiresAt")) is int
        and now() < record["expiresAt"] <= body["expiresAt"],
        "Missing or expired approval",
    )
    refs = record.get("planRefs", [record.get("planRef")])
    require(
        isinstance(refs, list)
        and len(refs) == len(set(refs))
        and ref in refs
        and set(record)
        in (
            {"approved", "expiresAt", "planRef"},
            {"approved", "expiresAt", "planRefs"},
        ),
        "Approval does not cover this exact plan",
    )
    return refs


def reserve(db, c, ref, body):
    s = body.get("step")
    key = None if not s else canonical([s["chainId"], s["sender"], s["nonce"]])
    with db:
        db.execute("BEGIN IMMEDIATE")
        if body["action"] == "create":
            operation = canonical(
                [
                    c["chainId"],
                    c["nesp"],
                    c["wallet"],
                    body["intent"]["agreement"],
                    "create",
                ]
            )
            db.execute("INSERT INTO business VALUES(?,?)", (operation, ref))
        if s:
            unresolved = db.execute(
                "SELECT body,state,result FROM requests WHERE state IN ('submitting','unknown','pending','unverified')"
            ).fetchall()
            for old in unresolved:
                previous = json.loads(old["body"]).get("step")
                if not previous or (previous["chainId"], previous["sender"]) != (
                    s["chainId"],
                    s["sender"],
                ):
                    continue
                fact = json.loads(old["result"] or "{}")
                cleanup = (
                    body["action"] == "clearDelegate"
                    and old["state"] == "unverified"
                    and fact.get("txHash")
                    and fact.get("block")
                    and fact.get("needsClear")
                    and s["nonce"] > previous["nonce"]
                )
                if (
                    body["action"] == "clearApproval"
                    and old["state"] == "unverified"
                    and fact.get("txHash")
                    and fact.get("block")
                    and fact.get("needsAllowanceClear") is True
                    and s["nonce"] > previous["nonce"]
                ):
                    residual = fact["allowance"]
                    cleanup = (
                        residual["owner"] == s["sender"]
                        and residual["asset"] == s["to"]
                        and residual["spender"] == c["nesp"]
                        and body["preview"]["allowance"] == 0
                    )
                require(cleanup, "An unresolved request needs reconciliation")
        changed = db.execute(
            "UPDATE requests SET state='submitting',reservation=? WHERE ref=? AND state='planned'",
            (key, ref),
        )
        require(changed.rowcount == 1, "Already reserved. Use status")


def matches(tx, s):
    try:
        good = (
            tx["from"] == s["sender"]
            and tx["to"] == s["to"]
            and tx["input"] == s["data"]
            and int(tx["nonce"], 16) == s["nonce"]
            and int(tx["chainId"], 16) == s["chainId"]
            and int(tx["value"], 16) == s["valueWei"]
            and int(tx["gas"], 16) == s["gasLimit"]
            and int(tx["maxFeePerGas"], 16) == s["maxFeePerGas"]
            and int(tx["maxPriorityFeePerGas"], 16) == s["maxPriorityFeePerGas"]
            and not tx.get("accessList")
        )
        if not s["authorizationTarget"]:
            return good and int(tx["type"], 16) == 2 and not tx.get("authorizationList")
        (auth,) = tx["authorizationList"]
        return (
            good
            and int(tx["type"], 16) == 4
            and int(auth["chainId"], 16) == s["chainId"]
            and auth["address"] == s["authorizationTarget"]
            and int(auth["nonce"], 16) == s["authorizationNonce"]
        )
    except (ValueError, KeyError, TypeError):
        return False


def recover_hash(read, body):
    # A lost CLI response may have no hash. Read public blocks only, never reconstruct a signed packet.
    start = int(body["preview"]["block"], 16) + 1
    stop = int(read("eth_getBlockByNumber", "latest", False)["number"], 16)
    if stop - start >= 128:
        return None
    found = []
    for i in range(start, stop + 1):
        block = read("eth_getBlockByNumber", hex(i), True)
        found.extend(
            t["hash"] for t in block["transactions"] if matches(t, body["step"])
        )
    return found[0] if len(found) == 1 else None


def effects(read, body, rc):
    action = body["action"]
    p = body["preview"]
    s = body["step"]
    if action in ("delegate", "clearDelegate"):
        target = s["authorizationTarget"]
        expected = "0x" if target == ZERO else "0xef0100" + target[2:]
        require(
            read("eth_getCode", s["sender"], rc["blockNumber"]) == expected
            and int(read("eth_getTransactionCount", s["sender"], rc["blockNumber"]), 16)
            == s["nonce"] + 2,
            "Authorization was not applied",
        )
        return p.get("orderId")
    if action in ("registerIdentity", "publish"):
        if action == "registerIdentity":
            sig = "Registered(uint256,string,address)"
        else:
            sig = "Published(address,uint256,bytes32)"
        (log,) = [
            x
            for x in rc["logs"]
            if x["address"] == s["to"]
            and x["topics"][0] == "0x" + keccak(text=sig).hex()
            and not x["removed"]
        ]
        require(
            all(
                log[key] == rc[key]
                for key in (
                    "transactionHash",
                    "blockNumber",
                    "blockHash",
                    "transactionIndex",
                )
            ),
            "Event is outside this receipt",
        )
        if action == "publish":
            require(
                len(log["topics"]) == 4
                and int(log["topics"][1], 16) == int(p["registry"], 16)
                and int(log["topics"][2], 16) == p["agentId"]
                and log["topics"][3] == p["contentHash"]
                and log["data"] == "0x",
                "Publication mismatch",
            )
        else:
            from eth_abi import decode
            from ravenport.port import call, raw

            require(
                len(log["topics"]) == 3
                and int(log["topics"][2], 16) == int(s["sender"], 16),
                "Identity owner mismatch",
            )
            agent = int(log["topics"][1], 16)
            uri = body["intent"]["agentURI"]
            require(
                decode(["string"], raw(log["data"])) == (uri,),
                "Different registration URI",
            )
            for method, ty, value in [
                ("ownerOf", "address", s["sender"]),
                ("getAgentWallet", "address", s["sender"]),
                ("tokenURI", "string", uri),
            ]:
                reply = read(
                    "eth_call",
                    call(s["to"], method, ["uint256"], [agent]),
                    rc["blockNumber"],
                )
                require(
                    decode([ty], raw(reply)) == (value,),
                    "Registration readback mismatch",
                )
            return agent
        return None
    result = confirm_effect(read, rc, p)
    return result if type(result) is int else None


def status(db, c, read, row, body):
    ref = row["ref"]
    tid = row["tx"]
    result = dict(
        requestId=row["request"], planRef=ref, action=body["action"], state=row["state"]
    )
    if row["state"] in ("planned", "local", "rejected"):
        if row["result"]:
            result.update(json.loads(row["result"]))
        return result
    s = body.get("step")
    result["state"] = "unknown"
    if not s:
        with db:
            db.execute(
                "UPDATE requests SET state=?,result=? WHERE ref=?",
                ("unknown", canonical(result), ref),
            )
        return result
    if tid:
        result["txHash"] = tid
    if c.get("chainId") in (84532, 8453):
        from .public_receipt import reconcile
        from .common import rpc

        try:
            require(callable(read), "First endpoint unavailable")
            from .execution import secondary as secondary_reader

            secondary = secondary_reader(c, rpc, historical=True)
            result.update(reconcile(c, read, secondary, body, tid))
        except Exception:
            result.update(state="unknown", finality="unknown")
        with db:
            db.execute(
                "UPDATE requests SET state=?,result=?,tx=COALESCE(tx,?) WHERE ref=?",
                (result["state"], canonical(result), result.get("txHash"), ref),
            )
        return result
    try:
        result["nonceNow"] = int(
            read("eth_getTransactionCount", s["sender"], "latest"), 16
        )
        code = read("eth_getCode", s["sender"], "latest")
        result["delegated"] = code != "0x"
        result["needsClear"] = (
            bool(c.get("delegate")) and code == "0xef0100" + c["delegate"][2:]
        )
        if not tid:
            tid = recover_hash(read, body)
            if not tid:
                raise LookupError("No unique transaction located")
            result["txHash"] = tid
            with db:
                db.execute(
                    "UPDATE requests SET tx=? WHERE ref=? AND tx IS NULL", (tid, ref)
                )
        tx = read("eth_getTransactionByHash", tid)
        if not tx:
            raise LookupError("Transaction temporarily unavailable")
        require(tx["hash"] == tid and matches(tx, s), "Different mined transaction")
        rc = read("eth_getTransactionReceipt", tid)
        if not rc:
            result["state"] = "pending"
        else:
            header = read("eth_getBlockByNumber", rc["blockNumber"], False)
            require(
                header["hash"] == rc["blockHash"] == tx["blockHash"]
                and tx["blockNumber"] == rc["blockNumber"]
                and tx["transactionIndex"] == rc["transactionIndex"]
                and tx["from"] == rc["from"]
                and tx["to"] == rc["to"]
                and rc["transactionHash"] == tid
                and header["transactions"][int(rc["transactionIndex"], 16)] == tid,
                "Receipt placement mismatch",
            )
            result.update(
                block=int(rc["blockNumber"], 16),
                blockHash=rc["blockHash"],
                finality="local-inclusion",
            )
            gas = int(rc["gasUsed"], 16)
            price = int(rc["effectiveGasPrice"], 16)
            require(
                header["number"] == rc["blockNumber"]
                and header["transactions"].count(tid) == 1
                and int(rc["type"], 16) == int(tx["type"], 16)
                and 21000 <= gas <= s["gasLimit"]
                and 0 < price <= s["maxFeePerGas"]
                and price * gas <= s["gasCostLimitWei"],
                "Invalid receipt gas, type or price",
            )
            if "baseFeePerGas" in header:
                require(
                    price
                    == min(
                        s["maxFeePerGas"],
                        int(header["baseFeePerGas"], 16) + s["maxPriorityFeePerGas"],
                    ),
                    "Inconsistent effective price",
                )
            result["feeWei"] = price * gas
            if int(rc["status"], 16) == 0:
                result["state"] = "reverted"
            else:
                require(int(rc["status"], 16) == 1, "Missing transaction status")
                result[
                    "agentId" if body["action"] == "registerIdentity" else "orderId"
                ] = effects(read, body, rc)
                if body["action"] == "retryBurn":
                    from .port.issue36.receipts import PENDING, DELIVERED

                    (burn,) = [
                        log
                        for log in rc["logs"]
                        if log["address"] == s["to"]
                        and log["topics"][0] in (PENDING, DELIVERED)
                    ]
                    delivered = burn["topics"][0] == DELIVERED
                    amount = int(burn["data"], 16)
                    result.update(
                        burn=dict(
                            asset=body["preview"]["asset"],
                            fromBond=body["preview"]["fromBond"],
                            pending=0 if delivered else amount,
                            sent=amount if delivered else 0,
                            delivered=delivered,
                            event="BurnDelivered" if delivered else "BurnPending",
                        )
                    )
                result["state"] = "confirmed"
    except Exception:
        result["state"] = "unverified" if "block" in result else "unknown"
    with db:
        db.execute(
            "UPDATE requests SET state=?,result=? WHERE ref=?",
            (result["state"], canonical(result), ref),
        )
    return result


def execute(
    db, c, read, ref, permit, *, memory_process=None, session=None, admission=None
):
    row, body = lookup(db, c, ref=ref)
    require(row["state"] == "planned", "No replay. Resolve this request with status")
    refs = approve(permit, ref, body)
    for member in refs:
        _, related = lookup(db, c, ref=member)
        require(
            permit["expiresAt"] <= related["expiresAt"],
            "Approval exceeds one of its plans",
        )
        if len(refs) > 1:
            require(
                "step" not in related, "Grouped references are for local records only"
            )
    for prev in refs[: refs.index(ref)]:
        old, before = lookup(db, c, ref=prev)
        require(
            status(db, c, read, old, before)["state"] in ("confirmed", "local"),
            "Prior step not verified",
        )
    options = {} if session is None else {"session": session}
    fresh = prepare(c, read, body["action"], body["intent"], **options)
    require(stable(fresh) == stable(body), "Terms or nonce changed since preview")
    origin = body["preview"]
    if not origin.get("offlineRecord"):
        require(
            read("eth_getBlockByNumber", origin["block"], False)["hash"]
            == origin["blockHash"],
            "Plan block changed",
        )
    approve(permit, ref, body)
    if session is not None:
        from .release_guard import validate

        validate(c, body, permit)
        if c["chainId"] != 31337:
            from .admission import verify_commit

            verify_commit(c, body, permit, admission, session)
    reserve(db, c, ref, body)
    if "step" not in body:
        result = dict(
            state="local",
            sent=False,
            requestId=body["requestId"],
            evidenceDigest=origin["evidenceDigest"],
        )
        if "decision" in origin:
            result["decision"] = origin["decision"]
        result.update(
            verifiedOnChain=False,
            orderId=origin.get("orderId"),
            action=body["action"],
            planRef=ref,
        )
        with db:
            db.execute(
                "UPDATE requests SET state=?,result=? WHERE ref=?",
                ("local", canonical(result), ref),
            )
        return result
    try:
        if session is not None:
            from .ows_live import submit_approved

            txid = submit_approved(c, body, permit, session, admission=admission)
        elif memory_process is None:
            txid = wallet.submit(c, {**fresh["step"], "expiresAt": permit["expiresAt"]})
        else:
            from .ows_bridge import run

            txid = run(c, body, permit, memory_process)
    except (ValueError, RuntimeError) as exc:
        state = "rejected" if isinstance(exc, ValueError) else "unknown"
        with db:
            db.execute("UPDATE requests SET state=? WHERE ref=?", (state, ref))
    else:
        with db:
            db.execute(
                "UPDATE requests SET state='pending',tx=? WHERE ref=?",
                (hexdata(txid, 32), ref),
            )
    return status(db, c, read, *lookup(db, c, ref=ref))
