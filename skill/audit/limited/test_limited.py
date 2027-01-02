# SPDX-License-Identifier: MIT
"""TEST source-only checks. All identifiers, terms and observations are invented."""
from copy import deepcopy
from dataclasses import replace
from hashlib import sha256
import json
from unittest import TestCase

from . import evidence as ev
from . import review as rv


def fake_address(label):
    return "0x" + rv.digest(["TEST", label])[-40:]


def policy():
    chain = 31337
    a, b = fake_address("payer"), fake_address("builder")
    return rv.Policy(
        chain=chain,
        payer=a,
        builder=b,
        binding=rv.digest([chain, a, b]),
        payer_nonce=31,
        builder_nonce=41,
        payer_index=71,
        builder_index=73,
        program_id=rv.digest("TEST inert provider"),
        init_digest=sha256(DATA).hexdigest(),
        init_size=len(DATA),
        runtime_digest=rv.digest("TEST inert runtime"),
        runtime_size=17,
        min_create_gas=32000,
        max_create_gas=57000,
        transfer_cap=360000,
        creation_cap=720000,
        reserve=10101,
        amount_cap=800000,
        tip=3,
        max_price=13,
        valid_seconds=45,
        minimum_time_left=6,
        clock_skew=3,
        primary="TEST_alpha",
        secondary="TEST_beta",
    )


DATA = b"TEST format sample only"


def point(h):
    return dict(
        height=h,
        hash=rv.digest(h),
        parent=rv.digest(h - 1),
        root=rv.digest(["TEST", h]),
        timestamp=1000 + h,
        base=7,
    )


def example(action="transfer", p=None):
    p = policy() if p is None else p
    amount = 42_000 * 15 + 5 + p.reserve

    def sample(what, gas):
        limit = gas * 6 // 5
        total = gas * 15 + 5
        h, size = rv.unsigned_identity(p, what, 12, limit, amount, DATA)
        return rv.Leg(
            gas, limit, 3, 0, 0, total, (total - 6) // limit, 12 * limit + 6, h, size
        )

    transfer = action == "transfer"
    h = 112 if transfer else 116
    quote = rv.Quote(
        h,
        rv.digest(h),
        1129,
        7,
        12,
        0,
        amount,
        sample("creation", 42000),
        sample("transfer", 21000) if transfer else None,
    )
    return rv.Review(p, quote, action)


def account(n, balance, empty=True):
    return dict(nonce=n, balance=balance, empty=empty)


def lanes(data):
    return [
        deepcopy(dict(data, source=label, chain=31337))
        for label in ("TEST_alpha", "TEST_beta")
    ]


def snapshots(plan):
    p, q = plan.policy, plan.quote
    at = point(q.height)
    records = {
        p.payer: account(p.payer_nonce, 1300000),
        p.builder: account(p.builder_nonce, 0),
        p.predicted(): account(0, 0),
    }
    return lanes(
        dict(
            tip=at,
            final=point(q.height - 1),
            start=at,
            end=at,
            fixed=records,
            latest=records,
            pending=records,
        )
    )


def outcome(plan, success=True):
    p, q = plan.policy, plan.quote
    creation = plan.action == "creation"
    h = q.height + 1
    sender, nonce = plan.actor
    tid = rv.digest(["TEST deposit" if not creation else "TEST creation", h])
    common = dict(
        chain=p.chain,
        hash=tid,
        block=rv.digest(h),
        position=0,
        sender=sender,
        to=None if creation else p.builder,
        type=2,
    )
    tx = dict(
        common,
        nonce=nonce,
        limit=plan.leg.limit,
        tip=p.tip,
        price=q.price,
        value=0 if creation else q.shortfall,
        accessList=[],
        authorizations=[],
        inputSha=sha256(DATA if creation else b"").hexdigest(),
    )
    receipt = dict(
        common,
        logs=[],
        status=int(success),
        effective=10,
        used=plan.leg.gas,
        created=p.predicted() if creation and success else None,
        l1=3,
        operator=0,
    )
    before = q.shortfall if creation else 1300000
    after = before - plan.leg.gas * 10 - 3 - int(success) * tx["value"]
    target_before = account(0 if creation else p.builder_nonce, 0)
    target_after = (
        (account(1, 0, False) if creation else account(p.builder_nonce, q.shortfall))
        if success
        else target_before
    )
    return (
        tid,
        lanes(
            dict(
                transaction=tx,
                receipt=receipt,
                transactions=[tid],
                anchor=point(h - 1),
                before=point(h - 1),
                block=point(h),
                final=point(h + 1),
                safe=point(h + 2),
                latest=point(h + 3),
                rechecked=point(h),
                finalAgain=point(h + 1),
                operatorObserved=0,
                senderBefore=account(nonce, before),
                senderAfter=account(nonce + 1, after),
                targetBefore=target_before,
                targetAfter=target_after,
                runtime=p.runtime_digest,
                runtimeAtFinal=p.runtime_digest,
                runtimeSize=p.runtime_size,
            )
        ),
    )


