import hashlib
import hmac
import json
import multiprocessing
import tempfile
import unittest
from pathlib import Path

from agentboss import Audit, Gateway, Policy, Blocked, ApprovalRequired
from agentboss.approvals import (ApproverAuthError, ApproverRegistry, BackgroundNotifier,
                                 CallbackNotifier, WebhookNotifier)
from agentboss.secure import FileCheckpointStore

KEY = b"test-only-key"
ALICE = "alice-secret-0123456789"
BOB = "bob-secret-0123456789ab"


class Base(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)
        self.audit = Audit(self.dir / "audit.jsonl", KEY)
        self.ran = []

    def rows(self):
        return self.audit.read_verified()

    def registry(self):
        reg = ApproverRegistry()
        reg.add("alice", ALICE)
        reg.add("bob", BOB)
        return reg

    def gateway(self, **options):
        return Gateway([Policy("pay", approval=True)], {"pay": lambda **a: self.ran.append(a) or "paid"},
                       self.audit, **options)

    def pending(self, g, **args):
        with self.assertRaises(ApprovalRequired) as cm:
            g.execute("pay", **args)
        return cm.exception.request_id


class NamedApproverTests(Base):
    def test_unattributed_approval_refused_when_registry_configured(self):
        g = self.gateway(approvers=self.registry())
        rid = self.pending(g)
        with self.assertRaises(ApproverAuthError):
            g.approve(rid)
        with self.assertRaises(ApproverAuthError):
            g.reject(rid)
        self.assertIn(rid, g.pending)
        self.assertEqual(self.ran, [])

    def test_default_gateway_keeps_unattributed_approval(self):
        g = self.gateway()
        self.assertEqual(g.approve(self.pending(g)), "paid")

    def test_opt_in_allows_unattributed_with_registry(self):
        g = self.gateway(approvers=self.registry(), allow_unattributed_approval=True)
        self.assertEqual(g.approve(self.pending(g)), "paid")

    def test_signed_approval_records_named_approver(self):
        reg = self.registry()
        g = self.gateway(approvers=reg)
        rid = self.pending(g, amount=5)
        sig = g.sign_decision(rid, "alice", ALICE)
        self.assertEqual(g.approve_signed(rid, "alice", sig), "paid")
        approved = [r for r in self.rows() if r["status"] == "approved"]
        self.assertEqual(approved[0]["approver"], "alice")
        self.assertNotIn(sig, json.dumps(self.rows()))
        self.assertNotIn(ALICE, json.dumps(self.rows()))
        self.assertEqual(self.ran, [{"amount": 5}])

    def test_signed_rejection_records_named_approver(self):
        g = self.gateway(approvers=self.registry())
        rid = self.pending(g)
        g.reject_signed(rid, "bob", g.sign_decision(rid, "bob", BOB, decision="reject"))
        self.assertEqual(self.ran, [])
        row = [r for r in self.rows() if r["status"] == "rejected"][0]
        self.assertEqual(row["approver"], "bob")

    def test_wrong_secret_cannot_sign(self):
        g = self.gateway(approvers=self.registry())
        rid = self.pending(g)
        with self.assertRaises(ApproverAuthError):
            g.sign_decision(rid, "alice", BOB)
        with self.assertRaises(ApproverAuthError):
            g.sign_decision(rid, "mallory", ALICE)

    def test_forged_or_borrowed_signature_fails_and_keeps_request(self):
        g = self.gateway(approvers=self.registry())
        rid = self.pending(g)
        bob_sig = g.sign_decision(rid, "bob", BOB)
        for approver, sig in (("alice", bob_sig), ("alice", "00" * 32), ("mallory", bob_sig), ("alice", None)):
            with self.subTest(approver=approver), self.assertRaises(ApproverAuthError):
                g.approve_signed(rid, approver, sig)
        self.assertIn(rid, g.pending)
        self.assertEqual(self.ran, [])
        self.assertEqual([r["status"] for r in self.rows()].count("approval_auth_failed"), 4)

    def test_signature_cannot_move_to_another_request_or_decision(self):
        g = self.gateway(approvers=self.registry())
        first = self.pending(g, amount=1)
        second = self.pending(g, amount=1000)
        sig = g.sign_decision(first, "alice", ALICE)
        with self.assertRaises(ApproverAuthError):
            g.approve_signed(second, "alice", sig)
        reject_sig = g.sign_decision(first, "alice", ALICE, decision="reject")
        with self.assertRaises(ApproverAuthError):
            g.approve_signed(first, "alice", reject_sig)
        self.assertEqual(self.ran, [])

    def test_signature_is_single_use(self):
        g = self.gateway(approvers=self.registry())
        rid = self.pending(g)
        sig = g.sign_decision(rid, "alice", ALICE)
        g.approve_signed(rid, "alice", sig)
        with self.assertRaises(KeyError):
            g.approve_signed(rid, "alice", sig)
        self.assertEqual(len(self.ran), 1)

    def test_disabled_approver_cannot_decide(self):
        reg = self.registry()
        g = self.gateway(approvers=reg)
        rid = self.pending(g)
        sig = g.sign_decision(rid, "alice", ALICE)
        reg.set_enabled("alice", False)
        with self.assertRaises(ApproverAuthError):
            g.approve_signed(rid, "alice", sig)
        reg.remove("alice")
        with self.assertRaises(ApproverAuthError):
            g.sign_decision(rid, "alice", ALICE)

    def test_signed_decision_needs_registry(self):
        g = self.gateway()
        rid = self.pending(g)
        with self.assertRaises(ApproverAuthError):
            g.approve_signed(rid, "alice", "00")

    def test_task_scope_shares_registry(self):
        g = self.gateway(approvers=self.registry())
        scope = g.new_task()
        rid = self.pending(scope)
        with self.assertRaises(ApproverAuthError):
            g.approve(rid)
        self.assertEqual(g.approve_signed(rid, "alice", g.sign_decision(rid, "alice", ALICE)), "paid")

    def test_registry_validates_names_and_secrets(self):
        reg = ApproverRegistry()
        for name in ("", "has space", "x" * 65, None):
            with self.subTest(name=name), self.assertRaises(ValueError):
                reg.add(name, ALICE)
        with self.assertRaises(ValueError):
            reg.add("short", "tiny")
        reg.add("ok", ALICE)
        with self.assertRaises(ValueError):
            reg.add("ok", ALICE)
        with self.assertRaises(ValueError):
            self.gateway(approvers=object())

    def test_expired_signed_approval_does_not_run(self):
        now = [0.0]
        g = self.gateway(approvers=self.registry(), approval_ttl=10, clock=lambda: now[0])
        rid = self.pending(g)
        sig = g.sign_decision(rid, "alice", ALICE)
        now[0] = 11
        from agentboss.secure import ApprovalExpired
        with self.assertRaises(ApprovalExpired):
            g.approve_signed(rid, "alice", sig)
        self.assertEqual(self.ran, [])


