"""Offline software acceptance. No node, executable wallet, account files or network."""

import json
import sqlite3
import unittest
from copy import deepcopy
from unittest.mock import patch

from eth_abi import decode
from eth_utils import keccak
from ravenport import cli, common, journal, planning


def address(n):
    return f"0x{n:040x}"


def word(n):
    return f"0x{n:064x}"


ZERO, BUY, SELL, PROXY, CORE, REG, HELPER, TARGET = map(address, range(8))
CHAIN = 31337
TX = word(930)
NOW = 1800000000


def settings():
    return dict(
        local=True,
        chainId=CHAIN,
        wallet=BUY,
        proxy=PROXY,
        nesp=CORE,
        registry=REG,
        delegate=HELPER,
        delegateHash=word(99),
        executor=TARGET,
        recipient=address(8),
        bps=10,
        maxBps=10,
    )


def capability():
    return dict(
        chainId=CHAIN,
        wallet=SELL,
        registry=REG,
        agentId=22,
        proxy=PROXY,
        nesp=CORE,
        delegate=HELPER,
        checkedAt=NOW - 5,
        validUntil=NOW + 300,
        authority=False,
        capabilities=dict(send=True, delegate=True, clear=True),
    )


def intent():
    return dict(
        requestId="TEST-quoted",
        expiresAt=NOW + 90,
        agreement="TEST-invoice",
        amount=100000,
        expectedE=100000,
        agreedPrice=100000,
        minNet=99900,
        escrow=100000,
        token=ZERO,
        bondToken=ZERO,
        bondRequired=20000,
        dueSec=3600,
        revSec=3600,
        disSec=3600,
        maxDueSec=3600,
        maxRevSec=3600,
        consent=1,
        policy=1,
        mode="selected",
        buyerId=7,
        agentId=7,
        buyerRegistry=REG,
        client=BUY,
        sellerOwner=SELL,
        sellerId=22,
        sellerProof=capability(),
        listingKind=0,
        publisherId=22,
        listingUri="https://test.invalid/TEST-quote",
        listingHash=word(345),
        exitReserveWei=10**12,
        maxFeeWei=10**14,
    )


class View:
    """Small static projection. No ABI execution, address lookup or data fetching."""

    wallet, chain, core, proxy = BUY, CHAIN, CORE, PROXY
    tag, hash, now = "0xa", word(10), NOW
    contractor = ZERO

    def registry(self):
        return REG

    def view(self, target, method, types=(), args=(), returns=None):
        if target == REG and method == "ownerOf":
            return ({7: BUY, 22: SELL}[args[0]],)
        raise AssertionError(method)

    def pin(self, target, expected):
        assert (target, expected) == (HELPER, word(99))

    def r(self, method, who, tag):
        assert method == "eth_getCode" and who == SELL and tag == self.tag
        return "0x"

    def order(self, oid):
        assert oid == 23
        return {"client": BUY, "contractor": self.contractor}, 0, None


class Offline(unittest.TestCase):
    def setUp(self):
        self.c = settings()
        self.c["trustedSeller"] = capability()
        self.s = View()
        self.p = intent()
        for target in ("socket.socket", "subprocess.Popen"):
            guard = patch(target, side_effect=AssertionError("No I/O in this suite"))
            guard.start()
            self.addCleanup(guard.stop)
        for module in (planning, journal):
            clock = patch.object(module, "now", return_value=NOW)
            clock.start()
            self.addCleanup(clock.stop)


