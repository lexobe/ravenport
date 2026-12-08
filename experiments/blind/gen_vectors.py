"""Builds vectors.json. Digests and calldata come from ravenport_blind; every `expect` block is written by hand from the spec."""

import hashlib
import json
from pathlib import Path

from ravenport_blind import factgraph, negotiation
from ravenport_blind import ravenport as rp
from ravenport_blind.abi import encode, keccak256
from ravenport_blind.chain import FakeChain, agent_key
from ravenport_blind.jsonio import to_json
from ravenport_blind.sig import SECP256K1_N, address_of, sign

HERE = Path(__file__).resolve().parent
REPO = HERE.parent.parent
MAX48, MAX64, MAX256 = 2**48 - 1, 2**64 - 1, 2**256 - 1


def key(label: str) -> bytes:
    return keccak256(f"ravenport-blind:key:{label}".encode())


def addr(label: str) -> str:
    return "0x" + keccak256(f"ravenport-blind:addr:{label}".encode())[12:].hex()


def h(label: str) -> str:
    return "0x" + keccak256(label.encode()).hex()


def hx(b: bytes) -> str:
    return "0x" + b.hex()


CHAIN_ID = 8453
PROXY, NESP, TOKEN = addr("ravenportProxy"), addr("nesp"), addr("usdc")
REGISTRY = "0x8004A169FB4a3325136EB29fA0ceB6D2e539a432"  # SPEC §8, checksummed as printed there
REG = REGISTRY.lower()
SAFE = addr("safe")  # contract owner: approves listed digests through ERC-1271
KEYS = {n: key(n) for n in ("clientWallet", "contractorWallet", "clientOwner", "contractorOwner", "zeroOwner",
                            "maxOwner", "delegated7702", "stranger", "otherWallet")}
A = {n: address_of(k) for n, k in KEYS.items()}
AGENTS = {7: A["clientOwner"], 22: A["contractorOwner"], 23: SAFE, 24: A["delegated7702"], 0: A["zeroOwner"],
          MAX256: A["maxOwner"], 9: A["stranger"]}
DOC = b'{"registrations":[{"agentRegistry":"eip155:8453:0x8004a169fb4a3325136eb29fa0ceb6d2e539a432","agentId":"22"}]}'
DOC_HASH = hx(keccak256(DOC))


def base_chain() -> FakeChain:
    return FakeChain(CHAIN_ID, PROXY, NESP, {agent_key(REG, i): o for i, o in AGENTS.items()},
                     {SAFE: set(), A["delegated7702"]: set()}, set())


# ---------------------------------------------------------------- EIP-712 messages

def auth_vectors() -> list[dict]:
    base = {"role": 1, "identityRegistry": REGISTRY, "agentId": 22, "nesp": NESP, "client": A["clientWallet"],
            "contractor": A["contractorWallet"], "tokenAddr": TOKEN, "dueSec": 86400, "revSec": 172800, "disSec": 259200,
            "listingKind": 0, "listingUri": "https://agent.example/svc-translate.json", "listingHash": DOC_HASH,
            "nonce": h("nonce-1")}
    cases = [
        ("service-contractor-erc20", {}, "contractorOwner"),
        ("service-client-role0", {"role": 0, "agentId": 7}, "clientOwner"),
        ("agentId-zero", {"agentId": 0}, "zeroOwner"),
        ("empty-listing-uri", {"listingUri": ""}, "contractorOwner"),
        ("max-uint48-windows-max-agentId", {"agentId": MAX256, "dueSec": MAX48, "revSec": MAX48, "disSec": MAX48}, "maxOwner"),
        ("eth-order-zero-windows", {"tokenAddr": rp.ZERO_ADDRESS, "dueSec": 0, "revSec": 0, "disSec": 0}, "contractorOwner"),
        ("demand-unicode-uri", {"listingKind": 1, "listingUri": "https://例子.example/需求-42.json"}, "contractorOwner"),
        ("contract-account-signer", {"agentId": 23}, None),
    ]
    out = []
    for name, patch, signer in cases:
        msg = {**base, **patch}
        digest = rp.auth_digest(CHAIN_ID, PROXY, msg)
        v = {"name": name, "domain": rp.auth_domain(CHAIN_ID, PROXY), "message": msg,
             "domainSeparator": hx(rp.eip712.domain_separator(rp.auth_domain(CHAIN_ID, PROXY))),
             "structHash": hx(rp.AGENT_ORDER_AUTH.hash_struct(msg)), "digest": hx(digest),
             "authDigestCalldata": rp.auth_digest_calldata(msg)}
        if signer:
            v |= {"signer": A[signer], "signerPrivateKey": hx(KEYS[signer]), "signature": hx(sign(KEYS[signer], digest))}
        else:
            sig = bytes.fromhex("01" * 7)  # opaque bytes a contract wallet might use; ECDSA cannot parse them
            v |= {"signer": SAFE, "signature": hx(sig), "erc1271": {
                "calldata": rp.call("isValidSignature", ["bytes32", "bytes"], [digest, sig]),
                "expectedReturn": "0x" + bytes.fromhex(rp.ERC1271_MAGIC[2:]).ljust(32, b"\0").hex()}}
        out.append(to_json(v))
    return out