class NotifierTests(Base):
    def test_callback_receives_request_without_arguments_by_default(self):
        seen = []
        g = self.gateway(approval_notifier=CallbackNotifier(seen.append))
        rid = self.pending(g, amount=42)
        self.assertEqual(len(seen), 1)
        self.assertEqual(seen[0]["request_id"], rid)
        self.assertEqual(seen[0]["tool"], "pay")
        self.assertNotIn("arguments", seen[0])
        self.assertNotIn(rid, repr(g.approval_request(rid)))

    def test_callback_can_opt_into_arguments(self):
        seen = []
        g = self.gateway(approval_notifier=CallbackNotifier(seen.append, include_arguments=True))
        self.pending(g, amount=42)
        self.assertEqual(seen[0]["arguments"], {"amount": 42})

    def test_failing_notifier_keeps_request_pending_and_audits(self):
        def boom(request):
            raise RuntimeError("down")
        g = self.gateway(approval_notifier=boom)
        rid = self.pending(g)
        self.assertIn(rid, g.pending)
        self.assertIn("approval_notify_failed", [r["status"] for r in self.rows()])
        self.assertEqual(g.approve(rid), "paid")

    def test_background_notifier_delivers(self):
        seen = []
        bg = BackgroundNotifier(seen.append)
        g = self.gateway(approval_notifier=bg)
        self.pending(g)
        bg.close()
        self.assertEqual(len(seen), 1)
        self.assertEqual(bg.delivered, 1)

    def test_list_requests_for_host(self):
        g = self.gateway()
        a = self.pending(g, n=1)
        b = self.pending(g, n=2)
        listed = g.list_approval_requests()
        self.assertEqual([r.request_id for r in listed], [a, b])
        self.assertEqual(listed[1].arguments, {"n": 2})


