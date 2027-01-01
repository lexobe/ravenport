from ravenport.market.listings import (
    ZERO as ZERO,
    address,
    uint,
    hexdata,
    require,
    endpoint,
    digest,
    calldata,
)

SLOT = "(address,uint256,bytes32,bytes)"
REF = "(uint8,string,bytes32)"
BOUND = digest(b"AgentBound(uint256,address,uint256,address,uint8,address,address)")
NOTED = digest(b"EvidenceRecorded(address,uint256,address,string,bytes32)")
U = "uint256"
A = "address"


def raw(value, size=None):
    return bytes.fromhex(hexdata(value, size)[2:])


def call(to, name, types, args, value=0):
    sig = name + "(" + ",".join(types) + ")"
    return dict(to=address(to), data=calldata(sig, types, args), value=hex(uint(value)))


def quote(amount, bps):
    fee = uint(amount) * uint(bps, 16) // 10000
    return dict(gross=amount, fee=fee, net=amount - fee)


def listing_ref(item):
    kind = uint(item["listingKind"], 8)
    require(kind in (0, 1), "Invalid listing kind")
    return (kind, endpoint(item["listingUri"]), raw(item["listingHash"], 32))


def binding_request(p, role):
    """Typed data for an owner signing for a different execution wallet."""
    require(
        role in (0, 1) and uint(p["orderId"]) > 0,
        "Invalid authorization role or order ID",
    )
    kind, uri, content = listing_ref(p)
    fields = [
        ("role", "uint8"),
        ("identityRegistry", A),
        ("agentId", U),
        ("nesp", A),
        ("orderId", U),
        ("wallet", A),
        ("listingKind", "uint8"),
        ("listingUri", "string"),
        ("listingHash", "bytes32"),
        ("nonce", "bytes32"),
    ]
    domain = [
        ("name", "string"),
        ("version", "string"),
        ("chainId", U),
        ("verifyingContract", A),
    ]
    return dict(
        primaryType="AgentBinding",
        domain=dict(
            name="Ravenport",
            version="2",
            chainId=uint(p["chainId"]),
            verifyingContract=address(p["proxy"]),
        ),
        types={
            name: [dict(name=n, type=t) for n, t in items]
            for name, items in (("EIP712Domain", domain), ("AgentBinding", fields))
        },
        message=dict(
            role=role,
            identityRegistry=address(p["registry"]),
            agentId=uint(p["agentId"]),
            nesp=address(p["nesp"]),
            orderId=p["orderId"],
            wallet=address(p["wallet"]),
            listingKind=kind,
            listingUri=uri,
            listingHash="0x" + content.hex(),
            nonce=hexdata(p["nonce"], 32),
        ),
    )
