"""Ravenport v36 for agent operators."""

import argparse
import json
import sys
from pathlib import Path
from importlib.resources import files
from contextlib import closing
from ravenport.market import discovery
from ravenport.market.listings import require, uint, parse
from .common import check_version, database, now, read_json, read_file, rpc, route
from .contract import ACTIONS, COMMANDS, READ, contract
from .planning import capability, prepare
from . import journal, __version__
from .history import window
from .profiles import describe, PROFILES


def parser():
    p = argparse.ArgumentParser(
        allow_abbrev=False,
        prog="ravenport",
        description="Ravenport v36 · opt-in reviewed plans only",
    )
    p.add_argument("--config", help="Trusted client settings, never wallet secrets")
    p.add_argument("--version", action="version", version=__version__)
    p.add_argument(
        "--contract", action="store_true", help="Print the command contract as JSON"
    )
    p.add_argument("--json", action="store_true", help="JSON output (default)")
    cmds = p.add_subparsers(dest="cmd")
    for k, v in COMMANDS.items():
        sub = cmds.add_parser(k, allow_abbrev=False, help=v, description=v)
        sub.add_argument("--json", action="store_true", help="JSON output (default)")
        if k in ("plan", "execute", "status"):
            sub.add_argument(
                "--wallet-name", help="Explicit OWS selection for prepared requests"
            )
        if k == "status":
            sub.add_argument(
                "--check-account",
                action="store_true",
                help="Inspect an explicitly selected account for --agent-id only",
            )
        if k in ("plan", "execute", "status"):
            sub.add_argument(
                "--ows-cli", help="Absolute path to an approved OWS executable"
            )
            sub.add_argument("--ows-home", help="Absolute operator-owned OWS home")
            sub.add_argument(
                "--release",
                help="Signed route and account scope from the registered reviewer",
            )
            sub.add_argument(
                "--test-peer",
                metavar="CONFIG",
                help="Other public TEST configuration for automatic comparison. No extra signature or human approval.",
            )
            sub.add_argument("--reviewer", help="Trusted route reviewer address")
            sub.add_argument(
                "--test-reviewer",
                help="Separate Sepolia acceptance reviewer for Mainnet",
            )
        if k == "execute":
            sub.add_argument(
                "--send-on",
                choices=["software", "base-sepolia", "base-mainnet"],
                help="Submit one approved step on exactly this network",
            )
        if k in ("find", "status", "plan"):
            sub.add_argument(
                "--read-pin",
                help="Explicit reviewed digest for the read-only paired profile",
            )
        if k == "plan":
            sub.add_argument(
                "--prepare-ows",
                action="store_true",
                help="Read selected account and persist an unsigned plan",
            )
            sub.add_argument("action", choices=ACTIONS)
            sub.add_argument(
                "--preview-only",
                action="store_true",
                help="Simulate without a state directory or signing backend",
            )
        elif k == "execute":
            sub.add_argument("ref")
            sub.add_argument("--approval", required=True)
        elif k == "status":
            sub.add_argument(
                "--block",
                type=int,
                help="Read an exact height. Not accepted for execution or recovery.",
            )
            sub.add_argument(
                "--probe-ows",
                metavar="ABSOLUTE_PATH",
                help="Check a known public OWS binary using isolated version and help only. No configuration permitted.",
            )
            sub.add_argument(
                "--wallet-profile",
                choices=PROFILES,
                help="Inspect declared compatibility without probing the machine",
            )
            group = sub.add_mutually_exclusive_group()
            group.add_argument("--request")
            group.add_argument(
                "--test-pair",
                metavar="SELLER_CONFIG",
                help="Offline controlled TEST comparison. Use --config for the buyer. Checks addresses and scope only, without signing or contacting a node.",
            )
            group.add_argument(
                "--collect-through",
                type=int,
                help="Explicit paired full-range history review through this finalized height",
            )
            group.add_argument(
                "--review-scope",
                action="store_true",
                help="Compute public route and seller digests offline without probing OWS",
            )
            group.add_argument("--order", type=int)
            group.add_argument("--agent-id", type=int)
        else:
            sub.add_argument(
                "--snapshot",
                help="Offline JSON snapshot. No RPC, wallet or URL fetching.",
            )
            sub.add_argument(
                "--archive",
                action="append",
                default=[],
                help="Original public JSON file or directory, matched by digest. Repeat as needed.",
            )
            sub.add_argument(
                "--text",
                help="Numeric input matches an exact agent ID. Text searches one profile at a time within the selected snapshot or configured chain range.",
            )
    return p


