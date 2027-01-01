"""TEST #36 offline comparison of redacted Ravenport Admission projections.

No transport, handshake, message content, signing or authorization. Pass only
the exact metadata below as keyword arguments from independently held records.
Use opaque IDs only, never personal or private values.
The host must omit review.materials, inbound.text, link.state and observation.checks.
Use the reviewed field names and the SHA-256 of the original bytes at each end.
This function cannot verify how those projections were obtained. receiptDigest
is the earlier TEST_gate observation checksum, not a signature or a quote.
"""

from hashlib import sha256
import json
import re

_SHAPES = {
    "permit": "id issuer sender recipient purpose binding generation notBefore expires fields bodyDigest session kind oneObservation",
    "current": "grant generation revoked recipient binding peer ownerPeriod session",
    "link": "recipient peer binding notBefore expires channelKind innerKind ownerPeriod encryption session",
    "review": "trace recipient sender purpose session kind fields bodyDigest reviewAt",
    "sent": "from to event_id kind attempted_at relay_accepted",
    "inbound": "from to id rumor_id kind received_at bodyDigest ok",
    "observation": "sender recipient purpose session grant bodyDigest linkBinding source eventId rumorId observedAt innerKind sealAuthor innerAuthor outerTo innerTo stored",
}
# Unresolved prerequisites from TEST_bridge. No metadata comparison discharges them.
_MISSING = (
    "authorizedRecipient",
    "purposeBoundDisclosure",
    "disclosureExpiresAt",
    "authenticatedChannel",
    "originProof",
    "buyerIdentityProof",
    "sellerIdentityProof",
    "buyerConsent",
    "sellerConsent",
    "taskAuthorization",
    "providerReview",
    "treasuryReview",
    "currentQuoteDigest",
    "activeVersionProof",
    "deploymentProof",
    "finalizedSources",
    "intentReservation",
    "actionReview",
)
_HEX = re.compile(r"[0-9a-f]{64}")
_REF = re.compile(r"[A-Za-z0-9][A-Za-z0-9:._-]{0,127}")
_INTS = frozenset(
    "generation notBefore expires kind channelKind innerKind reviewAt attempted_at received_at observedAt".split()
)
_FLAGS = frozenset("revoked oneObservation relay_accepted ok stored".split())


def _integer(v):
    return type(v) is int and 0 <= v <= 2**53 - 1


def _shape(record, names):
    if type(record) is not dict or set(record) != set(names.split()):
        return False
    for key, value in record.items():
        if type(key) is not str:
            return False
        if key in _INTS:
            valid = _integer(value)
        elif key in _FLAGS:
            valid = type(value) is bool
        elif key == "bodyDigest":
            valid = type(value) is str and _HEX.fullmatch(value)
        elif key == "encryption":
            valid = type(value) is str and value == "NIP-17/59"
        elif key == "fields":
            valid = (
                type(value) is list
                and 0 < len(value) <= 128
                and all(type(x) is str and _REF.fullmatch(x) for x in value)
                and len(set(value)) == len(value)
            )
        else:
            valid = type(value) is str and _REF.fullmatch(value)
        if not valid:
            return False
    return True


def _hold(reason, absent=(), *, consistent=False):
    return dict(
        version=36,
        decision="HOLD",
        reason=reason,
        metadataConsistent=consistent,
        missingInputs=list(absent),
        missing=list(_MISSING),
        authenticatedLive=False,
        realArrival=False,
        authorized=False,
        externalSend=False,
        automaticRetry=False,
        order=False,
        payment=False,
        signature=False,
        disclosure=False,
        agreement=False,
        marketOpen=False,
        approvedWei=0,
    )


