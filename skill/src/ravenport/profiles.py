"""Describe compatibility without enumerating accounts, invoking a wallet, or opening a vault."""

from .wallet import _CLI
from .market.listings import require

OFFICIAL = "3b3e966e6a36d6dc9bb16f726fcd51acb8b4bc78ca16a0f6a1c9f49c05c6ebb7"
RELEASE_CANDIDATE = "ca13c0558e083b2ebbb6673a9c3f15bf18305316e94505087ffb849340a6eb32"
EARLY = "2d05ce4856744dc0b41f817ea68f0f1e479a7ea3402d16c5c3778c65290bbb6b"
PIPE_PINS = frozenset({_CLI, EARLY, RELEASE_CANDIDATE})
PROFILES = {
    "none": ("No wallet selected", None, False, False),
    "unknown": ("Unverified provider", None, False, False),
    "basic": ("Declared basic EVM provider", None, True, False),
    "ows-1.4.6": ("OWS 1.4.6 release", OFFICIAL, True, False),
    "ows-pipe": ("OWS 1.4.6 pipe candidate", RELEASE_CANDIDATE, True, True),
}


def describe(c, selection=None):
    choice = (
        selection
        or c.get("walletProfile")
        or ("unknown" if c.get("ows") or c.get("wallet") else "none")
    )
    require(choice in PROFILES, "Unknown wallet profile")
    name, pin, basic, auth = PROFILES[choice]
    fingerprint = c.get("providerSha256")
    if fingerprint is not None:
        require(
            isinstance(fingerprint, str)
            and len(fingerprint) == 64
            and all(x in "0123456789abcdef" for x in fingerprint),
            "Expected a provider SHA-256",
        )
        match = (
            "ows-pipe"
            if fingerprint in PIPE_PINS
            else next(
                (key for key, v in PROFILES.items() if v[1] == fingerprint), "unknown"
            )
        )
        require(
            not (selection or c.get("walletProfile")) or choice == match,
            "Provider declaration conflicts with fingerprint",
        )
        choice = match
        name, pin, basic, auth = PROFILES[choice]
        if choice == "ows-pipe":
            pin = fingerprint
    gaps = []
    if choice == "none":
        gaps.append("No provider selected. Browsing does not need a wallet.")
    if choice == "unknown":
        gaps.append("Provider compatibility is unknown.")
    if not auth:
        gaps.append("Cannot establish the full 7702 setup, self-call and removal path.")
    else:
        gaps.append(
            "A hash match does not grant route admission or permission to spend."
        )
    gaps.append("No account control, funding, authorization or delivery is implied.")
    return dict(
        profile=choice,
        label=name,
        knownBinarySha256=pin,
        eligibleBuild=fingerprint == RELEASE_CANDIDATE,
        source="user-supplied fingerprint" if fingerprint else "capability catalogue",
        basicTransactions=basic,
        authorization7702=auth,
        type4=auth,
        pipe=auth,
        accountVerified=False,
        walletScanned=False,
        publicExecution=False,
        signingEnabled=False,
        transactionTested=False,
        available=["find", "status", "plan"],
        missing=gaps,
    )