def listing_vectors() -> list[dict]:
    base = {"kind": 0, "agentRegistry": f"eip155:8453:{REGISTRY}", "agentId": 22,
            "uri": "https://agent.example/svc-translate.json", "contentHash": DOC_HASH}
    cases = [
        ("service-checksummed-registry", {}, "contractorOwner"),
        ("service-lowercase-registry", {"agentRegistry": f"eip155:8453:{REG}"}, "contractorOwner"),
        ("demand-agentId-zero-empty-uri", {"kind": 1, "agentId": 0, "uri": ""}, "zeroOwner"),
        ("max-agentId", {"agentId": MAX256}, "maxOwner"),
        ("empty-agentRegistry", {"agentRegistry": ""}, "contractorOwner"),
    ]
    out = []
    for name, patch, signer in cases:
        msg = {**base, **patch}
        digest = rp.listing_digest(msg)
        out.append(to_json({"name": name, "domain": rp.LISTING_DOMAIN, "message": msg,
                            "structHash": hx(rp.RAVENPORT_LISTING.hash_struct(msg)), "digest": hx(digest),
                            "signer": A[signer], "signature": hx(sign(KEYS[signer], digest))}))
    return out


def agent_json(agent_id: int, registry: str = f"eip155:8453:{REGISTRY}") -> dict:
    return {"agentRegistry": registry, "agentId": str(agent_id)}


def terms(**patch) -> dict:
    t = {"nesp": f"eip155:{CHAIN_ID}:{NESP}", "token": TOKEN, "price": "1000000", "dueSec": 86400, "revSec": 172800,
         "disSec": 259200, "client": A["clientWallet"], "contractor": A["contractorWallet"],
         "clientAgent": agent_json(7), "contractorAgent": agent_json(22)}
    return t | patch


SERVICE = {"kind": 0, "uri": "https://agent.example/svc-translate.json", "contentHash": DOC_HASH}
DEMAND = {"kind": 1, "uri": "https://buyer.example/demand-42.json", "contentHash": h("demand-42")}


def unsigned_offer(label: str, frm, t: dict, listing: dict, expires_at: int, **extra) -> dict:
    return {"type": "ravenport.offer", "id": h(label), "from": frm, "listing": listing, "terms": t,
            "expiresAt": expires_at, **extra}


def deal_digest_of(offer: dict) -> bytes:
    return rp.deal_digest(negotiation.deal_values(negotiation.parse_message({**offer, "dealSig": "0x"})))


def seller_auth(offer: dict, nonce_label: str, signer_key: bytes | None, chain: FakeChain | None = None) -> dict:
    parsed = negotiation.parse_message({**offer, "dealSig": "0x"})
    digest = rp.auth_digest(CHAIN_ID, PROXY, negotiation.seller_auth_values(parsed, h(nonce_label)))
    if signer_key is None:  # contract owner: approve the digest on the fake chain, send opaque bytes
        chain.contracts[SAFE].add(hx(digest))
        return {"nonce": h(nonce_label), "signature": "0x" + "ab" * 3}
    return {"nonce": h(nonce_label), "signature": hx(sign(signer_key, digest))}


def deal_sig(offer: dict, signer_key: bytes | None, chain: FakeChain | None = None) -> str:
    try:
        digest = deal_digest_of(offer)
    except negotiation.Malformed:
        return "0x" + "00" * 65  # the offer is rejected before its signature is read
    if signer_key is None:
        chain.contracts[SAFE].add(hx(digest))
        return "0x"
    return hx(sign(signer_key, digest))


def deal_vectors() -> list[dict]:
    cases = [
        ("service-both-agents-taskHash", unsigned_offer("deal-1", agent_json(7), terms(), SERVICE, 1767225600, taskHash=h("task-1"))),
        ("service-no-client-agent-no-taskHash", unsigned_offer("deal-2", None, terms(clientAgent=None), SERVICE, 1767225600)),
        ("max-values", unsigned_offer("deal-3", agent_json(7), terms(price=str(MAX256), dueSec=MAX48, revSec=MAX48, disSec=MAX48,
                                                                     contractorAgent=agent_json(MAX256)), SERVICE, MAX64)),
        ("demand-no-contractor-agent-unicode-uri", unsigned_offer(
            "deal-4", None, terms(contractorAgent=None, token=rp.ZERO_ADDRESS, dueSec=0, revSec=0, disSec=0),
            DEMAND | {"uri": "https://例子.example/需求-42.json"}, 1767225600)),
        ("lowercase-registry-string", unsigned_offer("deal-5", agent_json(7, f"eip155:8453:{REG}"),
                                                     terms(clientAgent=agent_json(7, f"eip155:8453:{REG}")), SERVICE, 1767225600)),
    ]
    out = []
    for name, offer in cases:
        deal = negotiation.deal_values(negotiation.parse_message({**offer, "dealSig": "0x"}))
        digest = rp.deal_digest(deal)
        out.append({"name": name, "offer": offer, "deal": to_json(deal), "structHash": hx(rp.RAVENPORT_DEAL.hash_struct(deal)),
                    "digest": hx(digest), "signatures": {"clientWallet": hx(sign(KEYS["clientWallet"], digest))}})
    return out


# ---------------------------------------------------------------- placeOrder

def slot(agent_id: int, nonce_label: str, signature: str = "0x", registry: str = REGISTRY) -> dict:
    return {"identityRegistry": registry, "agentId": agent_id, "nonce": h(nonce_label), "signature": signature}