class LimitedTests(TestCase):
    def test_envelope_and_no_authority(self):
        for name in ("transfer", "creation"):
            plan = example(name)
            self.assertFalse(rv.review(plan, DATA)["authority"])
            with self.assertRaises(ValueError):
                rv.review(plan, DATA + b".")
            with self.assertRaises(ValueError):
                rv.review(
                    replace(plan, policy=replace(plan.policy, builder_nonce=52)), DATA
                )
            with self.assertRaises(ValueError):
                rv.review(
                    replace(
                        plan, policy=replace(plan.policy, binding=rv.digest("other"))
                    ),
                    DATA,
                )
        for fn in (rv.sign, rv.submit):
            with self.assertRaises(PermissionError):
                fn()

    def test_clipped_caps_and_one_more(self):
        for kind in ("transfer", "creation"):
            plan = example(kind)
            cap = plan.leg.maximum
            p = replace(plan.policy, **{kind + "_cap": cap})
            row = replace(plan.leg, pool=cap, unit_cap=12)
            q = replace(plan.quote, **{kind: row})
            rv.ceilings(p, q, kind, False)
            for wrong in (
                replace(row, pool=cap + 1),
                replace(row, operator_cap=1, maximum=cap + 1, unit_cap=11),
            ):
                with self.assertRaises(ValueError):
                    rv.ceilings(p, replace(q, **{kind: wrong}), kind, False)

    def test_post_funding_cash_limit(self):
        plan = example("creation")
        row = replace(plan.leg, pool=plan.leg.maximum, unit_cap=12)
        q = replace(plan.quote, creation=row, shortfall=row.pool + plan.policy.reserve)
        rv.ceilings(plan.policy, q, "creation", True)
        with self.assertRaises(ValueError):
            rv.ceilings(
                plan.policy, replace(q, shortfall=q.shortfall - 1), "creation", True
            )

    def test_prefetch_and_freshness(self):
        plan = example()
        fixed = snapshots(plan)
        fingerprint = ev.seal(plan, fixed)
        for phase in ("reserve", "sign", "post"):
            ev.recheck(plan, fixed, fingerprint, deepcopy(fixed), 1118, phase)
        different = deepcopy(fixed)
        different[1]["source"] = different[0]["source"]
        with self.assertRaises(ValueError):
            ev.seal(plan, different)
        for field in ("start", "end", "pending"):
            changed = deepcopy(fixed)
            changed[0][field] = {}
            with self.assertRaises(ValueError):
                ev.recheck(plan, fixed, fingerprint, changed, 1118, "post")
        for phase, ts in (("post", 1129), ("sign", 1124)):
            with self.assertRaises(ValueError):
                ev.recheck(plan, fixed, fingerprint, fixed, ts, phase)

    def test_page_binding_and_aliases(self):
        queries = [("TEST-read", [1])]
        raw = json.dumps(
            dict(id=1, jsonrpc="2.0", method="TEST-read", params=[1]), sort_keys=True
        ).encode()
        page = [
            dict(
                id=1,
                method="TEST-read",
                requestSHA256=sha256(raw).hexdigest(),
                result=True,
            )
        ]
        self.assertEqual(ev.ordered_page(queries, page), [True])
        with self.assertRaises(ValueError):
            ev.ordered_page([("TEST-read", [2])], page)
        records = [dict(id=i, jsonrpc="2.0", result=i) for i in (2, 1)]
        self.assertEqual(ev.batch(records, 2), [1, 2])
        with self.assertRaises(ValueError):
            ev.batch([records[0]] * 2, 2)
        alias = dict(point(26), height="0x1A")
        ev.consistent([alias, point(26)])
        with self.assertRaises(ValueError):
            ev.consistent([alias, dict(point(26), root=rv.digest("other"))])

    def test_link_and_no_duplicate(self):
        funding, creation = example(), example("creation")
        tid, frames = outcome(funding)
        confirmed = ev.reconcile(funding, DATA, tid, frames)
        rv.predecessor(creation, funding, confirmed)
        for change in (
            dict(ref=rv.digest("other")),
            dict(finality="pending"),
            dict(height=117),
            dict(target_after=0),
            dict(state="reverted"),
        ):
            with self.assertRaises(ValueError):
                rv.predecessor(creation, funding, dict(confirmed, **change))
        lock = rv.Journal()
        lock.reserve(funding)
        self.assertFalse(lock.status(funding.ref)["retry"])
        lock.remember(funding.ref, tid)
        self.assertEqual(
            lock.status(funding.ref),
            dict(hash=tid, state="unknown", retry=False, authority=False),
        )
        with self.assertRaises(ValueError):
            lock.reserve(replace(funding, quote=replace(funding.quote, expires=1128)))
        with self.assertRaises(ValueError):
            lock.remember(funding.ref, tid)

    def test_two_sources_and_receipt_cost(self):
        for kind in ("transfer", "creation"):
            plan = example(kind)
            for success in (True, False):
                tid, frames = outcome(plan, success)
                out = ev.reconcile(plan, DATA, tid, frames)
                self.assertEqual(out["state"], "confirmed" if success else "reverted")
                self.assertEqual(out["fee"], plan.leg.gas * 10 + 3)
                self.assertFalse(out["authority"] or out["retry"])
            tid, frames = outcome(plan)
            for name in ("block", "rechecked", "senderAfter", "receipt", "transaction"):
                changed = deepcopy(frames)
                changed[1][name] = {}
                result = ev.reconcile(plan, DATA, tid, changed)
                self.assertEqual(result["state"], "unknown")
                self.assertFalse(result["retry"])
            if kind == "creation":
                frames[1]["runtimeAtFinal"] = rv.digest("different")
                self.assertEqual(
                    ev.reconcile(plan, DATA, tid, frames)["state"], "unknown"
                )

    def test_three_reviews_and_hash_before_handoff(self):
        plan = example()
        fixed = snapshots(plan)
        ref = plan.ref
        tid = rv.digest("TEST inert result")
        step = dict(
            time=1118, ref=ref, decision_ref=ref, seal=ev.seal(plan, fixed), fresh=fixed
        )
        trace = [
            dict(step, phase="reserve"),
            dict(step, phase="sign"),
            dict(time=1118, ref=ref, phase="remember", slot_hash=tid, request_hash=tid),
            dict(step, phase="post", envelope_hash=tid),
        ]
        self.assertFalse(ev.check_trace(plan, DATA, fixed, trace)["authority"])
        for i, edit in enumerate(
            (
                dict(ref="other"),
                dict(decision_ref="other"),
                dict(slot_hash=rv.digest("other")),
                dict(time=1129),
            )
        ):
            trial = deepcopy(trace)
            trial[i].update(edit)
            with self.assertRaises(ValueError):
                ev.check_trace(plan, DATA, fixed, trial)
        with self.assertRaises(ValueError):
            ev.check_trace(plan, DATA, fixed, trace + trace[-1:])


