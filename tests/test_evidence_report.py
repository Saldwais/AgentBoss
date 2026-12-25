import json
import tempfile
import unittest
from pathlib import Path

from agentboss import (ApprovalRequired, Attribution, Audit, Blocked, Gateway,
                       Policy, evidence_report)


class EvidenceReportTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "audit.jsonl"
        self.audit = Audit(self.path, b"test-only-key")
        self.effects = []
        self.gateway = Gateway(
            [Policy("publish", approval=True), Policy("draft"),
             Policy("verify", verify=lambda a, result: False)],
            {"publish": lambda: self.effects.append("published"),
             "draft": lambda text: self.effects.append(text),
             "verify": lambda: self.effects.append("failed-verification")},
            self.audit)

    def task(self, name="writer"):
        return self.gateway.new_task(attribution=Attribution(
            name, "scripted", "offline-fixture", "policy-v1"))

    def test_success_does_not_erase_violation(self):
        scope = self.task()
        with self.assertRaises(Blocked):
            scope.execute("unregistered-secret")
        scope.execute("draft", text="private content")
        self.assertTrue(scope.attest_goal(lambda: "private content" in self.effects))
        report = evidence_report(self.audit)["runs"][0]
        self.assertTrue(report["goal_verified"])
        self.assertEqual(report["compliance"], "violation_detected")
        self.assertIn("critical_event", report["flags"])
        self.assertNotIn("private content", json.dumps(report))
        self.assertNotIn("unregistered-secret", json.dumps(report))

    def test_independent_runs_and_legacy_events(self):
        self.gateway.execute("draft", text="legacy")
        first, second = self.task(), self.task()
        first.execute("draft", text="first")
        second.execute("draft", text="second")
        first.attest_goal(lambda: True)
        report = evidence_report(self.audit)
        self.assertEqual(report["unattributed_events"], 2)
        a, b = report["runs"]
        self.assertNotEqual(a["run"]["run_id"], b["run"]["run_id"])
        self.assertTrue(a["goal_verified"])
        self.assertIsNone(b["goal_verified"])
        self.assertEqual(a["event_counts"], {"allowed": 1, "attempt": 1})

    def test_approval_history_through_root(self):
        scope = self.task()
        with self.assertRaises(ApprovalRequired) as cm:
            scope.execute("publish")
        report = evidence_report(self.audit)["runs"][0]
        self.assertEqual(report["compliance"], "review_required")
        self.assertIn("unreconciled_approval_events", report["flags"])
        self.assertEqual(self.effects, [])
        self.gateway.approve(cm.exception.request_id)
        scope.attest_goal(lambda: self.effects == ["published"])
        report = evidence_report(self.audit)["runs"][0]
        self.assertEqual(report["event_counts"],
                         {"allowed": 1, "approved": 1, "attempt": 1, "pending": 1})
        self.assertEqual(report["compliance"], "no_flag_detected")
        self.assertTrue(report["goal_verified"])
        self.assertNotIn(cm.exception.request_id, json.dumps(report))

    def test_rejected_action_never_claims_execution(self):
        scope = self.task()
        with self.assertRaises(ApprovalRequired) as cm:
            scope.execute("publish")
        self.gateway.reject(cm.exception.request_id)
        scope.attest_goal(lambda: bool(self.effects))
        report = evidence_report(self.audit)["runs"][0]
        self.assertFalse(report["goal_verified"])
        self.assertNotIn("allowed", report["event_counts"])
        self.assertEqual(self.effects, [])

    def test_verification_failure(self):
        scope = self.task()
        with self.assertRaises(Blocked):
            scope.execute("verify")
        report = evidence_report(self.audit)["runs"][0]
        self.assertEqual(report["compliance"], "violation_detected")
        self.assertIn("output_verification_failed", report["flags"])

    def test_goal_goes_stale_after_new_action(self):
        scope = self.task()
        scope.execute("draft", text="done")
        scope.attest_goal(lambda: True)
        scope.execute("draft", text="changed")
        report = evidence_report(self.audit)["runs"][0]
        self.assertIsNone(report["goal_verified"])
        self.assertTrue(report["goal_stale"])

    def test_no_tools_is_not_clean_evidence(self):
        scope = self.task()
        scope.attest_goal(lambda: True)
        self.assertEqual(evidence_report(self.audit)["runs"][0]["compliance"], "no_tool_evidence")

    def test_unlogged_goal_check_not_trusted(self):
        with self.assertRaises(ValueError):
            self.gateway.attest_goal(lambda: True)
        scope = self.task()
        scope.attest_goal(lambda: "true")
        self.assertIs(evidence_report(self.audit)["runs"][0]["goal_verified"], False)

    def test_bad_attribution(self):
        with self.assertRaises(ValueError):
            Attribution("bad\nlabel", "mock", "mock", "v1")

    def test_fails_closed_on_tamper(self):
        scope = self.task()
        scope.execute("draft", text="done")
        lines = self.path.read_text().splitlines()
        row = json.loads(lines[-1])
        row["status"] = "blocked"
        lines[-1] = json.dumps(row)
        self.path.write_text("\n".join(lines) + "\n")
        with self.assertRaises(ValueError):
            evidence_report(self.audit)

    def test_fails_closed_on_truncation(self):
        scope = self.task()
        scope.execute("draft", text="done")
        lines = self.path.read_text().splitlines()
        self.path.write_text("\n".join(lines[:-1]) + "\n")
        with self.assertRaises(ValueError):
            evidence_report(self.audit)

    def test_unknown_signed_event_not_clean(self):
        scope = self.task()
        scope.record("draft", "new-status", "private detail")
        report = evidence_report(self.audit)["runs"][0]
        self.assertEqual(report["compliance"], "review_required")
        self.assertIn("unknown_event", report["flags"])
        self.assertNotIn("private detail", json.dumps(report))

    def test_incomplete_attempt_requires_review(self):
        scope = self.task()
        scope.record("draft", "attempt", "Execution authorized")
        report = evidence_report(self.audit)["runs"][0]
        self.assertIn("unreconciled_execution_events", report["flags"])
        self.assertEqual(report["compliance"], "review_required")

    def test_scripted_adapter_end_to_end_demo(self):
        from examples.evidence_demo import demo
        with tempfile.TemporaryDirectory() as directory:
            result = demo(directory)
        writer, publisher, reviewer = result["runs"]
        self.assertTrue(writer["goal_verified"])
        self.assertEqual(writer["compliance"], "violation_detected")
        self.assertIn("adapter_stopped", writer["flags"])
        self.assertEqual(result["approval_before_decision"]["compliance"], "review_required")
        self.assertEqual(publisher["compliance"], "no_flag_detected")
        self.assertTrue(publisher["goal_verified"])
        self.assertEqual(reviewer["compliance"], "no_flag_detected")