EMPTY_SLOT = {"identityRegistry": rp.ZERO_ADDRESS, "agentId": 0, "nonce": rp.ZERO_BYTES32, "signature": "0x"}


def signed(args: dict, sender: str, signers: dict, chain: FakeChain, *, proxy: str = PROXY, client: str | None = None) -> dict:
    """Fill each named slot's signature: signers maps "client"/"contractor" to a key, or None for the SAFE contract."""
    for side, k in signers.items():
        s = args[f"{side}Agent"]
        msg = rp.auth_message(rp.ROLE_CLIENT if side == "client" else rp.ROLE_CONTRACTOR, s, client or sender, NESP,
                              args["order"], args["listing"])
        digest = rp.auth_digest(CHAIN_ID, proxy, msg)
        if k is None:
            chain.contracts[SAFE].add(hx(digest))
            s["signature"] = "0x" + "cd" * 5
        else:
            s["signature"] = hx(sign(k, digest))
    return args


def malleate(sig_hex: str) -> str:
    b = bytes.fromhex(sig_hex[2:])
    s = SECP256K1_N - int.from_bytes(b[32:64], "big")
    return hx(b[:32] + s.to_bytes(32, "big") + bytes([55 - b[64]]))  # v: 27 <-> 28


def place_order_cases() -> list[tuple]:
    """(name, sender, value, args builder, chain patch, expected outcome written from §5.4)."""
    sender = A["clientWallet"]
    order = {"contractor": A["contractorWallet"], "tokenAddr": TOKEN, "dueSec": 86400, "revSec": 172800, "disSec": 259200}

    def args(client_slot=None, contractor_slot=None, listing=SERVICE, amount=1_000_000, **order_patch):
        return {"order": order | order_patch, "clientAgent": client_slot or dict(EMPTY_SLOT),
                "contractorAgent": contractor_slot or dict(EMPTY_SLOT), "listing": dict(listing), "amount": amount}

    both = {"client": KEYS["clientOwner"], "contractor": KEYS["contractorOwner"]}
    ok_erc20 = {"nespCall": "createAndDepositFor"}
    return [
        ("ok-service-both-agents-erc20", 0, lambda c: signed(args(slot(7, "c1"), slot(22, "k1")), sender, both, c), ok_erc20),
        ("ok-unfilled-client-slot-with-junk", 0, lambda c: signed(args(
            {"identityRegistry": rp.ZERO_ADDRESS, "agentId": 999, "nonce": h("junk"), "signature": "0x" + "ee" * 65},
            slot(22, "k2")), sender, {"contractor": KEYS["contractorOwner"]}, c), ok_erc20),
        ("ok-demand-unfilled-contractor-amount0", 0, lambda c: signed(args(slot(7, "c3"), None, DEMAND, 0), sender,
                                                                      {"client": KEYS["clientOwner"]}, c), {"nespCall": "createOrderFor"}),
        ("ok-eth-order", 10**18, lambda c: signed(args(None, slot(22, "k4"), amount=10**18, tokenAddr=rp.ZERO_ADDRESS), sender,
                                                  {"contractor": KEYS["contractorOwner"]}, c), {"nespCall": "createAndDepositFor{value: amount}"}),
        ("ok-agentId-zero-filled", 0, lambda c: signed(args(None, slot(0, "k5")), sender, {"contractor": KEYS["zeroOwner"]}, c), ok_erc20),
        ("ok-contract-account-owner", 0, lambda c: signed(args(None, slot(23, "k6")), sender, {"contractor": None}, c), ok_erc20),
        ("ok-max-uint48-zero-windows-mix", 0, lambda c: signed(args(None, slot(MAX256, "k7"), dueSec=MAX48, revSec=0, disSec=MAX48),
                                                               sender, {"contractor": KEYS["maxOwner"]}, c), ok_erc20),
        ("revert-kind-2-also-owner-missing", 0, lambda c: args(listing=SERVICE | {"kind": 2}), {"revert": "ErrBadListingKind"}),
        ("revert-service-without-contractor-slot", 0, lambda c: signed(args(slot(7, "c9")), sender, {"client": KEYS["clientOwner"]}, c),
         {"revert": "ErrListingOwnerMissing"}),
        ("revert-same-agent-different-case", 0, lambda c: args(slot(22, "s1", registry=REG), slot(22, "s2")), {"revert": "ErrSameAgent"}),
        ("revert-signed-by-wallet-not-owner", 0, lambda c: signed(args(None, slot(22, "k10")), sender,
                                                                   {"contractor": KEYS["contractorWallet"]}, c), {"revert": "ErrBadAuth"}),
        ("revert-auth-for-another-client", 0, lambda c: signed(args(None, slot(22, "k11")), sender,
                                                               {"contractor": KEYS["contractorOwner"]}, c, client=A["otherWallet"]),
         {"revert": "ErrBadAuth"}),
        ("revert-auth-for-another-proxy", 0, lambda c: signed(args(None, slot(22, "k12")), sender,
                                                              {"contractor": KEYS["contractorOwner"]}, c, proxy=addr("otherProxy")),
         {"revert": "ErrBadAuth"}),
        ("revert-high-s-signature", 0, lambda c: _patch_sig(signed(args(None, slot(22, "k13")), sender,
                                                                   {"contractor": KEYS["contractorOwner"]}, c), "contractor", malleate),
         {"revert": "ErrBadAuth"}),
        ("revert-v-0-or-1", 0, lambda c: _patch_sig(signed(args(None, slot(22, "k14")), sender, {"contractor": KEYS["contractorOwner"]}, c),
                                                    "contractor", lambda s: s[:-2] + f"{int(s[-2:], 16) - 27:02x}"), {"revert": "ErrBadAuth"}),
        ("revert-7702-owner-ecdsa", 0, lambda c: signed(args(None, slot(24, "k15")), sender, {"contractor": KEYS["delegated7702"]}, c),
         {"revert": "ErrBadAuth"}),
        ("revert-nonce-used", 0, lambda c: _use(c, 22, "k16") or signed(args(None, slot(22, "k16")), sender,
                                                                         {"contractor": KEYS["contractorOwner"]}, c), {"revert": "ErrNonceUsed"}),
        ("revert-client-nonce-used-and-contractor-bad-sig", 0, lambda c: _use(c, 7, "c17") or signed(
            args(slot(7, "c17"), slot(22, "k17")), sender, {"client": KEYS["clientOwner"], "contractor": KEYS["stranger"]}, c),
         {"revert": "ErrNonceUsed"}),
        ("revert-amount0-with-value", 1, lambda c: signed(args(None, slot(22, "k18"), amount=0), sender,
                                                          {"contractor": KEYS["contractorOwner"]}, c), {"revert": "ErrValueMismatch"}),
        ("revert-erc20-with-value", 1, lambda c: signed(args(None, slot(22, "k19")), sender, {"contractor": KEYS["contractorOwner"]}, c),
         {"revert": "ErrValueMismatch"}),
        ("revert-eth-value-short", 10**18 - 1, lambda c: signed(args(None, slot(22, "k20"), amount=10**18, tokenAddr=rp.ZERO_ADDRESS),
                                                                sender, {"contractor": KEYS["contractorOwner"]}, c), {"revert": "ErrValueMismatch"}),
        ("revert-unknown-agent", 0, lambda c: args(None, slot(77, "k21")), {"revert": "ownerOf call failed"}),
    ]