def filtered(found, query):
    if query is None:
        return found
    term = query.strip().casefold()
    require(term, "Empty search term")

    def matches(row):
        if term.isdecimal():
            return str(row.get("agentId", "")) == term
        return term in json.dumps(row, ensure_ascii=False).casefold()

    return {**found, "profiles": [row for row in found["profiles"] if matches(row)]}


def selected(args, c, permit=None):
    from .ows_live import Session
    from .admission import check_release, trusted

    require(
        args.ows_cli and args.ows_home and args.wallet_name and c.get("stateDir"),
        "Select an explicit OWS account and journal",
    )
    admission = None
    if c["chainId"] != 31337:
        require(args.release and args.reviewer, "A signed route review is required")
        admission = dict(
            release=read_file(args.release),
            reviewer=args.reviewer,
            testReviewer=args.test_reviewer,
        )
        trusted(args.ows_home, c, admission)
        record = check_release(c, admission, getattr(args, "action", None))
        if getattr(args, "check_account", False):
            require(
                {"delegate", "accept", "clearDelegate"} <= set(record["actions"]),
                "Seller actions not reviewed",
            )
        if permit is not None:
            admission["consentProof"] = permit.pop("consentProof")
    else:
        require(
            c.get("softwareOnly") is True
            and not args.release
            and not args.reviewer
            and not args.test_reviewer,
            "Only an isolated software receiver",
        )
    return (
        Session(
            binary=args.ows_cli,
            home=args.ows_home,
            name=args.wallet_name,
            index=c["index"],
            registration=admission,
        ),
        admission,
    )


def _public_peer(path):
    peer = read_file(path)
    require(
        not {
            "walletName",
            "ows",
            "walletPath",
            "vaultHome",
            "executable",
            "command",
            "keyPath",
        }.intersection(peer),
        "Supply only public client settings",
    )
    return peer


