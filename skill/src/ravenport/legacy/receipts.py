"""TEST private historical fork receipts. No network, authorization or execution."""

from hashlib import sha256
from pathlib import Path

from ravenport.indexer.issue36.archive import replay_directory

MANIFEST = "1039a8bcde591089b8f1378adb5d72819e8e71a00de0541e7910de59ab648233"
FILES = ("TEST-result.json", "TEST-index.json", "TEST-headers.json", "TEST-reads.json")


def check(ok, reason):
    if not ok:
        raise ValueError(reason)


class _Blob:
    def __init__(self, data):
        self.read_bytes = lambda: data


class _Snapshot:
    """Hash the exact bytes the replay will read, with no second filesystem lookup."""

    def __init__(self, root, chain):
        manifest = root / "TEST-SHA256SUMS"
        check(
            manifest.is_file() and not manifest.is_symlink(),
            "Missing external manifest",
        )
        data = manifest.read_bytes()
        check(sha256(data).hexdigest() == MANIFEST, "Wrong external manifest")
        pins = {
            name: h
            for h, name in (line.split("  ", 1) for line in data.decode().splitlines())
        }
        directory = root / f"TEST-run-{chain}"
        check(
            directory.is_dir() and not directory.is_symlink(), "Missing fork directory"
        )
        self.files, self.hashes = {}, {}
        for name in FILES:
            path = directory / name
            check(path.is_file() and not path.is_symlink(), "Missing fork evidence")
            data = path.read_bytes()
            h = sha256(data).hexdigest()
            check(h == pins[f"./{directory.name}/{name}"], "Fork evidence mismatch")
            self.files[name], self.hashes[name] = _Blob(data), h

    def __truediv__(self, name):
        return self.files[name]


def _position(e):
    return e["blockNumber"], e["transactionIndex"], e["logIndex"]


def _withdrawals(report, order):
    # The core pays an entire wallet credit. Keep the aggregate distinct from any one order.
    draws = []
    for account in report["accounts"]:
        key = account["wallet"], account["asset"]
        credits = [
            e
            for e in report["events"]
            if e["event"] == "BalanceCredited"
            and (e["args"]["to"], e["args"]["tokenAddr"]) == key
        ]
        check(
            account["opening"] == account["otherCredits"] == 0,
            "Unexpected opening or unrelated credit",
        )
        pool = []
        for e in sorted(credits + account["withdrawals"], key=_position):
            if e["event"] == "BalanceCredited":
                pool.append(e)
                continue
            check(
                sum(c["args"]["amount"] for c in pool) == e["args"]["amount"],
                "Withdrawal mismatch",
            )
            own = [c for c in pool if c["args"]["orderId"] == order]
            if own:
                draws.append(
                    dict(
                        receipt=e,
                        walletAmount=e["args"]["amount"],
                        contributingOrders=sorted({c["args"]["orderId"] for c in pool}),
                        selectedCredit=sum(c["args"]["amount"] for c in own),
                        basis="Full wallet and asset withdrawal. Credit is not a separate transfer.",
                    )
                )
            pool.clear()
        check(
            not pool and not account["withdrawable"],
            "Expected complete sample withdrawals",
        )
    return sorted(draws, key=lambda item: _position(item["receipt"]))


def project(root: Path, chain: int, order: int) -> dict:
    """Read the sealed TEST-v2 root, one exact chain and one registered historical sample."""
    check(type(chain) is int and chain in (84532, 8453), "Unknown fork")
    check(type(order) is int and 1 <= order <= 7, "Unknown TEST order")
    snapshot = _Snapshot(Path(root), chain)
    report = replay_directory(snapshot, compare=True)
    scope = report["scope"]
    check(scope["chainId"] == chain and report["version"] == 36, "Wrong domain")
    (row,) = [o for o in report["orders"] if o["orderId"] == order]
    events = [e for e in report["events"] if e["args"]["orderId"] == order]

    def choose(name, **attrs):
        return [
            e
            for e in events
            if e["event"] == name
            and all(e["args"].get(k) == v for k, v in attrs.items())
        ]

    def one(name, **attrs):
        (match,) = choose(name, **attrs)
        return match

    created, registration, buyer = (
        one("OrderCreated"),
        one("OrderRegistered"),
        one("AgentBound", role=0),
    )
    check(
        _position(created) < _position(registration) < _position(buyer)
        and registration["transactionHash"] == buyer["transactionHash"],
        "Registration mismatch",
    )
    creation = dict(
        created=created,
        escrow=one("EscrowDeposited"),
        registration=registration,
        buyerBinding=buyer,
    )
    closed = one("Closed")
    acceptance = None
    if closed["args"]["stage"] == 6:
        check(
            not any(choose(name) for name in ("Accepted", "BondDeposited"))
            and not choose("AgentBound", role=1),
            "Unexpected seller or bond on cancellation",
        )
    else:
        seller, bond, accepted = (
            one("AgentBound", role=1),
            one("BondDeposited"),
            one("Accepted"),
        )
        check(
            row["atomic"]
            and _position(buyer)
            < _position(seller)
            < _position(bond)
            < _position(accepted)
            < _position(closed)
            and seller["transactionHash"]
            == bond["transactionHash"]
            == accepted["transactionHash"]
            and bond["args"]["amount"]
            == row["bond"]["required"]
            == row["bond"]["bondDeposited"]
            and bond["args"]["asset"] == row["bond"]["asset"],
            "Inconsistent atomic receipt",
        )
        acceptance = dict(
            sellerBinding=seller, actualBond=bond, accepted=accepted, atomic=True
        )
    closure = dict(
        closed=closed,
        settlement=choose("Settlement"),
        credits=choose("BalanceCredited"),
        price=row["price"],
        bond=row["bond"],
        donations=choose("PoolCredited"),
    )
    return dict(
        name="TEST #36 historical local fork example",
        chainId=chain,
        orderId=order,
        scope=scope,
        version=36,
        network="LOCAL_FORK",
        real=False,
        official=False,
        authorized=False,
        productionAuthorized=False,
        signed=False,
        broadcast=False,
        dispatch=False,
        calls=[],
        tradingEnabled=False,
        reputationEligible=False,
        organic=False,
        finalized=None,
        notice="Historical local simulation only. No live order, signed authority or official deployment.",
        manifestSha256=MANIFEST,
        hashes=snapshot.hashes,
        creation=creation,
        acceptance=acceptance,
        closure=closure,
        policyChanges=row["policyChanges"],
        forfeitDestination=row["forfeitDestination"],
        burnLegs=row["burnLegs"],
        events=events,
        withdrawals=_withdrawals(report, order),
    )