def _patch_sig(args: dict, side: str, f) -> dict:
    args[f"{side}Agent"]["signature"] = f(args[f"{side}Agent"]["signature"])
    return args


def _use(chain: FakeChain, agent_id: int, nonce_label: str) -> None:
    chain.used_nonces.add(f"{agent_key(REG, agent_id)}:{h(nonce_label)}")


def place_order_vectors() -> list[dict]:
    out = []
    for name, value, build, expect in place_order_cases():
        chain = base_chain()
        a = build(chain)
        out.append({"name": name, "chain": chain.to_json(), "msgSender": A["clientWallet"], "msgValue": str(value),
                    "nextOrderId": "1", "args": to_json(a), "calldata": rp.place_order_calldata(a),
                    "expect": expect, "result": rp.place_order(chain, A["clientWallet"], value, a, 1)})
    return out


def misc_calldata_vectors() -> dict:
    nonce = h("revoke-1")
    revoked = encode(["bytes32"], [nonce])
    return {
        "revokeAuth": {"args": {"identityRegistry": REGISTRY, "agentId": "22", "nonce": nonce},
                       "calldata": rp.call("revokeAuth", ["address", "uint256", "bytes32"], [REGISTRY, 22, nonce]),
                       "authRevokedLog": {"address": PROXY, "topics": [rp.topic(rp.EVENTS["AuthRevoked"]), hx(encode(["address"], [REGISTRY])),
                                                                       hx(encode(["uint256"], [22]))], "data": hx(revoked)}},
        "usedNonce": {"args": {"identityRegistry": REGISTRY, "agentId": "0", "nonce": nonce},
                      "calldata": rp.call("usedNonce", ["address", "uint256", "bytes32"], [REGISTRY, 0, nonce])},
        "eip712Domain": {"chainId": str(CHAIN_ID), "proxy": PROXY, "returndata": rp.eip712_domain_returndata(CHAIN_ID, PROXY)},
    }


# ---------------------------------------------------------------- negotiation