class TestEligibility(Offline):
    def check(self, action, data):
        planning.eligibility(self.c, self.s, dict(data, action=action))

    def test_selected_checks_precede_deposit(self):
        self.check("create", self.p)
        self.check("assign", dict(self.p, contractor=SELL, orderId=23))
        for key in ("send", "delegate", "clear"):
            with self.subTest(key=key):
                # Match the approved record, but withdraw exactly one capability.
                proof = capability()
                proof["capabilities"][key] = False
                self.c["trustedSeller"] = deepcopy(proof)
                with self.assertRaises(ValueError):
                    self.check("create", dict(self.p, sellerProof=proof))

    def test_selected_wrong_owner_expired_or_wrong_route(self):
        for differences in (
            dict(wallet=BUY),
            dict(validUntil=NOW),
            dict(checkedAt=NOW + 1),
            dict(chainId=84532),
            dict(proxy=CORE),
            dict(agentId=7),
        ):
            proof = dict(capability(), **differences)
            self.c["trustedSeller"] = deepcopy(proof)
            with self.subTest(fields=list(differences)), self.assertRaises(ValueError):
                self.check("create", dict(self.p, sellerProof=proof))

    def test_no_early_designation_or_unchecked_substitution(self):
        with self.assertRaises(ValueError):
            self.check("create", dict(self.p, contractor=SELL))
        with self.assertRaises(ValueError):
            self.check("assign", dict(self.p, contractor=address(11), orderId=23))

    def test_bounty_selection_has_a_later_gate(self):
        bounty = dict(
            self.p,
            mode="bounty",
            listingKind=1,
            publisherId=7,
            prefundConsent=True,
            exitTerms="TEST unaccepted: cancel and withdraw",
        )
        for key in ("sellerOwner", "sellerProof", "sellerId"):
            del bounty[key]
        self.check("create", bounty)
        self.check("fund", dict(bounty, orderId=23))
        for change in (
            dict(prefundConsent=False),
            dict(exitTerms=" "),
            dict(listingKind=0),
        ):
            with self.subTest(change=change), self.assertRaises(ValueError):
                self.check("create", dict(bounty, **change))
        choosing = dict(
            bounty, orderId=23, contractor=SELL, sellerId=22, sellerOwner=SELL
        )
        with self.assertRaises(ValueError):
            self.check("assign", dict(choosing, sellerProof=None))
        self.check("assign", dict(choosing, sellerProof=capability()))
        self.s.contractor = SELL
        with self.assertRaises(ValueError):
            self.check("fund", dict(bounty, orderId=23))

    def test_wrong_chain_and_expiry_stop_before_reads(self):
        def no_read(*args):
            self.fail("invalid intent reached a read")

        for changes in (dict(chainId=84532), dict(expiresAt=NOW)):
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                planning.prepare(self.c, no_read, "create", dict(self.p, **changes))

    def test_no_unreviewed_calldata_or_duplicate_keys(self):
        for raw in (
            b'{"payload":"TEST"}',
            b'{"a":{"calls":[]}}',
            b'{"amount":1,"amount":2}',
            b'{"amount":1.5}',
        ):
            with self.subTest(raw=raw), self.assertRaises(ValueError):
                common.read_json(raw)

    def test_cli_request_lookup_preserves_identifier(self):
        args = cli.parser().parse_args(["status", "--request", "TEST-quoted"])
        self.assertEqual(args.request, "TEST-quoted")


def body_for(config):
    listing = dict(
        status="verified",
        block="0xa",
        blockHash=word(10),
        listingHash=word(345),
        owner=SELL,
        publisherId=22,
    )
    preview = dict(
        action="delegate",
        orderId=23,
        chainId=CHAIN,
        version=36,
        wallet=SELL,
        nesp=CORE,
        proxy=PROXY,
        observedAt=NOW,
        block="0xa",
        blockHash=word(10),
        listingCheck=listing,
        termsHash=word(29),
        bondRequired=20000,
        escrow=100000,
        calls=[dict(to=TARGET, data="0x", value="0x0")],
    )
    step = dict(
        chainId=CHAIN,
        action="delegate",
        sender=SELL,
        payer=SELL,
        actor=SELL,
        nonce=3,
        to=TARGET,
        data="0x",
        valueWei=0,
        gasLimit=50000,
        maxFeePerGas=10,
        maxPriorityFeePerGas=1,
        gasCostLimitWei=500000,
        authorizationTarget=HELPER,
        authorizationNonce=4,
        expiresAt=NOW + 90,
        requestId="TEST-step",
        broadcaster="ows",
    )
    return dict(
        requestId="TEST-step",
        scope=common.scope(config),
        action="delegate",
        expiresAt=NOW + 90,
        intent={"orderId": 23},
        preview=preview,
        step=step,
    )


class FakeHistory:
    def __init__(self):
        position = dict(
            blockNumber="0xb",
            blockHash=word(11),
            transactionIndex="0x0",
            type="0x4",
            to=TARGET,
            **{"from": SELL},
        )
        self.tx = dict(
            position,
            hash=TX,
            input="0x",
            value="0x0",
            chainId=hex(CHAIN),
            nonce="0x3",
            gas=hex(50000),
            maxFeePerGas="0xa",
            maxPriorityFeePerGas="0x1",
            accessList=[],
            authorizationList=[dict(chainId=hex(CHAIN), address=HELPER, nonce="0x4")],
        )
        self.receipt = dict(
            position,
            transactionHash=TX,
            logs=[],
            status="0x1",
            effectiveGasPrice="0x6",
            gasUsed=hex(42000),
        )
        self.marker = "0xef0100" + HELPER[2:]
        self.visible = True

    def __call__(self, method, *args):
        if method == "eth_getBlockByNumber":
            height = (
                11
                if args[0] == "latest" and self.visible
                else (10 if args[0] == "latest" else int(args[0], 16))
            )
            rows = [self.tx if args[1] else TX] if self.visible and height == 11 else []
            return dict(
                number=hex(height),
                hash=word(height),
                timestamp=hex(NOW),
                parentHash=word(height - 1),
                baseFeePerGas="0x5",
                transactions=rows,
            )
        if method == "eth_getCode":
            return self.marker if self.visible else "0x"
        if method == "eth_getTransactionCount":
            return "0x5" if self.visible else "0x3"
        if method in ("eth_getTransactionReceipt", "eth_getTransactionByHash"):
            assert args == (TX,)
            return self.receipt if method == "eth_getTransactionReceipt" else self.tx
        if method == "eth_chainId":
            return hex(CHAIN)
        raise AssertionError(method)