def dispatch(args):
    if args.contract:
        return contract()
    if not args.cmd:
        raise ValueError("Select a command")
    if args.cmd == "status" and args.probe_ows is not None:
        require(
            args.test_pair is None
            and args.test_peer is None
            and not args.read_pin
            and args.collect_through is None
            and not any(
                (
                    args.check_account,
                    args.ows_cli,
                    args.ows_home,
                    args.reviewer,
                    args.test_reviewer,
                    args.release,
                    args.wallet_name,
                    args.config,
                )
            )
            and args.wallet_profile is None
            and args.block is None
            and not args.review_scope
            and args.request is None
            and args.order is None
            and args.agent_id is None,
            "Use the explicit OWS probe alone, without configuration or data",
        )
        from .probe import probe

        return dict(walletReport=probe(args.probe_ows), publicExecution=False)
    c = read_file(args.config) if args.config else {}
    check_version(c)
    paired_mode = "readerProfile" in c
    if not paired_mode:
        require(
            getattr(args, "read_pin", None) is None
            and getattr(args, "collect_through", None) is None,
            "No paired profile selected",
        )
    require(
        not set(c).intersection(
            (
                "vaultHome",
                "walletName",
                "walletPath",
                "ows",
                "keyPath",
                "probeOws",
                "probe-ows",
                "probe_ows",
                "executable",
                "command",
            )
        ),
        "Provide a capability profile or public fingerprint, never a wallet location",
    )
    require(
        not set(c).intersection(("block", "blockNumber", "blockHash", "fixedBlock")),
        "Use --block on status only",
    )
    if getattr(args, "test_pair", None) is not None:
        require(
            args.config
            and args.test_peer is None
            and not any(
                (
                    args.check_account,
                    args.ows_cli,
                    args.ows_home,
                    args.wallet_name,
                    args.reviewer,
                    args.test_reviewer,
                    args.release,
                    args.wallet_profile,
                )
            )
            and args.block is None
            and args.read_pin is None,
            "Use the offline TEST comparison alone",
        )
        from .execution import check_test_pair
        from .common import digest

        seller = _public_peer(args.test_pair)
        roles = check_test_pair(c, seller)
        return dict(
            chainId=84532,
            roleDigest=digest(roles),
            trustDigest=c["trustDigest"],
            addressesDistinct=True,
            controlVerified=False,
            signaturesVerified=False,
            verifiedNetwork=False,
            authorized=False,
            executable=False,
            notice="Controlled TEST. Shared control is permitted. This check grants no authority and proves no independent control.",
        )
    if getattr(args, "wallet_name", None):
        c["walletName"] = args.wallet_name
    active = (
        getattr(args, "check_account", False)
        or getattr(args, "prepare_ows", False)
        or bool(getattr(args, "send_on", None))
    )
    peer_file = getattr(args, "test_peer", None)
    if active and "testRoles" in c:
        from .execution import check_test_pair

        require(peer_file, "Supply the other controlled TEST configuration")
        peer = _public_peer(peer_file)
        if c["wallet"] == c["testRoles"]["buyer"]:
            check_test_pair(c, peer)
        else:
            check_test_pair(peer, c)
    else:
        require(
            peer_file is None,
            "Use the peer option only for active controlled TEST steps",
        )
    if active and c.get("chainId") == 84532:
        from .execution import check

        check(c)
    if "executionProfile" in c:
        require(
            not getattr(args, "snapshot", None),
            "Do not combine a reviewed execution configuration with an offline snapshot",
        )
    if not active:
        require(
            not any(
                getattr(args, k, None)
                for k in ("ows_cli", "ows_home", "reviewer", "release", "test_reviewer")
            ),
            "Select preparation or delivery explicitly",
        )
    if paired_mode:
        from . import paired

        require(
            args.cmd in ("status", "find", "plan")
            and not active
            and not getattr(args, "request", None)
            and not getattr(args, "wallet_name", None)
            and not getattr(args, "wallet_profile", None)
            and not getattr(args, "snapshot", None),
            "Paired inspection cannot use a wallet, submit, recover or replay offline files",
        )
        inspection = paired.review(c)
        if getattr(args, "review_scope", False):
            require(
                args.read_pin is None and args.block is None,
                "Review the paired scope offline by itself",
            )
            return inspection
        require(
            args.read_pin == inspection["readScope"],
            "Provide the independently reviewed read scope",
        )
        if getattr(args, "collect_through", None) is not None:
            from .history import collect
            from .common import digest

            require(
                args.block is None
                and not {"historyDigest", "historyPrefix"}.intersection(c),
                "History collection starts with a clean explicit route",
            )
            require(
                uint(args.collect_through) >= uint(c["fromBlock"]) > 0,
                "Invalid history cutoff",
            )
            prefix = collect(c, args.collect_through, paired.readers(c))
            return dict(
                historyPrefix=prefix,
                historyDigest=digest(prefix),
                authorized=False,
                executable=False,
            )
    if active:
        require(
            c.get("rpc")
            and not c.get("offlineRecords")
            and not getattr(args, "preview_only", False),
            "Conflicting execution flags",
        )
        if args.cmd == "execute":
            require(
                args.send_on
                == {31337: "software", 84532: "base-sepolia", 8453: "base-mainnet"}[
                    c["chainId"]
                ],
                "Different delivery network",
            )
        elif args.cmd == "status":
            require(
                args.agent_id is not None
                and args.block is None
                and args.wallet_profile is None,
                "Use account inspection with agent ID only",
            )
        else:
            require(
                args.action not in READ and args.action not in ("deliver", "review"),
                "No wallet needed for this action",
            )
    if args.cmd == "execute" and not active:
        require(
            c.get("chainId") == 31337 and c.get("local") is True,
            "Explicit network permission required",
        )
    if args.cmd == "status":
        if args.review_scope:
            from .common import digest, scope

            require(
                not active
                and args.block is None
                and not args.wallet_profile
                and c.get("walletName")
                and c.get("chainId") in (84532, 8453),
                "Supply the route and wallet name for offline review",
            )
            return dict(
                scope=scope(c),
                sellerDigest=digest(c.get("trustedSeller")),
                **(
                    {
                        "controlledTest": True,
                        "roleDigest": digest(c["testRoles"]),
                        "controlVerified": False,
                    }
                    if "testRoles" in c
                    else {}
                ),
                **(
                    {
                        "executionProfile": c["executionProfile"],
                        "primary": c["rpc"],
                        "secondaryReadOnly": c["secondaryRpc"],
                        "historyDigest": c.get("historyDigest"),
                        "trustKey": "84532:" + c["executionProfile"],
                    }
                    if "executionProfile" in c
                    else {}
                ),
                chainId=c["chainId"],
                wallet=c["wallet"],
                index=uint(c["index"], 31),
                authorized=False,
                verifiedNetwork=False,
            )
        if args.block is not None:
            require(
                not args.request and args.agent_id is None and c.get("rpc"),
                "Fixed blocks are for chain or order status only",
            )
            uint(args.block, 64)
    if args.cmd == "find" and args.snapshot:
        found = discovery.catalog(
            parse(Path(args.snapshot).read_bytes()),
            discovery.archive(args.archive),
            now(),
        )
        return dict(
            source="offline", verifiedNetwork=False, **filtered(found, args.text)
        )
    if c.get("offlineRecords") is True:
        require(
            c.get("local") is True and c.get("chainId") == 31337 and not c.get("rpc"),
            "Offline notes require a local scope",
        )
        if args.cmd == "plan":
            require(
                args.action in ("deliver", "review"),
                "Offline mode records delivery or review notes only",
            )
            body = prepare(
                c, None, args.action, read_json(sys.stdin.buffer.read(1048577))
            )
            if args.preview_only:
                return dict(plan=body, authorized=False, executable=False)
            with closing(database(c)) as db:
                return journal.put(db, c, body)
        if args.cmd == "execute":
            with closing(database(c)) as db:
                return journal.execute(db, c, None, args.ref, read_file(args.approval))
        if args.cmd == "status" and args.request:
            with closing(database(c)) as db:
                return journal.status(
                    db, c, None, *journal.lookup(db, c, request=args.request)
                )
    if not c.get("rpc"):
        require(
            args.cmd in ("find", "status")
            and not (
                getattr(args, "request", None)
                or getattr(args, "agent_id", None) is not None
                or getattr(args, "order", None) is not None
            ),
            "A route is required",
        )
        return dict(
            json.loads(files("ravenport").joinpath("networks.json").read_bytes()),
            profiles=[],
            walletReport=describe(c, getattr(args, "wallet_profile", None)),
            notice="No node selected. No live coverage or transaction permission.",
        )
    if args.cmd == "execute":
        require(c.get("stateDir"), "Select an existing journal")
    if args.cmd == "status" and args.request:
        with closing(database(c)) as db:
            row, body = journal.lookup(db, c, request=args.request)
            try:
                read = rpc(c)
            except Exception:
                read = None
            return journal.status(db, c, read, row, body)
    if paired_mode:
        with paired.snapshot(c, paired.readers(c), getattr(args, "block", None)) as (
            read,
            head,
        ):
            output = _operation(args, c, read)
        output.update(
            authorized=False,
            executable=False,
            publicExecution=False,
            observation="paired finalized read",
            readScope=inspection["readScope"],
            readSources=inspection["sources"],
            observedHeight=int(head["number"], 16),
            observedHash=head["hash"],
            stateRoot=head["stateRoot"],
            receiptsRoot=head["receiptsRoot"],
        )
        return output
    return _operation(args, c, rpc(c))


