"""TEST offline compatibility only. Public metadata shapes and synthetic records."""

from hashlib import sha256
from io import BytesIO
import json
from pathlib import Path
import unittest
from unittest.mock import patch

from eth_abi import encode
from eth_utils import keccak

from ravenport.indexer.issue36 import archive
from ravenport.legacy import (
    checks,
    intake,
    query,
    receipts,
    review,
    SOURCE,
    STATUS_SHA256,
)


def review_fake(args, obj=None):
    return review(args, Path("TEST-root"), BytesIO(json.dumps(obj).encode()))


def metadata():
    body = sha256(b"TEST public summary").hexdigest()
    parties = dict(
        recipient="TEST-buyer",
        sender="TEST-seller",
        session="TEST-pair",
        purpose="TEST-check",
    )
    envelope = dict(**parties, kind=1059, fields=["orderId"], bodyDigest=body)
    parts = ["TEST-pair", "grant", "author", "peer", "event", "rumor", body, 21, 22]
    return dict(
        permit=dict(
            **envelope,
            id="grant",
            issuer="issuer",
            binding="bind",
            generation=3,
            notBefore=1,
            expires=40,
            oneObservation=True,
        ),
        current=dict(
            grant="grant",
            generation=3,
            revoked=False,
            recipient="TEST-buyer",
            binding="bind",
            peer="peer",
            ownerPeriod="o1",
            session="TEST-pair",
        ),
        link=dict(
            recipient="TEST-buyer",
            peer="peer",
            binding="bind",
            notBefore=1,
            expires=40,
            channelKind=1059,
            innerKind=14,
            ownerPeriod="o1",
            encryption="NIP-17/59",
            session="TEST-pair",
        ),
        review=dict(**envelope, trace="TEST", reviewAt=10),
        sent={
            "from": "author",
            "to": "peer",
            "event_id": "event",
            "kind": 1059,
            "attempted_at": 20,
            "relay_accepted": True,
        },
        inbound={
            "from": "author",
            "to": "peer",
            "id": "event",
            "rumor_id": "rumor",
            "kind": 1059,
            "received_at": 21,
            "bodyDigest": body,
            "ok": True,
        },
        observation=dict(
            **parties,
            grant="grant",
            bodyDigest=body,
            linkBinding="bind",
            source="peer",
            eventId="event",
            rumorId="rumor",
            observedAt=22,
            innerKind=14,
            sealAuthor="author",
            innerAuthor="author",
            outerTo="peer",
            innerTo="peer",
            stored=True,
        ),
        receiptDigest=sha256(
            json.dumps(parts, separators=(",", ":")).encode()
        ).hexdigest(),
        now=25,
    )