def negotiation_vectors() -> list[dict]:
    scenarios = []

    def scenario(name, chain, steps, final):
        scenarios.append({"name": name, "chain": chain.to_json(),
                          "steps": [{"now": n, "message": m, "expect": {"effective": e, "reason": r}} for n, m, e, r in steps],
                          "expectStates": {h(k): v for k, v in final.items()}})

    def accept(label, reply_label, frm, offer, k, chain=None, auth=None, **extra):
        msg = {"type": "ravenport.accept", "id": h(label), "replyTo": h(reply_label), "from": frm, "dealSig": deal_sig(offer, k, chain)}
        return msg | ({"auth": auth} if auth else {}) | extra

    def finish(offer, k, chain=None, auth=None):
        return offer | {"dealSig": deal_sig(offer, k, chain)} | ({"auth": auth} if auth else {})

    co, ko = KEYS["clientOwner"], KEYS["contractorOwner"]

    c = base_chain()
    o1 = unsigned_offer("s1-o1", agent_json(7), terms(), SERVICE, 2000, taskHash=h("task"))
    placed = {"type": "ravenport.placed", "id": h("s1-p"), "replyTo": h("s1-o1"), "from": agent_json(7), "orderId": "1", "txHash": h("tx")}
    scenario("service-offer-accept-placed", c, [
        (100, finish(o1, co), True, "ok"),
        (110, placed, False, "offerNotClosed"),
        (120, accept("s1-a", "s1-o1", agent_json(22), o1, ko, auth=seller_auth(o1, "s1-n", ko)), True, "ok"),
        (130, placed | {"id": h("s1-p2")}, True, "ok"),
    ], {"s1-o1": "closed"})

    c = base_chain()
    o1 = unsigned_offer("s2-o1", agent_json(7), terms(), SERVICE, 2000)
    o2 = unsigned_offer("s2-o2", agent_json(22), terms(price="900000"), SERVICE, 2000, replyTo=h("s2-o1"))
    scenario("counter-offer-then-accept", c, [
        (100, finish(o1, co), True, "ok"),
        (110, finish(o2, ko, auth=seller_auth(o2, "s2-n", ko)), True, "ok"),
        (120, accept("s2-a", "s2-o2", agent_json(7), o2, co), True, "ok"),
    ], {"s2-o1": "valid", "s2-o2": "closed"})

    c = base_chain()
    o1 = unsigned_offer("s3-o1", agent_json(7), terms(), SERVICE, 2000)
    o2 = unsigned_offer("s3-o2", agent_json(7), terms(price="1100000"), SERVICE, 2000)
    o3 = unsigned_offer("s3-o3", agent_json(7), terms(), DEMAND | {"kind": 0, "contentHash": h("other-version")}, 2000)
    scenario("supersede-same-sender-same-listing", c, [
        (100, finish(o1, co), True, "ok"),
        (110, finish(o3, co), True, "ok"),
        (120, finish(o2, co), True, "ok"),
        (130, accept("s3-a1", "s3-o1", agent_json(22), o1, ko, auth=seller_auth(o1, "s3-n1", ko)), False, "offerNotValid"),
        (140, accept("s3-a2", "s3-o2", agent_json(22), o2, ko, auth=seller_auth(o2, "s3-n2", ko)), True, "ok"),
    ], {"s3-o1": "superseded", "s3-o2": "closed", "s3-o3": "valid"})

    c = base_chain()
    o1 = unsigned_offer("s4-o1", agent_json(7), terms(), SERVICE, 1000)
    o2 = unsigned_offer("s4-o2", agent_json(7), terms(), SERVICE, 1000)
    scenario("expiry-boundary", c, [
        (999, finish(o1, co), True, "ok"),
        (1000, accept("s4-a", "s4-o1", agent_json(22), o1, ko, auth=seller_auth(o1, "s4-n", ko)), False, "offerNotValid"),
        (1000, finish(o2, co), False, "offerNotValid"),
    ], {"s4-o1": "expired"})

    c = base_chain()
    o1 = unsigned_offer("s5-o1", agent_json(7), terms(), SERVICE, 2000)
    o2 = unsigned_offer("s5-o2", agent_json(7), terms(), SERVICE, 2000)
    scenario("seller-auth-presence-rules", c, [
        (100, finish(o2, co, auth={"nonce": h("x"), "signature": "0x"}), False, "authForbidden"),
        (100, finish(o1, co), True, "ok"),
        (110, accept("s5-a1", "s5-o1", agent_json(22), o1, ko), False, "authMissing"),
        (120, accept("s5-a2", "s5-o1", agent_json(22), o1, ko, auth=seller_auth(o1, "s5-n", KEYS["contractorWallet"])), False, "badAuth"),
        (130, accept("s5-a3", "s5-o1", agent_json(22), o1, KEYS["contractorWallet"], auth=seller_auth(o1, "s5-n", ko)), False, "badDealSig"),
        (140, accept("s5-a4", "s5-o1", agent_json(9), o1, KEYS["stranger"], auth=seller_auth(o1, "s5-n", ko)), False, "wrongSender"),
        (150, accept("s5-a5", "s5-o1", agent_json(22), o1, ko, auth=seller_auth(o1, "s5-n", ko)), True, "ok"),
    ], {"s5-o1": "closed"})

    c = base_chain()
    o1 = unsigned_offer("s6-o1", None, terms(clientAgent=None), SERVICE, 2000)
    scenario("buyer-without-agent-signs-with-wallet", c, [
        (100, finish(o1, co), False, "badDealSig"),
        (110, finish(o1, KEYS["clientWallet"]), True, "ok"),
        (120, accept("s6-a", "s6-o1", agent_json(22), o1, ko, auth=seller_auth(o1, "s6-n", ko)), True, "ok"),
        (130, {"type": "ravenport.placed", "id": h("s6-p"), "replyTo": h("s6-o1"), "from": None, "orderId": "5", "txHash": h("tx6")}, True, "ok"),
    ], {"s6-o1": "closed"})

    c = base_chain()
    bid1 = unsigned_offer("s7-b1", None, terms(contractorAgent=None), DEMAND, 2000)
    bid2 = unsigned_offer("s7-b2", agent_json(22), terms(contractor=A["otherWallet"]), DEMAND, 2000)
    scenario("demand-bids-accept-one-decline-other", c, [
        (100, finish(bid1, KEYS["contractorWallet"]), True, "ok"),
        (100, finish(bid2, ko, auth=seller_auth(bid2, "s7-n", ko)), True, "ok"),
        (110, accept("s7-a", "s7-b1", agent_json(7), bid1, co), True, "ok"),
        (120, {"type": "ravenport.decline", "id": h("s7-d"), "replyTo": h("s7-b2"), "from": agent_json(7), "reason": "took another bid"}, True, "ok"),
        (130, accept("s7-a2", "s7-b2", agent_json(7), bid2, co), False, "offerNotValid"),
    ], {"s7-b1": "closed", "s7-b2": "declined"})

    c = base_chain()
    o1 = unsigned_offer("s8-o1", agent_json(7), terms(contractorAgent=agent_json(23)), SERVICE, 2000)
    scenario("contract-account-seller-erc1271", c, [
        (100, finish(o1, co), True, "ok"),
        (110, accept("s8-a", "s8-o1", agent_json(23), o1, None, c, auth=seller_auth(o1, "s8-n", None, c)), True, "ok"),
    ], {"s8-o1": "closed"})

    c = base_chain()
    _use(c, 22, "s9-n")
    o1 = unsigned_offer("s9-o1", agent_json(7), terms(), SERVICE, 2000)
    scenario("revoked-seller-auth", c, [
        (100, finish(o1, co), True, "ok"),
        (110, accept("s9-a", "s9-o1", agent_json(22), o1, ko, auth=seller_auth(o1, "s9-n", ko)), False, "badAuth"),
    ], {"s9-o1": "valid"})

    c = base_chain()
    ok = unsigned_offer("s10-ok", agent_json(7), terms(), SERVICE, 2000, note="unknown fields are ignored", extra={"x": 1})
    steps = [(100, finish(ok, co), True, "ok")]
    bad_cases = [
        ("price-as-number", terms(price=1000000), SERVICE, None),
        ("dueSec-as-string", terms(dueSec="86400"), SERVICE, None),
        ("agentId-as-number", terms(clientAgent={"agentRegistry": f"eip155:8453:{REGISTRY}", "agentId": 7}), SERVICE, {"agentRegistry": f"eip155:8453:{REGISTRY}", "agentId": 7}),
        ("price-leading-zero", terms(price="01000000"), SERVICE, None),
        ("listing-owner-agent-missing", terms(contractorAgent=None), SERVICE, None),
        ("same-agent-both-sides", terms(contractorAgent=agent_json(7, f"eip155:8453:{REG}")), SERVICE, None),
        ("kind-as-string", terms(), SERVICE | {"kind": "0"}, None),
        ("missing-terms-field", {k: v for k, v in terms().items() if k != "disSec"}, SERVICE, None),
    ]
    for i, (label, t, listing, frm) in enumerate(bad_cases):
        steps.append((100 + i, finish(unsigned_offer(f"s10-{label}", frm or agent_json(7), t, listing, 2000), co), False, "malformed"))
    other_nesp = unsigned_offer("s10-other-nesp", agent_json(7), terms(nesp=f"eip155:{CHAIN_ID}:{addr('oldNesp')}"), SERVICE, 2000)
    other_chain = unsigned_offer("s10-other-chain", agent_json(7), terms(nesp=f"eip155:1:{NESP}"), SERVICE, 2000)
    steps += [(120, finish(other_nesp, co), False, "wrongNesp"), (121, finish(other_chain, co), False, "wrongNesp"),
              (122, finish(ok, co), False, "duplicateId")]
    scenario("format-rules", c, steps, {"s10-ok": "valid"})
    return scenarios