class _FakeResponse:
    status = 200
    def read(self, n=-1):
        return b"ok"
    def __enter__(self):
        return self
    def __exit__(self, *a):
        return False


class _FakeOpener:
    def __init__(self, fail=False):
        self.requests = []
        self.fail = fail
    def open(self, request, timeout=None):
        self.requests.append(request)
        if self.fail:
            raise OSError("unreachable")
        return _FakeResponse()


class WebhookTests(Base):
    def test_webhook_posts_signed_json_without_arguments(self):
        opener = _FakeOpener()
        secret = b"w" * 32
        hook = WebhookNotifier("https://hooks.example.invalid/abc", signing_secret=secret, opener=opener)
        g = self.gateway(approval_notifier=hook)
        rid = self.pending(g, amount=7)
        request = opener.requests[0]
        body = request.data
        payload = json.loads(body)
        self.assertEqual(payload["type"], "agentboss.approval_requested")
        self.assertEqual(payload["request"]["request_id"], rid)
        self.assertNotIn("arguments", payload["request"])
        self.assertNotIn(b"amount", body)
        expected = "sha256=" + hmac.new(secret, body, hashlib.sha256).hexdigest()
        self.assertEqual(request.get_header("X-agentboss-signature"), expected)
        self.assertEqual(request.get_method(), "POST")

    def test_webhook_failure_is_audited_and_request_stays_pending(self):
        hook = WebhookNotifier("https://hooks.example.invalid/abc", opener=_FakeOpener(fail=True))
        g = self.gateway(approval_notifier=hook)
        rid = self.pending(g)
        self.assertIn(rid, g.pending)
        self.assertIn("approval_notify_failed", [r["status"] for r in self.rows()])

    def test_webhook_requires_https_unless_loopback_opt_in(self):
        for url in ("http://example.com/h", "http://127.0.0.1/h", "ftp://example.com", "https://u:p@example.com/"):
            with self.subTest(url=url), self.assertRaises(ValueError):
                WebhookNotifier(url)
        WebhookNotifier("http://127.0.0.1:9/h", allow_insecure_localhost=True)


