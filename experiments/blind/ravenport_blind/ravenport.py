"""Ravenport contract surface from SPEC §2.2, §3, §5 and negotiation §4: typed data, calldata, events, placeOrder model."""

from . import abi, eip712
from .abi import keccak256
from .sig import is_valid_signature_now

ZERO_ADDRESS = "0x" + "00" * 20
ZERO_BYTES32 = "0x" + "00" * 32
ROLE_CLIENT, ROLE_CONTRACTOR = 0, 1
KIND_SERVICE, KIND_DEMAND = 0, 1

AGENT_ORDER_AUTH = eip712.StructType("AgentOrderAuth", (
    ("uint8", "role"), ("address", "identityRegistry"), ("uint256", "agentId"), ("address", "nesp"),
    ("address", "client"), ("address", "contractor"), ("address", "tokenAddr"), ("uint48", "dueSec"),
    ("uint48", "revSec"), ("uint48", "disSec"), ("uint8", "listingKind"), ("string", "listingUri"),
    ("bytes32", "listingHash"), ("bytes32", "nonce"),
))
RAVENPORT_LISTING = eip712.StructType("RavenportListing", (
    ("uint8", "kind"), ("string", "agentRegistry"), ("uint256", "agentId"), ("string", "uri"), ("bytes32", "contentHash"),
))
RAVENPORT_DEAL = eip712.StructType("RavenportDeal", (
    ("bytes32", "offerId"), ("uint8", "listingKind"), ("string", "listingUri"), ("bytes32", "listingHash"),
    ("uint256", "chainId"), ("address", "nesp"), ("address", "tokenAddr"), ("uint256", "price"), ("uint48", "dueSec"),
    ("uint48", "revSec"), ("uint48", "disSec"), ("address", "client"), ("address", "contractor"),
    ("string", "clientAgentRegistry"), ("uint256", "clientAgentId"), ("string", "contractorAgentRegistry"),
    ("uint256", "contractorAgentId"), ("bytes32", "taskHash"), ("uint64", "expiresAt"),
))
LISTING_DOMAIN = {"name": "Ravenport", "version": "1"}  # SPEC §3; negotiation §4 reuses it for RavenportDeal


def auth_domain(chain_id: int, proxy: str) -> dict:
    return {"name": "Ravenport", "version": "1", "chainId": chain_id, "verifyingContract": proxy}


def auth_digest(chain_id: int, proxy: str, auth: dict) -> bytes:
    return eip712.digest(auth_domain(chain_id, proxy), AGENT_ORDER_AUTH, auth)


def listing_digest(listing: dict) -> bytes:
    return eip712.digest(LISTING_DOMAIN, RAVENPORT_LISTING, listing)


def deal_digest(deal: dict) -> bytes:
    return eip712.digest(LISTING_DOMAIN, RAVENPORT_DEAL, deal)


ORDER_PARAMS = "(address,address,uint48,uint48,uint48)"
AGENT_SLOT = "(address,uint256,bytes32,bytes)"
LISTING_REF = "(uint8,string,bytes32)"
AUTH_TUPLE = "(" + ",".join(t for t, _ in AGENT_ORDER_AUTH.fields) + ")"

FUNCTIONS = {
    "placeOrder": f"placeOrder({ORDER_PARAMS},{AGENT_SLOT},{AGENT_SLOT},{LISTING_REF},uint256)",
    "revokeAuth": "revokeAuth(address,uint256,bytes32)",
    "nesp": "nesp()",
    "owner": "owner()",
    "usedNonce": "usedNonce(address,uint256,bytes32)",
    "authDigest": f"authDigest({AUTH_TUPLE})",
    "eip712Domain": "eip712Domain()",
    "isValidSignature": "isValidSignature(bytes32,bytes)",
}
EVENTS = {
    "OrderPlaced": "OrderPlaced(uint256,uint256,uint256,address,address,address,address,address,address,address,uint8,string,bytes32)",
    "AuthRevoked": "AuthRevoked(address,uint256,bytes32)",
    "Upgraded": "Upgraded(address)",
    "OwnershipTransferred": "OwnershipTransferred(address,address)",
}
ORDER_PLACED_DATA = ["address"] * 7 + ["uint8", "string", "bytes32"]
ERRORS = ["ErrBadListingKind", "ErrListingOwnerMissing", "ErrSameAgent", "ErrBadAuth", "ErrNonceUsed",
          "ErrNotAgentOwner", "ErrValueMismatch", "ErrTransferMismatch"]
