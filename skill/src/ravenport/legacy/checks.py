"""Local format checks for public call observations. This module cannot sign, build or submit transactions."""

from eth_abi import decode, encode
from eth_utils import keccak
from ravenport.port.issue36.protocol import CORE, TERMS, windows
from ravenport.market.listings import ZERO, address, hexdata, uint, require

SLOT = "(address,uint256,bytes32,bytes)"
LISTING = "(uint8,string,bytes32)"
METHODS = {
    "createOrder": ("core", [TERMS]),
    "createAndDeposit": ("core", [TERMS, "uint256"]),
    "registerOrder": ("proxy", ["address", "uint256", SLOT, LISTING]),
    "bindAndAccept": ("self", ["uint256", "bytes32", SLOT, LISTING]),
    "setBurn": ("core", ["uint256", "bytes32"]),
    "retryBurn": ("core", ["uint256", "address", "bool"]),
    "acceptProposal": ("core", ["uint256", "bytes32"]),
    "settle": ("core", ["uint256", "uint8", "uint256"]),
    "cancelOrder": ("core", ["uint256", "bytes32"]),
    "lateRefund": ("core", ["uint256", "uint256"]),
    "propose": ("core", ["uint256", "bytes32", "uint256", "uint256"]),
    "withdrawProposal": ("core", ["uint256", "bytes32"]),
    "setContractor": ("core", ["uint256", "address"]),
    "markReady": ("core", ["uint256"]),
    "raiseDispute": ("core", ["uint256"]),
    "timeoutForfeit": ("core", ["uint256"]),
    "timeoutDelivery": ("core", ["uint256"]),
    "timeoutSettle": ("core", ["uint256"]),
    "withdraw": ("core", ["address"]),
}


def signature(name):
    return name + "(" + ",".join(METHODS[name][1]) + ")"


def inspect(observed):
    require(
        type(observed) is dict
        and set(observed)
        == set(
            "chainId version coreRuntime core proxy seller sender to valueWei inputHex".split()
        ),
        "public observation fields",
    )
    chain = uint(observed["chainId"])
    require(
        chain in (84532, 8453)
        and uint(observed["version"]) == 36
        and observed["coreRuntime"] == CORE,
        "release",
    )
    core, proxy, seller, sender, target = [
        address(observed[k]) for k in ("core", "proxy", "seller", "sender", "to")
    ]
    require(len({core, proxy, seller}) == 3 and sender not in (core, proxy), "roles")
    value = uint(observed["valueWei"])
    require(
        isinstance(observed["inputHex"], str) and len(observed["inputHex"]) <= 131074,
        "input size",
    )
    data = bytes.fromhex(hexdata(observed["inputHex"])[2:])
    (name,) = [n for n in METHODS if keccak(text=signature(n))[:4] == data[:4]]
    kind, types = METHODS[name]
    require(
        target == dict(core=core, proxy=proxy, self=seller)[kind], "wrong target role"
    )
    args = decode(types, data[4:])
    require(encode(types, args) == data[4:], "noncanonical input")
    details = {}
    if name in ("createAndDeposit", "createOrder"):
        (
            token,
            contractor,
            due,
            review,
            dispute,
            recipient,
            bps,
            bondToken,
            q,
            md,
            mr,
            consent,
        ) = args[0]
        require(
            sender != seller
            and contractor in (ZERO, seller)
            and recipient not in (ZERO, core, proxy)
            and bps == 10,
            "profile",
        )
        gross = args[1] if name == "createAndDeposit" else 0
        require(name == "createOrder" or gross > 0, "positive deposit required")
        require(value == (gross if token == ZERO else 0), "wrong native amount")
        timing = windows(
            dict(
                dueSec=due,
                revSec=review,
                disSec=dispute,
                maxDueSec=md,
                maxRevSec=mr,
                consent=consent,
            )
        )
        details = dict(
            deposit=gross,
            bondRequired=q,
            sameAsset=token == bondToken,
            windows=timing,
            feeBps=bps,
            initialPolicy="Donate",
        )
    else:
        require(name == "bindAndAccept" or value == 0, "unexpected value")
        if name != "withdraw":
            oid = args[1] if name == "registerOrder" else args[0]
            require(oid > 0, "unissued ID")
            details["orderId"] = oid
        if name in ("registerOrder", "bindAndAccept"):
            reg, agent, nonce, sig = args[2]
            require(
                not sig and reg != ZERO and args[3][0] in (0, 1),
                "owner-direct public reference only",
            )
            if name == "registerOrder":
                require(sender != seller and args[0] == core, "registration target")
            else:
                require(sender == seller, "self-call only")
                details["bondCheck"] = (
                    "Separate current order, ownership, allowance and binding proof required"
                )
        if name == "setContractor":
            require(sender != seller and args[1] in (seller, ZERO), "assignment")
        if name == "markReady":
            require(sender == seller, "seller action")
        if name in ("settle", "lateRefund", "raiseDispute"):
            require(sender != seller, "buyer action")
        if name == "settle":
            require(args[1] in (1, 2, 3, 9), "payment phase")
        if name == "retryBurn":
            details.update(fromBond=args[2], requiresPendingRead=True)
    return dict(
        method=name,
        shapeOnly=True,
        observed=details,
        verified=False,
        authorityWei=0,
        status="HOLD",
        authorized=False,
        dispatch=False,
        calls=[],
    )