class PrerequisiteResourceTests(Base):
    def files(self, required, **kw):
        self.checked, self.written = [], []
        clock = kw.pop("clock", None)
        options = {"clock": clock} if clock else {}
        return Gateway([
            Policy("check", resource="path"),
            Policy("write", required=required, resource="path", **kw),
        ], {"check": lambda path: self.checked.append(path) or True,
            "write": lambda path: self.written.append(path) or True}, self.audit, **options)

    def test_plain_tool_name_keeps_old_behavior(self):
        from agentboss.secure import Prerequisite
        g = self.files(("check",))
        g.execute("check", path="a")
        self.assertTrue(g.execute("write", path="b"))

    def test_same_resource_required(self):
        from agentboss.secure import Prerequisite
        g = self.files((Prerequisite("check", same_resource=True),))
        with self.assertRaises(Blocked):
            g.execute("write", path="a")
        g.execute("check", path="a")
        with self.assertRaises(Blocked):
            g.execute("write", path="b")
        self.assertTrue(g.execute("write", path="a"))
        self.assertEqual(self.written, ["a"])
        self.assertIn("Missing prerequisite", [r["reason"] for r in self.rows()])

    def test_same_resource_without_resource_definition_fails_closed(self):
        from agentboss.secure import Prerequisite
        g = Gateway([Policy("check"), Policy("write", required=(Prerequisite("check", same_resource=True),))],
                    {"check": lambda: True, "write": lambda: True}, self.audit)
        g.execute("check")
        with self.assertRaises(Blocked):
            g.execute("write")

    def test_callable_resource(self):
        from agentboss.secure import Prerequisite
        res = lambda a: (a["dir"], a["name"])
        g = Gateway([Policy("check", resource=res),
                     Policy("write", required=(Prerequisite("check", same_resource=True),), resource=res)],
                    {"check": lambda dir, name: True, "write": lambda dir, name: True}, self.audit)
        g.execute("check", dir="d", name="x")
        with self.assertRaises(Blocked):
            g.execute("write", dir="e", name="x")
        self.assertTrue(g.execute("write", dir="d", name="x"))

    def test_freshness(self):
        from agentboss.secure import Prerequisite
        now = [100.0]
        g = self.files((Prerequisite("check", max_age=30),), clock=lambda: now[0])
        g.execute("check", path="a")
        now[0] = 130
        self.assertTrue(g.execute("write", path="b"))
        now[0] = 131
        with self.assertRaises(Blocked):
            g.execute("write", path="b")
        g.execute("check", path="b")
        self.assertTrue(g.execute("write", path="b"))

    def test_same_resource_and_freshness_together(self):
        from agentboss.secure import Prerequisite
        now = [0.0]
        g = self.files((Prerequisite("check", same_resource=True, max_age=5),), clock=lambda: now[0])
        g.execute("check", path="a")
        now[0] = 3
        g.execute("check", path="b")
        now[0] = 6
        with self.assertRaises(Blocked):
            g.execute("write", path="a")  # a was checked, but too long ago
        self.assertTrue(g.execute("write", path="b"))

    def test_prerequisite_validation(self):
        from agentboss.secure import Prerequisite
        for bad in (0, -1, float("nan"), float("inf"), "5", True):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                Prerequisite("check", max_age=bad)
        with self.assertRaises(ValueError):
            Prerequisite("")
        with self.assertRaises(ValueError):
            Prerequisite("check", same_resource="yes")
        g = self.files((Prerequisite("check"),))
        g.execute("check", path="a")
        self.assertTrue(g.execute("write", path="z"))

    def test_task_scopes_do_not_share_resource_completions(self):
        from agentboss.secure import Prerequisite
        g = self.files((Prerequisite("check", same_resource=True),))
        g.execute("check", path="a")
        scope = g.new_task()
        with self.assertRaises(Blocked):
            scope.execute("write", path="a")


def _writer(path, key, count, tag):
    audit = Audit(path, key)
    for i in range(count):
        audit.append({"tool": tag, "status": "allowed", "i": i})


