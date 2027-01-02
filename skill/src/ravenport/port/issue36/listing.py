"""TEST signed public offer checks. Inputs are original bytes, never URL fetch instructions."""

from ravenport.market import discovery, listings
from ravenport.market.listings import ZERO, address, digest, hexdata, require, uint
from ravenport.port import listing_ref

from .protocol import Snapshot, _reference, windows


def _signed_terms(s, doc, kind):
    """Match the #36 additions to the caller's explicit terms, including zero."""
    p = s.p
    terms = doc["settlement"]
    require(
        terms["nesp"] == f"eip155:{s.chain}:{s.core}", "Different settlement deployment"
    )
    keys = ("bondToken", "bondRequired", "maxDueSec", "maxRevSec", "consent")
    require(
        all(k in terms and k in p for k in keys),
        "Incomplete bilateral listing or approval",
    )
    require(
        hexdata(terms["bondToken"], 20) == terms["bondToken"], "Noncanonical bond asset"
    )
    wanted = dict(
        token=hexdata(p["token"], 20),
        bondToken=hexdata(p["bondToken"], 20),
        bondRequired=uint(p["bondRequired"]),
        **windows(p),
    )
    actual = dict(
        token=terms["token"],
        bondToken=terms["bondToken"],
        bondRequired=uint(terms["bondRequired"]),
        **windows(terms),
    )
    require(
        actual == wanted,
        "Signed escrow, bond or time conditions differ from authorization",
    )
    if kind == 0 and "contractor" in doc:
        require(
            address(doc["contractor"])
            == address(
                p.get("sellerOwner")
                if p.get("action") in ("approve", "create") and p.get("sellerOwner")
                else p["contractor"]
            ),
            "Different seller wallet",
        )
    return actual


def _published(s, profile_bytes, listing_bytes, reg, agent):
    from ravenport.history import window

    # Reuse the audited market reader, restricting the Published filter to the requested identity.
    def query(method, *args):
        if method == "eth_getLogs" and args[0]["topics"][0] == discovery.PUBLISHED:
            topics = args[0]["topics"] + [f"0x{agent:064x}"]
            return covered(method, dict(args[0], topics=topics))
        return covered(method, *args)

    archive = {digest(data): data for data in (profile_bytes, listing_bytes)}

    def fetch(h):
        if h not in archive:
            raise listings.Missing("Original bytes unavailable")
        return archive[h]

    with window(s.r, s.tag, s.hash) as covered:
        snap = discovery.scan(
            query,
            "TEST NESP 36 direct read",
            s.chain,
            s.proxy,
            reg,
            s.p["fromBlock"],
            s.tag,
            fetch,
            s.now,
            implementations=[address(s.p["implementation"])],
        )
    require(
        snap["scope"]["blockHash"] == s.hash, "Listing read crossed a reorganization"
    )
    book = discovery.catalog(snap, fetch, s.now)
    profiles = [row for row in book["profiles"] if int(row["agentId"]) == agent]
    require(len(profiles) == 1, "Missing or ambiguous publication")
    profile = profiles[0]
    require(
        profile["status"] == "matched"
        and profile.get("active", True) is True
        and profile["publication"]["contentHash"] == digest(profile_bytes),
        "Stale or inactive registration",
    )
    return profile


def _verify(s, profile_bytes, listing_bytes, order_id=None):
    require(
        type(profile_bytes) is bytes and type(listing_bytes) is bytes,
        "Both original byte strings required",
    )
    p = s.p
    s.market()
    reg = s.registry()
    agent = uint(p["publisherId"])
    kind, uri, h = ref = listing_ref(p)
    require(digest(listing_bytes) == "0x" + h.hex(), "Wrong listing bytes")
    if "profileHash" in p:
        require(
            digest(profile_bytes) == hexdata(p["profileHash"], 32),
            "Wrong registration bytes",
        )
    if kind == 1:
        require(
            (reg, agent) == (address(p["buyerRegistry"]), uint(p["buyerId"])),
            "Unexpected demand author",
        )
        if p.get("action") in ("register", "authorizeBuyer"):
            require(agent == uint(p["agentId"]), "Different registering buyer")
    elif p.get("action") in ("accept", "approveBond", "authorizeSeller"):
        require(agent == uint(p["agentId"]), "Different seller identity")
    profile = _published(s, profile_bytes, listing_bytes, reg, agent)
    if "publisherOwner" in p:
        require(
            profile["owner"] == address(p["publisherOwner"]),
            "Publisher changed ownership",
        )
    if kind == 0 and "sellerOwner" in p:
        require(profile["owner"] == address(p["sellerOwner"]), "Different seller owner")
    rows = [
        row
        for row in profile["listings"]
        if row.get("listingKind") == kind and row.get("listingUri") == uri
    ]
    require(
        len(rows) == 1
        and rows[0]["status"] == "verified"
        and rows[0]["listingHash"] == digest(listing_bytes),
        "Missing, invalid or conflicting signed entry",
    )
    doc = rows[0]["terms"]
    require(
        doc.get("active", True) is True
        and ("remaining" not in doc or uint(doc["remaining"]) > 0)
        and ("expiresAt" not in doc or s.now < doc["expiresAt"]),
        "Closed or expired offer",
    )
    terms = _signed_terms(s, doc, kind)
    result = dict(
        status="verified",
        block=s.tag,
        blockHash=s.hash,
        publisherId=agent,
        registry=reg,
        owner=profile["owner"],
        profileHash=digest(profile_bytes),
        listingHash=digest(listing_bytes),
        listingUri=uri,
        listingKind=kind,
        signedTerms=terms,
        priceMode="budget" if kind == 1 else listings.price_mode(doc),
        advertisedAmount=doc.get("price"),
        signedSellerWallet=doc.get("contractor") if not kind else None,
        orderChecked=False,
    )
    if order_id is not None:
        order, phase, _ = s.order(order_id)
        require(
            phase == 0 and all(order[k] == v for k, v in terms.items()),
            "Open order differs from the signed terms",
        )
        require(
            order["client"] == address(p["client"])
            and order["escrow"] == uint(p["expectedE"])
            and order["policy"] == uint(p["policy"], 8),
            "Different client, escrow or forfeiture choice",
        )
        if order["contractor"] != ZERO:
            require(
                order["contractor"] == address(p["contractor"]),
                "Assigned seller differs",
            )
        s.fee(order_id, order)
        reg_hash, buyer, bound, bid = s.registration(order_id)
        if p.get("action") in ("register", "authorizeBuyer"):
            require(reg_hash == bytes(32), "Order already registered")
        else:
            require(
                reg_hash == _reference(ref)
                and not bound
                and (buyer, bid) == (address(p["buyerRegistry"]), uint(p["buyerId"])),
                "Invalid order publication link",
            )
        result.update(
            orderChecked=True,
            orderId=order_id,
            escrow=order["escrow"],
            actualBond=order["bond"],
        )
    return result


def verify_listing(r, p, profile_bytes, listing_bytes):
    """Verify an active signed offer. No PA identity or signer is required for this read."""
    s = Snapshot(r, p, public=True)
    result = _verify(s, profile_bytes, listing_bytes, p.get("orderId"))
    s.check()
    return result
