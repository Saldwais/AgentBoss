import json
import tempfile
import unittest
from pathlib import Path
from urllib.parse import urlencode

from agentboss import Audit
from agentboss.dashboard import search_audit, AuditFilterError
from tests import test_adapters_dashboard_smoke as smoke


class TimeFilterTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.audit = Audit(Path(tmp.name) / "audit.jsonl", b"test-key")
        self.audit.append({"time": "2026-01-02T00:30:00+00:00", "tool": "utc"})
        self.audit.append({"time": "2026-01-01T19:00:00-06:00", "tool": "offset"})
        self.audit.append({"time": "2026-01-02T01:30:00", "tool": "legacy"})

    def tools(self, **filters):
        return [r["tool"] for r in search_audit(self.audit, **filters)]

    def test_timezone_offsets_and_inclusive_boundaries(self):
        self.assertEqual(self.tools(since="2026-01-02T01:00:00Z"), ["offset", "legacy"])
        self.assertEqual(self.tools(until="2026-01-02T04:00:00+03:00"), ["utc", "offset"])
        self.assertEqual(self.tools(since="2026-01-02"), ["utc", "offset", "legacy"])

    def test_invalid_and_reversed_ranges(self):
        for filters in (
            {"since": "yesterday"},
            {"until": "2026-02-30"},
            {"since": "2026-01-03", "until": "2026-01-02"},
        ):
            with self.subTest(filters=filters), self.assertRaises(AuditFilterError):
                search_audit(self.audit, **filters)

    def test_unknown_row_time_only_excluded_from_time_filtered_search(self):
        self.audit.append({"tool": "undated"})
        self.assertIn("undated", self.tools())
        self.assertNotIn("undated", self.tools(since="2026-01-01"))

    def test_dashboard_filter_and_export(self):
        fixture = smoke.DashboardTests("test_audit_search_and_export")
        try:
            fixture.setUp()
            fixture.audit.append({"time": "2026-01-01T19:00:00-06:00", "tool": "offset"})
            fixture.audit.append({"time": "2026-01-02T00:30:00+00:00", "tool": "utc"})
            client = smoke.Client(fixture.base)
            from tests.test_adapters_dashboard_smoke import ALICE
            client.post("/login", {"name": "alice", "secret": ALICE})
            query = urlencode({"since": "2026-01-02T01:00:00Z"})
            status, body, _ = client.get("/export.json?" + query)
            self.assertEqual(status, 200)
            self.assertEqual([r["tool"] for r in json.loads(body)], ["offset"])
            status, body, _ = client.get("/audit?" + query)
            self.assertEqual(status, 200)
            self.assertIn("name='since'", body)
            status, body, _ = client.get("/audit?since=bad")
            self.assertEqual(status, 400)
            self.assertNotIn("integrity failure", body)
        finally:
            fixture.doCleanups()

    def test_tampering_still_fails_before_filter_processing(self):
        path = self.audit.path
        path.write_text(path.read_text().replace('"offset"', '"changed"'))
        with self.assertRaises(ValueError) as caught:
            search_audit(self.audit, since="invalid")
        self.assertNotIsInstance(caught.exception, AuditFilterError)
