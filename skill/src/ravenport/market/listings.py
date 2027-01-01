"""Ravenport publication bytes, wallet requests and independent listing checks."""

import json
import re
from collections import defaultdict

from eth_abi import encode
from eth_account import Account
from eth_account.messages import encode_typed_data
from eth_keys.exceptions import BadSignature
from eth_utils import keccak

REGISTRATION = "https://eips.ethereum.org/EIPS/eip-8004#registration-v1"
SIDES = ("services", "demands")
ZERO = "0x" + "00" * 20
MAGIC = "0x1626ba7e" + "00" * 28
HALF_N = 0x7FFFFFFFFFFFFFFFFFFFFFFFFFFFFFFF5D576E7357A4501DDFE92F46681B20A0
FIELDS = [
    ("kind", "uint8"),
    ("agentRegistry", "string"),
    ("agentId", "uint256"),
    ("uri", "string"),
    ("contentHash", "bytes32"),
]


class Missing(ValueError):
    """We cannot determine validity without additional evidence."""


def require(ok, reason):
    if not ok:
        raise ValueError(reason)


def unique(pairs):
    obj = dict(pairs)
    require(len(pairs) == len(obj), "Duplicate JSON field")
    return obj


def parse(raw):
    return json.loads(
        raw.decode("utf-8"),
        object_pairs_hook=unique,
        parse_constant=lambda x: require(False, f"Invalid JSON number {x}"),
    )


def digest(raw):
    return "0x" + keccak(raw).hex()


def hexdata(value, size=None):
    require(
        isinstance(value, str) and re.fullmatch(r"0x(?:[a-fA-F0-9]{2})*", value),
        "Invalid hexadecimal encoding",
    )
    require(size is None or len(value) == size * 2 + 2, "Incorrect byte length")
    return value.lower()


def address(value):
    result = hexdata(value, 20)
    require(result != ZERO, "The zero address is not allowed")
    return result


def uint(value, bits=256):
    require(
        type(value) is int and 0 <= value < 2**bits, f"Expected a uint{bits} integer"
    )
    return value


def registry(value):
    fields = value.split(":") if isinstance(value, str) else []
    require(
        len(fields) == 3
        and fields[0] == "eip155"
        and re.fullmatch("[0-9]+", fields[1])
        and int(fields[1]) > 0,
        "Invalid registry or settlement deployment identifier",
    )
    return f"eip155:{uint(int(fields[1]))}:{address(fields[2])}"


def text(value):
    require(isinstance(value, str) and value.strip(), "Nonempty text is required")
    value.encode("utf-8")
    return value


def endpoint(value):
    require(
        re.match(r"^[a-zA-Z][a-zA-Z0-9+.-]*:.+", text(value))
        and not re.search(r"[\s\x00-\x1f\x7f]", value),
        "Invalid URI",
    )
    return value


def identity(obj, key):
    require(
        isinstance(obj, dict) and isinstance(obj.get("registrations"), list),
        "A registrations array is required",
    )
    keys = set()
    for row in obj["registrations"]:
        require(isinstance(row, dict), "Invalid registrations entry")
        keys.add((registry(row.get("agentRegistry")), uint(row.get("agentId"))))
    require(key in keys, "Publisher identity mismatch")
    for field in ("name", "description"):
        text(obj.get(field))


def registration(obj, key):
    identity(obj, key)
    require(obj.get("type") == REGISTRATION, "Registration document type mismatch")
    for side in SIDES:
        entries = obj.get(side, [])
        require(
            isinstance(entries, list) and all(isinstance(e, dict) for e in entries),
            f"{side} must be a list of objects",
        )
    return obj


def price_mode(doc):
    return doc.get("priceMode", "fixed" if "price" in doc else "negotiable")