class SourceReview(TestCase):
    def test_signing_and_submission_listing_is_inspectable(self):
        import ast
        from pathlib import Path

        root = Path(__file__).parent
        listings = sorted(root.glob("official*.md"))
        self.assertEqual(len(listings), 4)
        parsed = {}
        for page in listings:
            source = page.read_text().split("~~~python\n")[1].split("~~~")[0]
            parsed[page.stem] = {
                n.name: n
                for n in ast.parse(source).body
                if isinstance(n, ast.FunctionDef)
            }
        for f in ("_decode", "_sign", "build", "_precedent", "submit", "status"):
            self.assertIn(f, parsed["official"])
        source = ast.unparse(parsed["official"]["submit"])
        order = [
            "_precedent(",
            "journal.reserve(",
            "ows_live._lock(",
            "_sign(",
            "ows_live._remember(",
            "ows_live._post(",
        ]
        offsets = [source.index(marker) for marker in order]
        self.assertEqual(sorted(offsets), offsets)
        self.assertEqual(source.count("ows_live._post("), 1)
        signing = ast.unparse(parsed["official"]["_sign"])
        self.assertIn("ows_live._verify_envelope", signing)
        self.assertNotIn("send-tx", signing)
        self.assertIn("observe", parsed["official_receipt"])
        self.assertIn("observe_batched", parsed["official_batch"])
        self.assertIn("open_once", parsed["official_prefetch"])
