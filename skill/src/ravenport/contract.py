"""Single command definition for the parser, agent guide and contract tests."""

from . import __version__

COMMANDS = {
    "find": "Browse a pinned market or replay an explicitly supplied snapshot without a wallet.",
    "status": "Read a deployment, identity, order or recorded request. Compare controlled TEST configurations offline or inspect history. Never resubmit.",
    "plan": "Read a JSON intent from stdin. Preview by default, record a note or prepare an unsigned OWS plan.",
    "execute": "Record a local note or submit an explicitly approved OWS plan once. Never retry an unknown result.",
}
GROUPS = {
    "Inspect and verify": "inspect verifyListing authorizeBuyer authorizeSeller",
    "Identity and publication": "registerIdentity publish revoke",
    "Purchase or sponsor": "create register assign approve fund cancel",
    "Seller": "delegate approveBond accept clearDelegate",
    "Work and review": "deliver review markReady raiseDispute recordEvidence",
    "Agreement and settlement": "pay propose withdrawProposal acceptProposal withdraw",
    "Reprice and extend": "increasePrice returnPrice increaseBond releaseBond extendDue extendReview",
    "Deadlines and forfeiture": "lateRefund timeoutDelivery timeoutSettle timeoutForfeit setBurn retryBurn",
    "Token exit": "clearApproval",
}
ACTIONS = [action for line in GROUPS.values() for action in line.split()]
READ = frozenset(GROUPS["Inspect and verify"].split())
OFFCHAIN = {"deliver", "review"}
CODES = {
    0: "Success",
    2: "Invalid arguments or input",
    3: "Precondition or approval missing",
    4: "Pending or unknown outcome",
    5: "Reverted or inconsistent result",
}


def contract():
    return dict(
        version=__version__,
        protocol=36,
        commands=COMMANDS,
        groups=GROUPS,
        actions=ACTIONS,
        readOnly=sorted(READ),
        localRecords=sorted(OFFCHAIN),
        exitCodes={str(k): v for k, v in CODES.items()},
    )