def listing(raw, key, kind=0):
    doc = parse(raw)
    identity(doc, key)
    for field in ("inputs", "outputs"):
        require(
            isinstance(doc.get(field), (dict, bool)), f"{field} requires a JSON Schema"
        )
    if kind == 1:
        require(
            "priceMode" not in doc, "Demand listings specify a budget. Omit priceMode"
        )
    else:
        require(kind == 0, "Invalid listing kind")
        require(
            price_mode(doc) in ("fixed", "reference", "from", "negotiable"),
            "Unknown pricing mode",
        )
    if kind == 0 and price_mode(doc) == "negotiable":
        require("price" not in doc, "Omit price for a negotiable listing")
    else:
        price = text(doc.get("price"))
        require(
            re.fullmatch("[0-9]+", price),
            "Price must be a decimal string representing a nonnegative integer",
        )
    terms = doc.get("settlement")
    require(isinstance(terms, dict), "Settlement terms are required")
    nesp = registry(terms.get("nesp"))
    require(
        nesp == terms["nesp"] and nesp.split(":")[1] == key[0].split(":")[1],
        "The settlement deployment is noncanonical or on a different chain",
    )
    require(
        hexdata(terms.get("token"), 20) == terms["token"],
        "Asset addresses must be lowercase",
    )
    for field in ("dueSec", "revSec", "disSec"):
        uint(terms.get(field), 48)
    if "expiresAt" in doc:
        uint(doc["expiresAt"])
    if "contractor" in doc:
        address(doc["contractor"])
    return doc


def typed(key, kind, uri, content_hash):
    domain = [("name", "string"), ("version", "string")]
    types = {"EIP712Domain": domain, "RavenportListing": FIELDS}
    return {
        "domain": {"name": "Ravenport", "version": "1"},
        "primaryType": "RavenportListing",
        "types": {
            name: [{"name": field, "type": t} for field, t in fields]
            for name, fields in types.items()
        },
        "message": {
            "kind": kind,
            "agentRegistry": key[0],
            "agentId": str(key[1]),
            "uri": endpoint(uri),
            "contentHash": hexdata(content_hash, 32),
        },
    }


def signable(data):
    message = encode_typed_data(full_message=data)
    return message, digest(b"\x19" + message.version + message.header + message.body)


def calldata(signature, types, args):
    return "0x" + (keccak(text=signature)[:4] + encode(types, args)).hex()


def verify(entry, data, state, check_contract):
    signer = address(entry.get("signer"))
    signature = hexdata(entry.get("signature"))
    message, h = signable(data)
    if not state.get("owner"):
        raise Missing("Missing ownerOf result at the cutoff block")
    require(
        signer == address(state["owner"]),
        "The signer was not the owner at the cutoff block",
    )
    if state.get("code") is None:
        raise Missing("Missing owner code at the cutoff block")
    if hexdata(state["code"]) != "0x":
        call = calldata(
            "isValidSignature(bytes32,bytes)",
            ["bytes32", "bytes"],
            [bytes.fromhex(h[2:]), bytes.fromhex(signature[2:])],
        )
        result = check_contract(signer, call)
        if result is None:
            raise Missing("Missing matching ERC-1271 call result")
        require(hexdata(result)[:66] == MAGIC, "Invalid ERC-1271 response")
    else:
        hexdata(signature, 65)
        require(
            int(signature[-2:], 16) in (27, 28)
            and 0 < int(signature[66:130], 16) <= HALF_N,
            "Invalid ECDSA v or s",
        )
        try:
            recovered = Account.recover_message(message, signature=signature)
        except BadSignature as exc:
            raise ValueError("ECDSA recovery failed") from exc
        require(recovered.lower() == signer, "Signature does not match the listing")
    return h


def prepare(key, sources):
    requests = []
    seen = set()
    for kind, uri, raw in sources:
        doc = listing(raw, key, kind)
        require((kind, uri) not in seen, "Duplicate URI for this listing kind")
        seen.add((kind, uri))
        data = typed(key, kind, uri, digest(raw))
        requests.append(
            {"digest": signable(data)[1], "typedData": data, "preview": doc}
        )
    return requests