def assess(**metadata):
    """Compare one observation without establishing trust.

    The old challenge, definitive identity and grant records, reply deadlines,
    trusted time, revocation and cross-session duplicate checks remain with the host.
    Do not retry an unknown attempt based on this comparison.
    """
    names = set(_SHAPES) | {"receiptDigest", "now"}
    if metadata.keys() - names:
        return _hold("UNEXPECTED_INPUT")
    for name, shape in _SHAPES.items():
        if metadata.get(name) is not None and not _shape(metadata[name], shape):
            return _hold("INVALID_PROJECTION")
    missing = sorted(name for name in names if metadata.get(name) is None)
    if missing:
        return _hold(
            (
                "RECONCILE_ONLY"
                if any(
                    metadata.get(k) is not None
                    for k in ("sent", "inbound", "observation", "receiptDigest")
                )
                else "NO_EVIDENCE"
            ),
            missing,
        )
    p, c, link, review, sent, received, obs = (metadata[name] for name in _SHAPES)
    now, digest = metadata["now"], metadata["receiptDigest"]
    if not _integer(now) or type(digest) is not str or not _HEX.fullmatch(digest):
        return _hold("INVALID_REFERENCE_OR_CLOCK")
    if c["revoked"] or not p["oneObservation"]:
        return _hold("REVOKED_OR_WRONG_SCOPE")
    if not (
        p["id"] == c["grant"] == obs["grant"]
        and p["generation"] == c["generation"]
        and p["binding"] == c["binding"] == link["binding"] == obs["linkBinding"]
        and link["ownerPeriod"] == c["ownerPeriod"]
        and p["recipient"]
        == c["recipient"]
        == link["recipient"]
        == review["recipient"]
        == obs["recipient"]
        and p["session"]
        == c["session"]
        == link["session"]
        == review["session"]
        == obs["session"]
        and p["sender"] == review["sender"] == obs["sender"] != p["recipient"]
        and p["purpose"] == review["purpose"] == obs["purpose"]
    ):
        return _hold("DISCLOSURE_OR_BINDING_CONFLICT")
    if not (
        p["fields"] == review["fields"]
        and p["bodyDigest"]
        == review["bodyDigest"]
        == received["bodyDigest"]
        == obs["bodyDigest"]
    ):
        return _hold("SCOPE_OR_DIGEST_CONFLICT")
    if not (
        p["kind"]
        == review["kind"]
        == link["channelKind"]
        == sent["kind"]
        == received["kind"]
        == 1059
        and link["innerKind"] == obs["innerKind"] == 14
        and link["peer"]
        == c["peer"]
        == sent["to"]
        == received["to"]
        == obs["source"]
        == obs["outerTo"]
        == obs["innerTo"]
        and sent["from"]
        == received["from"]
        == obs["sealAuthor"]
        == obs["innerAuthor"]
        != link["peer"]
        and sent["event_id"] == received["id"] == obs["eventId"]
        and received["rumor_id"] == obs["rumorId"] != obs["eventId"]
    ):
        return _hold("ENDPOINT_OR_MESSAGE_CONFLICT")
    if not (
        max(p["notBefore"], link["notBefore"])
        <= review["reviewAt"]
        <= sent["attempted_at"]
        <= received["received_at"]
        <= obs["observedAt"]
        <= now
        < min(p["expires"], link["expires"])
    ):
        return _hold("EXPIRED_OR_INVALID_SEQUENCE")
    if not (sent["relay_accepted"] and received["ok"] and obs["stored"]):
        return _hold("RECONCILE_ONLY")
    # Exact TEST_gate.mjs ordering. Hash comparisons never identify an author.
    parts = [
        p["session"],
        p["id"],
        sent["from"],
        link["peer"],
        sent["event_id"],
        received["rumor_id"],
        p["bodyDigest"],
        received["received_at"],
        obs["observedAt"],
    ]
    encoded = json.dumps(parts, separators=(",", ":"), allow_nan=False).encode("ascii")
    if sha256(encoded).hexdigest() != digest:
        return _hold("RECEIPT_MISMATCH")
    return _hold("UNVERIFIED_METADATA_ONLY", consistent=True)