ERC1271_MAGIC = "0x1626ba7e"
STORAGE_NAMESPACE = "ravenport.storage.Ravenport"


def topic(signature: str) -> str:
    return "0x" + keccak256(signature.encode()).hex()


def erc7201_slot(namespace: str) -> str:
    base = int.from_bytes(keccak256(namespace.encode()), "big") - 1
    slot = int.from_bytes(keccak256(abi.word(base)), "big") & ~0xFF
    return "0x" + slot.to_bytes(32, "big").hex()


def constants() -> dict:
    return {
        "agentOrderAuthEncodeType": AGENT_ORDER_AUTH.encode_type(),
        "AGENT_ORDER_AUTH_TYPEHASH": "0x" + AGENT_ORDER_AUTH.type_hash().hex(),
        "ravenportListingEncodeType": RAVENPORT_LISTING.encode_type(),
        "ravenportListingTypeHash": "0x" + RAVENPORT_LISTING.type_hash().hex(),
        "ravenportDealEncodeType": RAVENPORT_DEAL.encode_type(),
        "ravenportDealTypeHash": "0x" + RAVENPORT_DEAL.type_hash().hex(),
        "listingDomainSeparator": "0x" + eip712.domain_separator(LISTING_DOMAIN).hex(),
        "selectors": {n: {"signature": s, "selector": "0x" + abi.selector(s).hex()} for n, s in FUNCTIONS.items()},
        "events": {n: {"signature": s, "topic0": topic(s)} for n, s in EVENTS.items()},
        "errors": {n: {"signature": f"{n}()", "selector": "0x" + abi.selector(f"{n}()").hex()} for n in ERRORS},
        "erc1271MagicValue": ERC1271_MAGIC,
        "erc7201": {"namespace": STORAGE_NAMESPACE, "slot": erc7201_slot(STORAGE_NAMESPACE)},
    }


def _bytes(h: str) -> bytes:
    return bytes.fromhex(h[2:])


def place_order_calldata(args: dict) -> str:
    o, l = args["order"], args["listing"]

    def slot(s):
        return (s["identityRegistry"], s["agentId"], s["nonce"], _bytes(s["signature"]))

    values = [(o["contractor"], o["tokenAddr"], o["dueSec"], o["revSec"], o["disSec"]),
              slot(args["clientAgent"]), slot(args["contractorAgent"]), (l["kind"], l["uri"], l["contentHash"]), args["amount"]]
    types = [ORDER_PARAMS, AGENT_SLOT, AGENT_SLOT, LISTING_REF, "uint256"]
    return "0x" + (abi.selector(FUNCTIONS["placeOrder"]) + abi.encode(types, values)).hex()


def call(name: str, types: list[str], values: list) -> str:
    return "0x" + (abi.selector(FUNCTIONS[name]) + abi.encode(types, values)).hex()


def auth_digest_calldata(auth: dict) -> str:
    return call("authDigest", [AUTH_TUPLE], [tuple(auth[n] for _, n in AGENT_ORDER_AUTH.fields)])


def eip712_domain_returndata(chain_id: int, proxy: str) -> str:
    types = ["bytes1", "string", "string", "uint256", "address", "bytes32", "uint256[]"]
    return "0x" + abi.encode(types, [b"\x0f", "Ravenport", "1", chain_id, proxy, ZERO_BYTES32, []]).hex()


def auth_message(role: int, slot: dict, client: str, nesp: str, order: dict, listing: dict) -> dict:
    """The AgentOrderAuth that §5.4 step 3 rebuilds for one filled slot."""
    return {
        "role": role, "identityRegistry": slot["identityRegistry"], "agentId": slot["agentId"], "nesp": nesp,
        "client": client, "contractor": order["contractor"], "tokenAddr": order["tokenAddr"],
        "dueSec": order["dueSec"], "revSec": order["revSec"], "disSec": order["disSec"],
        "listingKind": listing["kind"], "listingUri": listing["uri"], "listingHash": listing["contentHash"],
        "nonce": slot["nonce"],
    }