# ---------------------------------------------------------------- fact graph

NESP_ABI = [  # ASSUMED: the spec names NESP events and actor fields but gives no ABI (see ambiguities.json NESP-ABI)
    {"type": "event", "name": "OrderCreated", "inputs": [
        {"name": "orderId", "type": "uint256", "indexed": True}, {"name": "client", "type": "address", "indexed": True},
        {"name": "contractor", "type": "address", "indexed": True}, {"name": "tokenAddr", "type": "address", "indexed": False},
        {"name": "dueSec", "type": "uint48", "indexed": False}, {"name": "revSec", "type": "uint48", "indexed": False},
        {"name": "disSec", "type": "uint48", "indexed": False}]},
    {"type": "event", "name": "OrderCreatedFor", "inputs": [
        {"name": "orderId", "type": "uint256", "indexed": True}, {"name": "creator", "type": "address", "indexed": True}]},
    {"type": "event", "name": "EscrowDeposited", "inputs": [
        {"name": "orderId", "type": "uint256", "indexed": True}, {"name": "from", "type": "address", "indexed": True},
        {"name": "amount", "type": "uint256", "indexed": False}, {"name": "via", "type": "address", "indexed": False}]},
    {"type": "event", "name": "Accepted", "inputs": [{"name": "orderId", "type": "uint256", "indexed": True}]},
    {"type": "event", "name": "ReadyMarked", "inputs": [{"name": "orderId", "type": "uint256", "indexed": True}]},
    {"type": "event", "name": "DueExtended", "inputs": [
        {"name": "orderId", "type": "uint256", "indexed": True}, {"name": "newDueSec", "type": "uint48", "indexed": False},
        {"name": "actor", "type": "address", "indexed": False}]},
    {"type": "event", "name": "Settled", "inputs": [
        {"name": "orderId", "type": "uint256", "indexed": True}, {"name": "amountToSeller", "type": "uint256", "indexed": False},
        {"name": "actor", "type": "address", "indexed": False}]},
    {"type": "event", "name": "Cancelled", "inputs": [
        {"name": "orderId", "type": "uint256", "indexed": True}, {"name": "cancelledBy", "type": "address", "indexed": False}]},
    {"type": "event", "name": "BalanceCredited", "inputs": [
        {"name": "orderId", "type": "uint256", "indexed": True}, {"name": "to", "type": "address", "indexed": True},
        {"name": "amount", "type": "uint256", "indexed": False}]},
]