class TestRecovery(Offline):
    def setUp(self):
        super().setUp()
        self.c["wallet"] = SELL
        # Use the product schema, with a fake directory and an in-memory DB.
        self.c["stateDir"] = "TEST-memory-only"
        conn = sqlite3.connect(":memory:")
        self.addCleanup(conn.close)
        with (
            patch.object(common, "Path") as path,
            patch.object(common.sqlite3, "connect", return_value=conn),
        ):
            root = path.return_value
            root.resolve.return_value = root
            root.stat.return_value.st_uid = common.os.getuid()
            root.stat.return_value.st_mode = 0o700
            root.__truediv__.return_value.is_symlink.return_value = False
            self.db = common.database(self.c)
        self.body = body_for(self.c)
        self.read = FakeHistory()
        self.ref = journal.put(self.db, self.c, self.body)["planRef"]
        self.permit = dict(approved=True, planRef=self.ref, expiresAt=NOW + 60)
        wallet = patch.object(journal.wallet, "submit", return_value=TX)
        self.submit = wallet.start()
        self.addCleanup(wallet.stop)
        plan = patch.object(journal, "prepare", return_value=deepcopy(self.body))
        self.plan = plan.start()
        self.addCleanup(plan.stop)

    def execute(self):
        return journal.execute(self.db, self.c, self.read, self.ref, self.permit)

    def recover(self):
        row, body = journal.lookup(self.db, self.c, request="TEST-step")
        return journal.status(self.db, self.c, self.read, row, body)

    def test_lost_confirmation_resolves_without_resubmission(self):
        self.submit.side_effect = RuntimeError("TEST response lost")
        self.read.visible = False
        self.assertEqual(self.execute()["state"], "unknown")
        with self.assertRaises(ValueError):
            self.execute()
        self.read.visible = True
        for _ in range(2):
            result = self.recover()
            self.assertEqual(result["txHash"], TX)
            self.assertEqual(result["state"], "confirmed")
            self.assertTrue(result["needsClear"])
            self.assertEqual(result["feeWei"], 252000)
        with self.assertRaises(ValueError):
            self.execute()
        self.submit.assert_called_once()

    def test_missing_receipt_stays_pending(self):
        rc, self.read.receipt = self.read.receipt, None
        self.assertEqual(self.execute()["state"], "pending")
        with self.assertRaises(ValueError):
            self.execute()
        self.read.receipt = rc
        self.assertEqual(self.recover()["state"], "confirmed")
        self.submit.assert_called_once()

    def test_failed_call_does_not_imply_removed_delegation(self):
        self.read.receipt["status"] = "0x0"
        r = self.execute()
        self.assertEqual(r["state"], "reverted")
        self.assertTrue(r["needsClear"])
        self.assertEqual(r["feeWei"], 252000)
        self.submit.assert_called_once()

    def test_no_applied_delegation_does_not_confirm(self):
        self.read.marker = "0x"
        self.assertEqual(self.execute()["state"], "unverified")

    def test_mismatched_authorization_nonce_does_not_confirm(self):
        self.read.tx["authorizationList"][0]["nonce"] = "0x3"
        self.assertIn(self.execute()["state"], {"unverified", "unknown"})

    def test_mismatched_receipt_location_does_not_confirm(self):
        self.read.receipt["blockHash"] = word(91)
        self.assertIn(self.execute()["state"], {"unverified", "unknown"})

    def test_clear_requires_absent_marker_and_two_nonce_advances(self):
        clear = deepcopy(self.body)
        clear.update(action="clearDelegate")
        clear["preview"].update(action="clearDelegate")
        clear["step"].update(action="clearDelegate", authorizationTarget=ZERO)
        self.read.marker = "0x"
        self.read.tx["authorizationList"][0]["address"] = ZERO
        self.assertTrue(journal.matches(self.read.tx, clear["step"]))
        journal.effects(self.read, clear, self.read.receipt)
        self.read.marker = "0xef0100" + HELPER[2:]
        with self.assertRaises(ValueError):
            journal.effects(self.read, clear, self.read.receipt)
        self.read.marker = "0x"

        def read(method, *args):
            return (
                "0x4"
                if method == "eth_getTransactionCount"
                else self.read(method, *args)
            )

        with self.assertRaises(ValueError):
            journal.effects(read, clear, self.read.receipt)

    def test_existing_purchase_cannot_be_repeated_under_another_request_id(self):
        def reserve(request_id, nonce):
            plan = deepcopy(self.body)
            plan.update(action="create", requestId=request_id)
            plan["intent"] = dict(agreement="TEST-one-purchase")
            plan["step"].update(action="create", nonce=nonce, requestId=request_id)
            plan["preview"].update(action="create")
            ref = journal.put(self.db, self.c, plan)["planRef"]
            journal.reserve(self.db, self.c, ref, plan)
            return ref

        ref = reserve("TEST-first", 4)
        # Model a confirmed create followed by a failed registration. A different
        # funding nonce must not make the already-fulfilled purchase new.
        with self.db:
            self.db.execute("UPDATE requests SET state='confirmed' WHERE ref=?", (ref,))
        with self.assertRaises((ValueError, sqlite3.IntegrityError)):
            reserve("TEST-replacement", 5)
        self.submit.assert_not_called()

    def test_request_replay_cannot_change_terms_before_dispatch(self):
        same = journal.put(self.db, self.c, self.body)
        self.assertEqual(same["planRef"], self.ref)
        changed = deepcopy(self.body)
        changed["preview"]["termsHash"] = word(54)
        with self.assertRaises(ValueError):
            journal.put(self.db, self.c, changed)
        self.submit.assert_not_called()

    def test_changed_chain_does_not_confirm(self):
        self.read.tx["chainId"] = hex(84532)
        self.assertIn(self.execute()["state"], {"unverified", "unknown"})

    def test_new_block_alone_is_not_a_change_of_terms(self):
        fresh = self.plan.return_value["preview"]
        fresh.update(block="0xb", blockHash=word(11), observedAt=NOW + 1)
        fresh["listingCheck"].update(block="0xb", blockHash=word(11))
        self.assertEqual(
            journal.stable(self.plan.return_value), journal.stable(self.body)
        )
        for key, change in (
            ("publisherId", 24),
            ("listingHash", word(44)),
            ("owner", BUY),
        ):
            trial = deepcopy(self.plan.return_value)
            trial["preview"]["listingCheck"][key] = change
            self.assertNotEqual(journal.stable(trial), journal.stable(self.body))

    def test_terms_change_stops_before_submission(self):
        self.plan.return_value["preview"]["bondRequired"] += 1
        with self.assertRaises(ValueError):
            self.execute()
        self.submit.assert_not_called()

    def test_expiry_and_unrelated_approval_stop_before_submission(self):
        for changes in (
            dict(expiresAt=NOW),
            dict(expiresAt=NOW + 91),
            dict(approved=False),
            dict(planRef=word(91)),
        ):
            original = self.permit
            self.permit = dict(original, **changes)
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                self.execute()
            self.permit = original
        self.submit.assert_not_called()

    def test_persisted_body_must_match_reference(self):
        changed = deepcopy(self.body)
        changed["step"]["valueWei"] = 1
        self.db.execute(
            "UPDATE requests SET body=? WHERE ref=?", (json.dumps(changed), self.ref)
        )
        with self.assertRaises(ValueError):
            self.execute()
        self.submit.assert_not_called()

    def test_scope_change_cannot_claim_old_request(self):
        self.c["chainId"] = 84532
        with self.assertRaises(ValueError):
            journal.lookup(self.db, self.c, ref=self.ref)
        self.submit.assert_not_called()