def is_filled(slot: dict) -> bool:
    return slot["identityRegistry"].lower() != ZERO_ADDRESS


def order_placed_log(proxy: str, order_id: int, nesp: str, sender: str, args: dict, owners: dict) -> dict:
    """§5.7. `owners` maps "client"/"contractor" to the ownerOf result used for that filled slot."""
    cs, ks, l = args["clientAgent"], args["contractorAgent"], args["listing"]
    cf, kf = is_filled(cs), is_filled(ks)
    data = abi.encode(ORDER_PLACED_DATA, [
        nesp, sender, args["order"]["contractor"],
        cs["identityRegistry"] if cf else ZERO_ADDRESS, ks["identityRegistry"] if kf else ZERO_ADDRESS,
        owners["client"] if cf else ZERO_ADDRESS, owners["contractor"] if kf else ZERO_ADDRESS,
        l["kind"], l["uri"], l["contentHash"],
    ])
    return {
        "address": proxy,
        "topics": [topic(EVENTS["OrderPlaced"])] + ["0x" + abi.word(x).hex() for x in
                                                    (order_id, cs["agentId"] if cf else 0, ks["agentId"] if kf else 0)],
        "data": "0x" + data.hex(),
    }


def place_order(chain, sender: str, value: int, args: dict, next_order_id: int) -> dict:
    """Executable reading of §5.4 steps 1-5. Token transfers are assumed exact; ErrTransferMismatch is not modelled."""
    order, listing, amount = args["order"], args["listing"], args["amount"]
    slots = ((ROLE_CLIENT, "client", args["clientAgent"]), (ROLE_CONTRACTOR, "contractor", args["contractorAgent"]))
    if listing["kind"] not in (KIND_SERVICE, KIND_DEMAND):
        return {"revert": "ErrBadListingKind"}
    if not is_filled(args["contractorAgent"] if listing["kind"] == KIND_SERVICE else args["clientAgent"]):
        return {"revert": "ErrListingOwnerMissing"}
    cs, ks = args["clientAgent"], args["contractorAgent"]
    if is_filled(cs) and is_filled(ks) and (cs["identityRegistry"].lower(), cs["agentId"]) == (ks["identityRegistry"].lower(), ks["agentId"]):
        return {"revert": "ErrSameAgent"}
    owners, consumed = {}, []
    for role, side, slot in slots:
        if not is_filled(slot):
            continue
        owner = chain.owner_of(chain.chain_id, slot["identityRegistry"], slot["agentId"])
        if owner is None:
            return {"revert": "ownerOf call failed"}
        auth = auth_message(role, slot, sender, chain.nesp, order, listing)
        if not is_valid_signature_now(chain, chain.chain_id, owner, auth_digest(chain.chain_id, chain.proxy, auth), _bytes(slot["signature"])):
            return {"revert": "ErrBadAuth"}
        if chain.is_used(chain.chain_id, slot["identityRegistry"], slot["agentId"], slot["nonce"]):
            return {"revert": "ErrNonceUsed"}
        owners[side] = owner
        consumed.append(f"{slot['identityRegistry'].lower()}:{slot['agentId']}:{slot['nonce'].lower()}")
    if amount == 0:
        if value != 0:
            return {"revert": "ErrValueMismatch"}
        nesp_call = "createOrderFor"
    elif order["tokenAddr"].lower() == ZERO_ADDRESS:
        if value != amount:
            return {"revert": "ErrValueMismatch"}
        nesp_call = "createAndDepositFor{value: amount}"
    else:
        if value != 0:
            return {"revert": "ErrValueMismatch"}
        nesp_call = "createAndDepositFor"
    return {
        "nespCall": nesp_call,
        "nespClient": sender,
        "consumedNonces": consumed,
        "orderPlaced": order_placed_log(chain.proxy, next_order_id, chain.nesp, sender, args, owners),
    }