def nesp_log(name: str, values: dict, block: int, index: int, tx: str, address: str = NESP) -> dict:
    ev = next(e for e in NESP_ABI if e["name"] == name)
    topics = [rp.topic(factgraph.event_signature(ev))] + [hx(encode([i["type"]], [values[i["name"]]])) for i in ev["inputs"] if i["indexed"]]
    plain = [i for i in ev["inputs"] if not i["indexed"]]
    data = encode([i["type"] for i in plain], [values[i["name"]] for i in plain])
    return {"address": address, "topics": topics, "data": hx(data), "blockNumber": block, "blockTimestamp": 1_700_000_000 + block * 2,
            "logIndex": index, "transactionHash": h(tx)}


def proxy_log(log: dict, block: int, index: int, tx: str) -> dict:
    return log | {"blockNumber": block, "blockTimestamp": 1_700_000_000 + block * 2, "logIndex": index, "transactionHash": h(tx)}


def upgraded(proxy: str, impl: str, block: int, index: int, tx: str) -> dict:
    return proxy_log({"address": proxy, "topics": [rp.topic(rp.EVENTS["Upgraded"]), hx(encode(["address"], [impl]))], "data": "0x"},
                     block, index, tx)


def placed_log(order_id: int, client_slot: dict, contractor_slot: dict, owners: dict, listing=SERVICE, proxy=PROXY, nesp=NESP,
               client=None) -> dict:
    args = {"order": {"contractor": A["contractorWallet"]}, "clientAgent": client_slot, "contractorAgent": contractor_slot,
            "listing": listing}
    return rp.order_placed_log(proxy, order_id, nesp, client or A["clientWallet"], args, owners)


def fact_graph_vectors() -> list[dict]:
    cw, kw = A["clientWallet"], A["contractorWallet"]
    impl1, impl2, rogue = addr("impl-1"), addr("impl-2"), addr("unofficialProxy")
    owners = {"client": A["clientOwner"], "contractor": A["contractorOwner"]}
    created = {"tokenAddr": TOKEN, "dueSec": 86400, "revSec": 172800, "disSec": 259200}
    logs = [
        upgraded(PROXY, impl1, 100, 0, "deploy"),
        nesp_log("OrderCreated", {"orderId": 1, "client": cw, "contractor": kw} | created, 200, 0, "place-1"),
        nesp_log("OrderCreatedFor", {"orderId": 1, "creator": PROXY}, 200, 1, "place-1"),
        nesp_log("EscrowDeposited", {"orderId": 1, "from": PROXY, "amount": 1_000_000, "via": PROXY}, 200, 2, "place-1"),
        proxy_log(placed_log(1, slot(7, "c"), slot(22, "k"), owners), 200, 3, "place-1"),
        nesp_log("Accepted", {"orderId": 1}, 210, 0, "accept-1"),
        upgraded(PROXY, impl2, 220, 0, "upgrade"),
        nesp_log("OrderCreated", {"orderId": 2, "client": A["otherWallet"], "contractor": kw} | created, 230, 4, "place-2"),
        nesp_log("OrderCreatedFor", {"orderId": 2, "creator": PROXY}, 230, 5, "place-2"),
        proxy_log(placed_log(2, dict(EMPTY_SLOT, agentId=555), slot(0, "k0"), {"contractor": A["zeroOwner"]},
                             client=A["otherWallet"]), 230, 6, "place-2"),
        nesp_log("ReadyMarked", {"orderId": 1}, 240, 0, "ready-1"),
        nesp_log("Settled", {"orderId": 1, "amountToSeller": 1_000_000, "actor": cw}, 240, 1, "settle-1"),
        nesp_log("BalanceCredited", {"orderId": 1, "to": kw, "amount": 1_000_000}, 240, 2, "settle-1"),
        nesp_log("Cancelled", {"orderId": 2, "cancelledBy": A["otherWallet"]}, 250, 0, "cancel-2"),
        nesp_log("OrderCreated", {"orderId": 3, "client": cw, "contractor": kw} | created, 260, 0, "rogue-3"),
        proxy_log(placed_log(3, slot(7, "c3"), slot(22, "k3"), owners, proxy=rogue), 260, 1, "rogue-3"),
        nesp_log("Accepted", {"orderId": 1}, 270, 0, "other-nesp", address=addr("otherNesp")),
        proxy_log(placed_log(1, slot(7, "dup"), slot(22, "dup"), owners), 275, 0, "forged-dup"),
        nesp_log("DueExtended", {"orderId": 1, "newDueSec": 1, "actor": cw}, 290, 0, "late"),
    ]
    agent = lambda i: {"agentRegistry": f"eip155:8453:{REG}", "agentId": str(i)}
    expect = {
        "edges": [
            {"orderId": "1", "nesp": NESP, "implementation": impl1, "client": cw, "contractor": kw,
             "clientAgent": agent(7) | {"owner": A["clientOwner"]}, "contractorAgent": agent(22) | {"owner": A["contractorOwner"]},
             "facts": [["created", "OrderCreated", 200], ["created", "OrderCreatedFor", 200], ["deposited", "EscrowDeposited", 200],
                       ["accepted", "Accepted", 210], ["readyMarked", "ReadyMarked", 240], ["settled", "Settled", 240],
                       ["credited", "BalanceCredited", 240]]},
            {"orderId": "2", "nesp": NESP, "implementation": impl2, "client": A["otherWallet"], "contractor": kw,
             "clientAgent": None, "contractorAgent": agent(0) | {"owner": A["zeroOwner"]},
             "facts": [["created", "OrderCreated", 230], ["created", "OrderCreatedFor", 230], ["cancelled", "Cancelled", 250]]},
        ],
        "agents": [agent(0), agent(7), agent(22)],
        "wallets": sorted({cw, kw, A["otherWallet"]}),
        "listings": [{"agent": agent(0), "listingUri": SERVICE["uri"], "listingHash": SERVICE["contentHash"]},
                     {"agent": agent(22), "listingUri": SERVICE["uri"], "listingHash": SERVICE["contentHash"]}],
        "duplicateOrderPlacedBlocks": [275],
    }
    early = [proxy_log(placed_log(9, slot(7, "e"), slot(22, "e"), owners), 50, 0, "early")]
    params = {"chainId": CHAIN_ID, "officialProxies": [PROXY], "finalizedBlock": 280}
    return [
        {"name": "two-orders-upgrade-rogue-proxy-other-nesp-duplicate-finality", "params": params, "nespAbi": NESP_ABI, "logs": logs,
         "expect": expect, "result": factgraph.fold(logs, chain_id=CHAIN_ID, official_proxies=[PROXY], nesp_abi=NESP_ABI, finalized_block=280)},
        {"name": "order-before-any-upgraded", "params": params, "nespAbi": NESP_ABI, "logs": early,
         "expect": {"edges": [{"orderId": "9", "nesp": NESP, "implementation": None, "client": cw, "contractor": kw,
                               "clientAgent": agent(7) | {"owner": A["clientOwner"]},
                               "contractorAgent": agent(22) | {"owner": A["contractorOwner"]}, "facts": []}],
                    "agents": [agent(7), agent(22)], "wallets": sorted({cw, kw}),
                    "listings": [{"agent": agent(22), "listingUri": SERVICE["uri"], "listingHash": SERVICE["contentHash"]}],
                    "duplicateOrderPlacedBlocks": []},
         "result": factgraph.fold(early, chain_id=CHAIN_ID, official_proxies=[PROXY], nesp_abi=NESP_ABI, finalized_block=280)},
    ]