class TestPublication(Offline):
    def setUp(self):
        super().setUp()
        digest = word(9300)
        self.log = dict(
            address=PROXY,
            blockNumber="0xb",
            blockHash=word(11),
            transactionHash=TX,
            transactionIndex="0x0",
            logIndex="0x0",
            removed=False,
            data="0x",
            topics=[
                "0x" + keccak(text="Published(address,uint256,bytes32)").hex(),
                word(int(REG, 16)),
                word(22),
                digest,
            ],
        )
        self.receipt = dict(
            transactionHash=TX,
            blockNumber="0xb",
            blockHash=word(11),
            transactionIndex="0x0",
            status="0x1",
            logs=[self.log],
            to=PROXY,
            **{"from": SELL},
        )
        self.body = dict(
            action="publish",
            step=dict(sender=SELL, to=PROXY, chainId=CHAIN),
            preview=dict(agentId=22, registry=REG, contentHash=digest),
        )

    def test_fully_indexed_publication(self):
        journal.effects(FakeHistory(), self.body, self.receipt)

    def test_unindexed_or_inconsistent_events_are_rejected(self):
        topics = self.log["topics"]
        for change in (
            dict(topics=topics[:3], data=topics[3]),
            dict(data=topics[3]),
            dict(topics=topics[:3] + [word(83)]),
            dict(removed=True),
            dict(address=REG),
        ):
            rec = dict(self.receipt, logs=[dict(self.log, **change)])
            with self.subTest(keys=list(change)), self.assertRaises(ValueError):
                journal.effects(FakeHistory(), self.body, rec)