class CompatibilityTests(unittest.TestCase):
    def test_default_remains_closed_without_snapshot(self):
        with (
            patch.object(Path, "exists", return_value=False),
            patch.object(Path, "is_symlink", return_value=False),
        ):
            state, result, code = review_fake([])
        self.assertEqual(
            (state, code, result["configuration"]), ("CLOSED", 0, "MISSING")
        )
        self.assertFalse(result["liveOrders"])

    def test_snapshot_pin(self):
        data = json.dumps(
            dict(
                source=SOURCE,
                version=36,
                trading=False,
                authority=False,
                networks=[
                    dict(chainId=c, state="CLOSED", route=None) for c in (84532, 8453)
                ],
            )
        ).encode()
        self.assertEqual(
            STATUS_SHA256,
            "c30d65ff516e2d27b475540bc303169bd5eb0a9ab01e3f50760b78a411659c63",
        )
        with (
            patch.object(Path, "exists", return_value=True),
            patch.object(Path, "is_symlink", return_value=False),
            patch.object(Path, "is_file", return_value=True),
            patch.object(Path, "read_bytes", return_value=data),
        ):
            with self.assertRaises(ValueError):
                review_fake(["status"])
            with patch("ravenport.legacy.STATUS_SHA256", sha256(data).hexdigest()):
                self.assertEqual(
                    review_fake(["status"])[1]["configuration"], "CLOSED_SNAPSHOT"
                )

    def test_disclosure_evidence_is_never_permission(self):
        data = metadata()
        state, result, code = review_fake(["intake"], data)
        self.assertEqual((state, code, result["metadataConsistent"]), ("HOLD", 2, True))
        self.assertFalse(
            result["authorized"] or result["realArrival"] or result["automaticRetry"]
        )
        self.assertEqual(
            intake.assess(**dict(data, now=40))["reason"], "EXPIRED_OR_INVALID_SEQUENCE"
        )
        data["current"]["revoked"] = True
        self.assertEqual(intake.assess(**data)["reason"], "REVOKED_OR_WRONG_SCOPE")
        self.assertEqual(intake.assess(sent=data["sent"])["reason"], "RECONCILE_ONLY")

    def test_no_duplicate_or_oversized_input(self):
        for body in (
            b'{"now":1,"now":2}',
            b'{"now":1.2}',
            b"[]",
            b" " * 131072 + b"{}",
        ):
            with self.assertRaises(ValueError):
                review(["intake"], Path("TEST-root"), BytesIO(body))

    def test_observation_is_shape_only(self):
        core, proxy, seller, sender = ["0x" + f"{n:040x}" for n in range(1, 5)]
        data = keccak(text="retryBurn(uint256,address,bool)")[:4] + encode(
            ["uint256", "address", "bool"], [9, "0x" + "00" * 20, True]
        )
        obs = dict(
            chainId=84532,
            version=36,
            coreRuntime=checks.CORE,
            core=core,
            proxy=proxy,
            seller=seller,
            sender=sender,
            to=core,
            valueWei=0,
            inputHex="0x" + data.hex(),
        )
        state, result, code = review_fake(["inspect"], obs)
        self.assertEqual((state, result["method"], code), ("HOLD", "retryBurn", 2))
        self.assertTrue(result["shapeOnly"] and result["observed"]["fromBond"])
        self.assertFalse(result["calls"] or result["authorized"] or result["verified"])
        for bad in (
            dict(to=proxy),
            dict(chainId=1),
            dict(version=33),
            dict(valueWei=1),
        ):
            with self.assertRaises(ValueError):
                review_fake(["inspect"], dict(obs, **bad))

    def test_comparison_only_for_independent_input_shapes(self):
        proxy, core = "0x" + "12" * 20, "0x" + "34" * 20
        key = (84532, proxy, core, 7)
        data = dict(
            scope=dict(
                chainId=84532,
                proxy=proxy,
                core=core,
                blockHash="0x" + "11" * 32,
                orderIds=[7],
            ),
            headers=[{}],
            receipts=[{}],
            states=[dict(method="eth_chainId", params=[], result="0x14a34")],
        )
        with self.assertRaises(ValueError):
            query._pair("same", data, "same", data, key)
        with patch.object(query, "report_logs", return_value={}):
            with self.assertRaisesRegex(ValueError, "Indistinguishable"):
                query._pair("a", data, "b", data, key)
        with self.assertRaises(ValueError):
            query._single(data, (*key[:3], 8))

    def test_comparison_and_local_dispatch(self):
        key = ["84532", "0x" + "12" * 20, "0x" + "34" * 20, "7"]
        for command, files, status, code in (
            ("compare", ["A", "B"], "HOLD", 2),
            ("local", ["A"], "LOCAL", 0),
        ):
            arguments = [command, *key, *files]
            output = dict(
                verified=False, authorized=False, officialRoute=None, status=status
            )
            with patch.object(query, "lookup", return_value=output) as fake:
                self.assertEqual(review_fake(arguments), (status, output, code))
                self.assertEqual(
                    fake.call_args.kwargs["local_example"], command == "local"
                )
                output["authorized"] = True
                with self.assertRaises(ValueError):
                    review_fake(arguments)

    def test_replay_guard(self):
        with patch.object(Path, "read_bytes", return_value=b'{"id":1,"id":2}'):
            with self.assertRaises(ValueError):
                archive.load(Path("TEST-input"))
        with patch.object(Path, "is_file", return_value=False):
            with self.assertRaises(ValueError):
                receipts.project(Path("TEST-absent"), 84532, 1)
        for action in ("execute", "publish", "plan", "withdraw"):
            state, _, code = review_fake([action])
            self.assertEqual((state, code), ("HOLD", 2))