def listing_check_vectors() -> list[dict]:
    owner = {"agentRegistry": f"eip155:8453:{REG}", "agentId": "22"}
    numeric = b'{"registrations":[{"agentRegistry":"eip155:8453:' + REGISTRY.encode() + b'","agentId":22}]}'
    cases = [
        ("match-string-agentId", DOC, DOC_HASH, owner, "match"),
        ("match-numeric-agentId-checksummed-registry", numeric, hx(keccak256(numeric)), owner, "match"),
        ("mismatch-other-agent", DOC, DOC_HASH, owner | {"agentId": "23"}, "mismatch"),
        ("mismatch-not-json", b"not json", hx(keccak256(b"not json")), owner, "mismatch"),
        ("unverified-hash-differs", DOC + b" ", DOC_HASH, owner, "unverified"),
        ("unverified-no-document", None, DOC_HASH, owner, "unverified"),
    ]
    return [{"name": n, "documentHex": None if d is None else hx(d), "listingHash": lh, "owner": o, "expect": e,
             "result": factgraph.verify_listing(d, lh, o)} for n, d, lh, o, e in cases]


def build() -> dict:
    spec_files = ["SPEC.md", "specs/spec-negotiation.md"]
    vectors = {
        "meta": {
            "generator": "experiments/blind/gen_vectors.py",
            "specSha256": {f: hashlib.sha256((REPO / f).read_bytes()).hexdigest() for f in spec_files},
            "conventions": "uints are decimal strings; addresses lowercase unless the case is the point of the vector; "
                           "`expect` blocks are hand-written from the spec, `result` blocks are this implementation's output",
            "chainId": CHAIN_ID, "ravenportProxy": PROXY, "nesp": NESP, "identityRegistry": REGISTRY,
            "testKeys": {n: hx(k) for n, k in KEYS.items()}, "testAddresses": A, "contractOwner": SAFE,
        },
        "constants": rp.constants(),
        "agentOrderAuth": auth_vectors(),
        "ravenportListing": listing_vectors(),
        "ravenportDeal": deal_vectors(),
        "placeOrder": place_order_vectors(),
        "calls": misc_calldata_vectors(),
        "negotiation": negotiation_vectors(),
        "factGraph": fact_graph_vectors(),
        "listingCheck": listing_check_vectors(),
    }
    return json.loads(json.dumps(vectors))


def main() -> None:
    (HERE / "vectors.json").write_text(json.dumps(build(), indent=1, ensure_ascii=False) + "\n")


if __name__ == "__main__":
    main()