class TestSelectedCreation(Offline):
    """Only the discovery result and RPC source are doubles. Check actual software encoding."""

    def create_from(self, mode, advertised_seller=SELL):
        from ravenport.port.issue36 import listing, planner, protocol

        def read(method, *args):
            if method == "eth_call":
                return word(23)
            if method == "eth_getTransactionCount":
                return "0x0"
            if method == "eth_getBalance":
                return hex(10**16)
            raise AssertionError(method)

        class Snapshot(View):
            def __init__(self, _, request):
                self.p = request

            def view(self, target, method, *args, **kwargs):
                if method == "paused":
                    return (False,)
                return super().view(target, method, *args, **kwargs)

            def funds(self, token, amount):
                return amount

            def fee(self, _):
                return address(8), 10, 2

            def market(self):
                pass

            def validator(self):
                pass

            def check(self):
                pass

        req = dict(self.p, mode=mode, profileText="TEST-publication")
        terms = {
            k: req[k]
            for k in (
                "token",
                "bondToken",
                "bondRequired",
                "dueSec",
                "revSec",
                "disSec",
                "maxDueSec",
                "maxRevSec",
                "consent",
            )
        }
        terms["nesp"] = f"eip155:{CHAIN}:{CORE}"
        doc = dict(price=100000, settlement=terms)
        if mode == "selected":
            doc["contractor"] = advertised_seller
        else:
            req.update(
                listingKind=1,
                publisherId=7,
                prefundConsent=True,
                exitTerms="TEST unassigned cancellation, buyer withdrawal",
            )
            for key in ("sellerOwner", "sellerId", "sellerProof"):
                del req[key]
        req["listingText"] = common.canonical(doc)
        req["listingHash"] = "0x" + keccak(text=req["listingText"]).hex()
        row = dict(
            status="verified",
            listingKind=req["listingKind"],
            terms=doc,
            listingUri=req["listingUri"],
            listingHash=req["listingHash"],
        )
        source = dict(owner=SELL if mode == "selected" else BUY, listings=[row])
        with (
            patch.object(planning, "Snapshot", Snapshot),
            patch.object(planner, "Snapshot", Snapshot),
            patch.object(listing, "_published", return_value=source),
            patch.object(
                planning.wallet,
                "capabilities",
                return_value=capability()["capabilities"],
            ),
        ):
            plan = planning.prepare(self.c, read, "create", req)
        preview = plan["preview"]
        self.assertEqual(preview["listingCheck"]["status"], "verified")
        self.assertEqual(preview["initial"]["contractor"], ZERO)
        self.assertEqual(preview["initial"]["policy"], 1)
        self.assertEqual(plan["step"]["valueWei"], req["amount"])
        self.assertEqual(plan["step"]["to"], CORE)
        encoded = bytes.fromhex(plan["step"]["data"][10:])
        fields, amount = decode([protocol.TERMS, "uint256"], encoded)
        self.assertEqual((fields[1], amount), (ZERO, req["amount"]))
        self.assertNotIn("orderId", preview)
        return preview

    def test_known_seller_original_verified_but_no_early_assignment(self):
        p = self.create_from("selected")
        self.assertEqual(p["listingCheck"]["signedSellerWallet"], SELL)
        with self.assertRaises(ValueError):
            self.create_from("selected", advertised_seller=address(44))

    def test_unassigned_bounty_uses_no_seller_identity(self):
        p = self.create_from("bounty")
        self.assertEqual(p["listingCheck"]["priceMode"], "budget")
        self.assertIsNone(p["listingCheck"]["signedSellerWallet"])


if __name__ == "__main__":
    unittest.main()