def _operation(args, c, read):
    if args.cmd == "status":
        profile = describe(c, args.wallet_profile)
    if args.cmd == "find":
        s = route(c, read)
        fetch = discovery.archive(args.archive)
        with window(read, s.tag, s.hash) as covered:
            snap = discovery.scan(
                covered,
                "explicit-node",
                s.chain,
                s.proxy,
                s.registry(),
                c["fromBlock"],
                s.tag,
                fetch,
                s.now,
                step=150,
                implementations=[c["implementation"]],
                note_implementations=c.get("noteImplementations", []),
            )
        if "historyDigest" in c:
            require(snap["scope"]["blockHash"] == s.hash, "Discovery cutoff changed")
        found = discovery.catalog(snap, fetch, s.now)
        return filtered(found, args.text)
    if args.cmd == "status":
        if args.agent_id is not None:
            session = selected(args, c)[0] if args.check_account else None
            return dict(
                capability=capability(c, read, args.agent_id, session=session),
                walletReport=profile,
            )
        fixed = hex(args.block) if args.block is not None else "latest"
        s = route(c, read, fixed)
        info = dict(
            chainId=s.chain,
            proxy=s.proxy,
            nesp=s.core,
            protocol=36,
            block=s.tag,
            blockNumber=int(s.tag, 16),
            blockHash=s.hash,
            fee=s.fee(0),
            walletReport=profile,
            publicExecution=False,
            observation="one read endpoint",
        )
        if args.order is not None:
            oid = uint(args.order)
            record, phase, deadline = s.order(oid)
            reg = s.registration(oid)
            info.update(
                orderId=oid,
                order=record,
                phase=phase,
                deadline=deadline,
                commitmentVerified=s.hash_verified,
                burn=s.burn(oid, record),
                termsHash=s.observed_hash,
                proposal=s.offer,
                registered=reg[0] != bytes(32),
                contractorBound=reg[2],
                marketAttributionVerified=False,
            )
            if not s.hash_verified:
                info["warning"] = (
                    "Expired proposal is hidden. Stored commitment cannot be reconstructed."
                )
        if "wallet" in c:
            from .market.listings import address

            w = address(c["wallet"])
            info["balanceWei"] = int(read("eth_getBalance", w, s.tag), 16)
            info["nonce"] = int(read("eth_getTransactionCount", w, s.tag), 16)
            code = read("eth_getCode", w, s.tag)
            info["delegationTarget"] = (
                "0x" + code[8:]
                if code.startswith("0xef0100") and len(code) == 48
                else None
            )
            info["hasCode"] = code != "0x"
        s.check()
        return info
    if args.cmd == "plan":
        intent = read_json(sys.stdin.buffer.read(1048577))
        check_version({**intent, "network": c.get("network")})
        if args.prepare_ows:
            session, admission = selected(args, c)
            body = prepare(c, read, args.action, intent, session=session)
            from .release_guard import review_plan

            review_plan(c, body)
            with closing(database(c)) as db:
                result = journal.put(db, c, body)
            if admission:
                from .common import digest

                result["releaseDigest"] = digest(admission["release"]["record"])
            step = body["step"]
            result["review"] = dict(
                network=c.get("network", "software"),
                index=c["index"],
                wallet=c["wallet"],
                roleAction=step["action"],
                gasPayer=step["payer"],
                destination=step["to"],
                nativeValueWei=step["valueWei"],
                networkCostBoundWei=body.get("feeBounds", {}).get(
                    "totalMaxWei", step["gasCostLimitWei"]
                ),
                exitReserveWei=body["exitReserveWei"],
                feeRecipient=c.get("recipient"),
                feeBps=c.get("bps"),
                authorizationTarget=step["authorizationTarget"],
                reviewBy=body["expiresAt"],
                **(
                    {"controlledTest": True, "independentControlClaimed": False}
                    if "testRoles" in c
                    else {}
                ),
                warning="Verify the full plan against the spending mandate. Local expiry cannot revoke a signed delegation.",
            )
            return result
        dry = (
            args.preview_only
            or c["chainId"] != 31337
            or args.action not in ("deliver", "review")
        )
        body = prepare(c, read, args.action, intent, dry=dry)
        if args.action in READ:
            return dict(result=body, authorized=False, executable=False)
        if dry:
            return dict(
                plan=body,
                authorized=False,
                executable=False,
                walletReport=describe(c),
                reason="No sending authority in preview mode. Check all preconditions before any separate authorization.",
            )
        with closing(database(c)) as db:
            return journal.put(db, c, body)
    active = bool(args.send_on)
    permit = read_file(args.approval)
    with closing(database(c)) as db:
        _, body = journal.lookup(db, c, ref=args.ref)
        require(
            active == ("step" in body),
            "An explicit network must match a transaction plan",
        )
        session, admission = selected(args, c, permit) if active else (None, None)
        if admission:
            from .admission import consent

            consent(c, body, permit, admission)
        return journal.execute(
            db, c, read, args.ref, permit, session=session, admission=admission
        )


def main():
    try:
        result = dispatch(parser().parse_args())
        status = result.get("state")
        code = (
            4
            if status in ("unknown", "submitting", "pending")
            else 5 if status in ("rejected", "reverted", "unverified") else 0
        )
    except (KeyError, TypeError, json.JSONDecodeError):
        result, code = {"error": "Missing field or invalid JSON input"}, 2
    except ValueError as e:
        result, code = {
            "error": (
                str(e)[:160]
                if type(e) is ValueError
                and str(e).isascii()
                and not any(x in str(e) for x in ("\n", "'", "0x", "/"))
                else "Input or business precondition rejected"
            )
        }, 3
    except Exception:
        result, code = {
            "error": "Read or execution stopped. Use status before any further action."
        }, 4
    print(
        json.dumps(
            dict(result, ok=code == 0, exitCode=code),
            ensure_ascii=True,
            allow_nan=False,
        )
    )
    return code
