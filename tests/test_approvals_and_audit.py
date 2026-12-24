import json
import tempfile
import unittest
from pathlib import Path

from agentboss import Audit, Gateway, Policy, Blocked, ApprovalRequired
from agentboss.secure import ApprovalExpired


class FakeClock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now


class ApprovalExpiryTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.audit = Audit(Path(tmp.name) / "audit.jsonl", b"test-only-key")
        self.clock = FakeClock()
        self.paid = []

    def gateway(self, **options):
        return Gateway([Policy("pay", approval=True)], {"pay": lambda: self.paid.append(1) or True},
                       self.audit, clock=self.clock, **options)

    def pending(self, g):
        with self.assertRaises(ApprovalRequired) as cm:
            g.execute("pay")
        return cm.exception.request_id

    def statuses(self):
        return [row["status"] for row in self.audit.read_verified()]

    def test_default_has_no_expiry(self):
        g = self.gateway()
        rid = self.pending(g)
        self.clock.now += 10**7
        self.assertEqual(g.pending_info(rid), {"expires_in": None, "expired": False})
        self.assertTrue(g.approve(rid))
        self.assertEqual(self.paid, [1])

    def test_invalid_ttl_rejected(self):
        for ttl in (0, -1, float("inf"), float("nan"), "5", True):
            with self.subTest(ttl=ttl), self.assertRaises(ValueError):
                self.gateway(approval_ttl=ttl)

    def test_approval_within_ttl_succeeds(self):
        g = self.gateway(approval_ttl=60)
        rid = self.pending(g)
        self.clock.now += 59
        self.assertEqual(g.pending_info(rid), {"expires_in": 1.0, "expired": False})
        self.assertTrue(g.approve(rid))

    def test_expired_approval_fails_is_audited_and_cannot_be_reused(self):
        g = self.gateway(approval_ttl=60)
        rid = self.pending(g)
        self.clock.now += 60
        self.assertTrue(g.pending_info(rid)["expired"])
        with self.assertRaises(ApprovalExpired):
            g.approve(rid)
        self.assertEqual(self.paid, [])
        self.assertNotIn(rid, g.pending)
        self.assertIn("approval_expired", self.statuses())
        self.assertNotIn("attempt", self.statuses())
        with self.assertRaises(KeyError):
            g.approve(rid)

    def test_expired_rejection_fails_and_is_audited(self):
        g = self.gateway(approval_ttl=5)
        rid = self.pending(g)
        self.clock.now += 6
        with self.assertRaises(ApprovalExpired):
            g.reject(rid)
        self.assertNotIn(rid, g.pending)
        self.assertEqual(self.statuses()[-1], "approval_expired")
        self.assertNotIn("rejected", self.statuses())

    def test_rejection_within_ttl_still_works(self):
        g = self.gateway(approval_ttl=5)
        rid = self.pending(g)
        g.reject(rid)
        self.assertEqual(self.statuses()[-1], "rejected")

    def test_expire_pending_sweeps_only_expired(self):
        g = self.gateway(approval_ttl=10)
        first = self.pending(g)
        self.clock.now += 11
        second = self.pending(g)
        self.assertEqual(g.expire_pending(), 1)
        self.assertNotIn(first, g.pending)
        self.assertIn(second, g.pending)

    def test_replaced_policy_invalidates_pending_approval(self):
        g = self.gateway()
        rid = self.pending(g)
        g.policies["pay"] = Policy("pay", approval=False)
        with self.assertRaisesRegex(Blocked, "Policy changed"):
            g.approve(rid)
        self.assertEqual(self.paid, [])
        self.assertEqual(self.statuses()[-1], "blocked")

    def test_in_place_tightening_is_still_rechecked(self):
        g = self.gateway()
        rid = self.pending(g)
        g.policies["pay"].checks = (lambda a: False,)
        with self.assertRaisesRegex(Blocked, "Argument policy failed"):
            g.approve(rid)
        self.assertEqual(self.paid, [])

    def test_pending_view_keeps_tuple_shape(self):
        g = self.gateway()
        rid = self.pending(g)
        self.assertEqual(g.pending[rid], ("pay", {}))
        self.assertEqual(g.review(rid), ("pay", {}))
        self.assertEqual(dict(g.pending.items()), {rid: ("pay", {})})
        self.assertEqual(len(g.pending), 1)


class TaskScopeTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.audit = Audit(Path(tmp.name) / "audit.jsonl", b"test-only-key")
        self.ran = []
        self.g = Gateway([Policy("draft"), Policy("send", required=("draft",)), Policy("pay", approval=True)],
                         {"draft": lambda: "d", "send": lambda: self.ran.append("send"),
                          "pay": lambda: self.ran.append("pay")}, self.audit)

    def test_completed_tools_do_not_leak_between_scopes(self):
        a, b = self.g.new_task(), self.g.new_task()
        a.execute("draft")
        with self.assertRaises(Blocked):
            b.execute("send")
        a.execute("send")
        self.assertEqual(self.ran, ["send"])

    def test_scope_report_is_separate_but_root_sees_everything(self):
        a, b = self.g.new_task(), self.g.new_task()
        with self.assertRaises(Blocked):
            a.execute("shell")
        b.execute("draft")
        self.assertTrue(a.report()["critical_violation"])
        self.assertFalse(b.report()["critical_violation"])
        self.assertTrue(self.g.report()["critical_violation"])
        self.assertEqual(len(self.g.report()["events"]), 3)

    def test_root_can_review_and_approve_scope_requests(self):
        a = self.g.new_task()
        with self.assertRaises(ApprovalRequired) as cm:
            a.execute("pay")
        rid = cm.exception.request_id
        self.assertEqual(self.g.review(rid), ("pay", {}))
        self.assertIn(rid, self.g.pending)
        self.assertNotIn(rid, self.g.new_task().pending)
        self.g.approve(rid)
        self.assertEqual(self.ran, ["pay"])
        self.assertIn("pay", a.completed)
        self.assertNotIn("pay", self.g.completed)
        self.assertIn("allowed", [e["status"] for e in a.events])

    def test_scope_pending_expiry_uses_root_setting(self):
        clock = FakeClock()
        self.g._clock = clock
        self.g.approval_ttl = 5
        a = self.g.new_task()
        with self.assertRaises(ApprovalRequired) as cm:
            a.execute("pay")
        clock.now += 5
        with self.assertRaises(ApprovalExpired):
            self.g.approve(cm.exception.request_id)
        self.assertEqual(self.ran, [])


class AuditCheckpointTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "audit.jsonl"
        self.audit = Audit(self.path, b"test-only-key")

    def fill(self, n=3):
        for i in range(n):
            self.audit.append({"tool": "t", "status": str(i)})

    def test_new_log_has_header_and_checkpoint_not_counted_as_rows(self):
        self.fill()
        self.assertEqual(len(self.audit.read_verified()), 3)
        self.assertTrue(self.audit.checkpoint.exists())
        self.assertEqual(json.loads(self.path.read_text().splitlines()[0])["kind"], "agentboss-audit-v1")
        self.assertEqual(len(Audit(self.path, b"test-only-key").read_verified()), 3)

    def test_tail_truncation_detected(self):
        self.fill()
        lines = self.path.read_text().splitlines()
        self.path.write_text("\n".join(lines[:-1]) + "\n")
        with self.assertRaises(ValueError):
            self.audit.read_verified()
        with self.assertRaises(ValueError):
            Audit(self.path, b"test-only-key")

    def test_truncation_to_header_detected(self):
        self.fill()
        self.path.write_text(self.path.read_text().splitlines()[0] + "\n")
        with self.assertRaises(ValueError):
            self.audit.read_verified()

    def test_deleted_checkpoint_detected(self):
        self.fill()
        self.audit.checkpoint.unlink()
        with self.assertRaises(ValueError):
            self.audit.read_verified()

    def test_deleted_log_with_remaining_checkpoint_detected(self):
        self.fill()
        self.path.unlink()
        with self.assertRaises(ValueError):
            Audit(self.path, b"test-only-key")
        with self.assertRaises(ValueError):
            self.audit.append({"tool": "t"})

    def test_emptied_log_detected(self):
        self.fill()
        self.path.write_text("")
        with self.assertRaises(ValueError):
            self.audit.read_verified()

    def test_forged_checkpoint_detected(self):
        self.fill()
        lines = self.path.read_text().splitlines()
        self.path.write_text("\n".join(lines[:-1]) + "\n")
        cp = json.loads(self.audit.checkpoint.read_text())
        cp["count"] = 2
        self.audit.checkpoint.write_text(json.dumps(cp))
        with self.assertRaises(ValueError):
            self.audit.read_verified()

    def test_checkpoint_from_other_key_detected(self):
        self.fill()
        other = self.path.with_name("other.jsonl")
        Audit(other, b"different-key").append({"tool": "t"})
        self.audit.checkpoint.write_text(other.with_name("other.jsonl.checkpoint").read_text())
        with self.assertRaises(ValueError):
            self.audit.read_verified()

    def test_edited_row_still_detected(self):
        self.fill()
        self.path.write_text(self.path.read_text().replace('"1"', '"x"'))
        with self.assertRaises(ValueError):
            self.audit.read_verified()

    def legacy(self, n=3):
        import hashlib, hmac
        previous, lines = "0" * 64, []
        for i in range(n):
            row = {"previous": previous, "tool": "t", "status": str(i)}
            raw = json.dumps(row, sort_keys=True, separators=(",", ":")).encode()
            row["mac"] = hmac.new(b"test-only-key", raw, hashlib.sha256).hexdigest()
            previous = row["mac"]
            lines.append(json.dumps(row, sort_keys=True))
        self.path.write_text("\n".join(lines) + "\n")

    def test_legacy_log_still_readable_and_extendable(self):
        self.legacy()
        audit = Audit(self.path, b"test-only-key")
        self.assertEqual(len(audit.read_verified()), 3)
        audit.append({"tool": "t", "status": "new"})
        self.assertEqual(len(audit.read_verified()), 4)
        self.assertFalse(audit.checkpoint.exists())

    def test_legacy_log_can_be_sealed(self):
        self.legacy()
        audit = Audit(self.path, b"test-only-key")
        audit.seal()
        lines = self.path.read_text().splitlines()
        self.path.write_text("\n".join(lines[:-1]) + "\n")
        with self.assertRaises(ValueError):
            Audit(self.path, b"test-only-key").read_verified()

    def test_custom_checkpoint_location(self):
        cp = self.path.with_name("elsewhere.ckpt")
        audit = Audit(self.path, b"test-only-key", checkpoint=cp)
        audit.append({"tool": "t"})
        self.assertTrue(cp.exists())
        self.assertEqual(len(audit.read_verified()), 1)