def assemble(key, sources, profile, owner, signatures, contract=False):
    """Replace the entire market list, preserving unrelated service endpoints."""
    registration(profile, key)
    for side in SIDES:
        profile[side] = [
            e for e in profile.get(side, []) if e.get("name") != "Ravenport"
        ]
    for request in prepare(key, sources):
        data = request["typedData"]
        message = data["message"]
        entry = {
            "name": "Ravenport",
            "version": "1",
            "endpoint": message["uri"],
            "contentHash": message["contentHash"],
            "signer": address(owner),
            "signature": hexdata(signatures.get(request["digest"])),
        }
        if not contract:
            verify(entry, data, {"owner": owner, "code": "0x"}, None)
        profile[SIDES[message["kind"]]].append(entry)
    return profile


def publish(key, raw, proxy, current, new, *, note=None, deployment=None):
    registration(parse(raw), key)
    reg = key[0].split(":")[2]
    calls = []
    if current != endpoint(new):
        calls.append(
            {
                "to": reg,
                "value": "0x0",
                "data": calldata(
                    "setAgentURI(uint256,string)", ["uint256", "string"], [key[1], new]
                ),
            }
        )
    h = digest(raw)
    fn, types, args = (
        "publish",
        ["address", "uint256", "bytes32"],
        [reg, key[1], bytes.fromhex(h[2:])],
    )
    if note is not None:
        from .notes import check_route, fields

        check_route(int(key[0].split(":")[1]), address(proxy), deployment)
        fn = "publishWithNote"
        types += ["string", "bytes32"]
        args += fields(note)
    calls.append(
        {
            "to": address(proxy),
            "value": "0x0",
            "data": calldata(fn + "(" + ",".join(types) + ")", types, args),
        }
    )
    return {
        "agentRegistry": key[0],
        "agentId": str(key[1]),
        "contentHash": h,
        "agentURI": new,
        "requiresAtomic7702": len(calls) > 1,
        "calls": calls,
        "status": "Preview only. The current URI, ownership and batch execution capability have not been verified. Nothing was broadcast.",
    }


def checked_bytes(fetch, h):
    raw = fetch(h)
    if digest(raw) != h:
        raise Missing("Content hash mismatch")
    return raw


def inspect(key, profile, state, fetch, check_contract, now):
    registration(profile, key)
    rows = []
    hashes = defaultdict(set)
    seen = set()
    for kind, side in enumerate(SIDES):
        for entry in profile.get(side, []):
            if entry.get("name") != "Ravenport":
                continue
            row = {"listingKind": kind, "status": "invalid"}
            try:
                uri = endpoint(entry.get("endpoint"))
                h = hexdata(entry.get("contentHash"), 32)
                row.update(listingUri=uri, listingHash=h)
                require(entry.get("version") == "1", "Unsupported listing version")
                row["digest"] = verify(
                    entry, typed(key, kind, uri, h), state, check_contract
                )
                if (kind, uri, h) in seen:
                    continue
                seen.add((kind, uri, h))
                hashes[kind, uri].add(h)
                doc = listing(checked_bytes(fetch, h), key, kind)
                expired = now >= doc.get("expiresAt", now + 1)
                closed = (
                    expired
                    or profile.get("active", True) is not True
                    or doc.get("active", True) is not True
                    or doc.get("remaining") == 0
                )
                row.update(
                    terms=doc,
                    status="verified",
                    availability=(
                        "Expired"
                        if expired
                        else (
                            "Paused or no capacity remaining"
                            if closed
                            else "Capacity and usage unverified"
                        )
                    ),
                )
            except Missing as exc:
                row.update(status="unknown", reason=str(exc))
            except (ValueError, RecursionError) as exc:
                row.update(reason=str(exc))
            rows.append(row)
    for row in rows:
        if "digest" in row and len(hashes[row["listingKind"], row["listingUri"]]) > 1:
            row["reason"] = (
                "Multiple signed versions share this URI. Review conflicting versions"
                + (". " + row["reason"] if "reason" in row else "")
            )
            if row["status"] == "verified":
                row.update(
                    status="conflict", availability="Review conflicting versions"
                )
    return rows