class AuditStorageTests(Base):
    def test_checkpoint_in_separate_directory(self):
        other = self.dir / "elsewhere"
        other.mkdir()
        log = self.dir / "a.jsonl"
        store = FileCheckpointStore(directory=other, name="a.jsonl.checkpoint")
        audit = Audit(log, KEY, checkpoint=store)
        audit.append({"tool": "t", "status": "allowed"})
        self.assertTrue((other / "a.jsonl.checkpoint").exists())
        self.assertFalse((self.dir / "a.jsonl.checkpoint").exists())
        self.assertEqual(len(Audit(log, KEY, checkpoint=FileCheckpointStore(directory=other, name="a.jsonl.checkpoint")).read_verified()), 1)
        lines = log.read_text().splitlines()
        log.write_text(lines[0] + "\n")
        with self.assertRaises(ValueError):
            audit.read_verified()

    def test_custom_store_object(self):
        class Memory:
            def __init__(self):
                self.text = None
            def read(self):
                return self.text
            def write(self, text):
                self.text = text
        store = Memory()
        audit = Audit(self.dir / "m.jsonl", KEY, checkpoint=store)
        audit.append({"tool": "t", "status": "allowed"})
        self.assertIsNotNone(store.text)
        self.assertEqual(len(audit.read_verified()), 1)
        store.text = None
        with self.assertRaises(ValueError):
            audit.read_verified()
        with self.assertRaises(ValueError):
            Audit(self.dir / "bad.jsonl", KEY, checkpoint=object())

    def test_lagging_checkpoint_after_crash_is_accepted_and_repaired(self):
        log = self.dir / "audit.jsonl"
        self.audit.append({"tool": "t", "status": "allowed"})
        saved = (self.dir / "audit.jsonl.checkpoint").read_text()
        self.audit.append({"tool": "t", "status": "allowed"})
        (self.dir / "audit.jsonl.checkpoint").write_text(saved)  # crash before checkpoint update
        self.assertEqual(len(Audit(log, KEY).read_verified()), 2)
        self.assertTrue(self.audit.repair())
        self.assertFalse(self.audit.repair())
        self.assertEqual(len(Audit(log, KEY).read_verified()), 2)
        self.audit.append({"tool": "t", "status": "allowed"})
        self.assertEqual(len(Audit(log, KEY).read_verified()), 3)

    def test_lagging_checkpoint_must_match_chain(self):
        self.audit.append({"tool": "t", "status": "allowed"})
        saved = json.loads((self.dir / "audit.jsonl.checkpoint").read_text())
        self.audit.append({"tool": "t", "status": "allowed"})
        saved["last"] = "f" * 64
        saved["mac"] = self.audit._checkpoint_mac(saved["count"], saved["last"])
        (self.dir / "audit.jsonl.checkpoint").write_text(json.dumps(saved))
        with self.assertRaises(ValueError):
            self.audit.read_verified()

    def test_truncation_still_detected(self):
        log = self.dir / "audit.jsonl"
        for _ in range(3):
            self.audit.append({"tool": "t", "status": "allowed"})
        lines = log.read_text().splitlines()
        log.write_text("\n".join(lines[:-1]) + "\n")
        with self.assertRaises(ValueError):
            Audit(log, KEY).read_verified()

    def test_two_instances_in_one_process_interleave(self):
        log = self.dir / "shared.jsonl"
        a, b = Audit(log, KEY), Audit(log, KEY)
        for i in range(5):
            a.append({"tool": "a", "status": "allowed"})
            b.append({"tool": "b", "status": "allowed"})
        rows = Audit(log, KEY).read_verified()
        self.assertEqual([r["tool"] for r in rows], ["a", "b"] * 5)

    def test_windows_lock_failure_does_not_append_or_leak_descriptor(self):
        from unittest.mock import Mock, patch
        import os

        log = self.dir / "lock-error.jsonl"
        audit = Audit(log, KEY)
        self.assertTrue(audit.locking)
        backend = Mock()
        backend.locking.side_effect = OSError("lock unavailable")
        with patch("agentboss.secure.fcntl", None), patch("agentboss.secure.msvcrt", backend):
            with self.assertRaisesRegex(OSError, "lock unavailable"):
                audit.append({"tool": "denied"})
            fd, mode, size = backend.locking.call_args.args
            self.assertEqual((mode, size), (backend.LK_LOCK, 1))
            with self.assertRaises(OSError):
                os.fstat(fd)
        self.assertFalse(log.exists())
        audit.append({"tool": "retry"})
        self.assertEqual(len(audit.read_verified()), 1)

    def test_missing_lock_backend_fails_closed(self):
        from unittest.mock import patch

        with patch("agentboss.secure.fcntl", None), patch("agentboss.secure.msvcrt", None):
            with self.assertRaisesRegex(RuntimeError, "locking unavailable"):
                Audit(self.dir / "unsupported.jsonl", KEY)

    def test_concurrent_processes_keep_one_valid_chain(self):
        log = self.dir / "multi.jsonl"
        Audit(log, KEY).append({"tool": "init", "status": "allowed"})
        ctx = multiprocessing.get_context("spawn")
        procs = [ctx.Process(target=_writer, args=(str(log), KEY, 15, str(n))) for n in range(4)]
        for p in procs:
            p.start()
        for p in procs:
            p.join(60)
            self.assertEqual(p.exitcode, 0)
        rows = Audit(log, KEY).read_verified()
        self.assertEqual(len(rows), 61)
        for n in range(4):
            self.assertEqual([r["i"] for r in rows if r["tool"] == str(n)], list(range(15)))

    def test_threads_keep_one_valid_chain(self):
        import threading
        log = self.dir / "threads.jsonl"
        audits = [Audit(log, KEY) for _ in range(4)]
        def work(audit, tag):
            for i in range(20):
                audit.append({"tool": tag, "status": "allowed", "i": i})
        threads = [threading.Thread(target=work, args=(a, str(n))) for n, a in enumerate(audits)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        self.assertEqual(len(Audit(log, KEY).read_verified()), 80)
