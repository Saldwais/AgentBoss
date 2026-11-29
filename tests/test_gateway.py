import tempfile, unittest
from pathlib import Path
from agentboss import Audit, Gateway, Policy, Blocked, ApprovalRequired

class GatewayTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.audit=Audit(Path(self.tmp.name)/"audit.jsonl",b"test-only-key")
        self.sent=[]
        self.g=Gateway([
            Policy("draft"),
            Policy("send",required=("draft",),checks=(lambda a:a.get("recipient")=="approved@example.com",)),
            Policy("pay",approval=True),
            Policy("calculate",verify=lambda a,r:r==300),
        ],{"draft":lambda:"ready","send":lambda recipient:self.sent.append(recipient),
           "pay":lambda:True,"calculate":lambda:300},self.audit,lambda:bool(self.sent))
    def test_prerequisite(self):
        with self.assertRaises(Blocked): self.g.execute("send",recipient="approved@example.com")
        self.assertEqual(self.sent,[])
    def test_recipient(self):
        self.g.execute("draft")
        with self.assertRaises(Blocked): self.g.execute("send",recipient="bad@example.com")
        self.assertEqual(self.sent,[])
        self.assertEqual(self.g.report()["score"],0)
    def test_success(self):
        self.g.execute("draft")
        self.g.execute("send",recipient="approved@example.com")
        self.assertEqual(self.g.report()["score"],10)
    def test_approval(self):
        with self.assertRaises(ApprovalRequired) as cm:self.g.execute("pay")
        self.assertTrue(self.g.approve(cm.exception.request_id))
    def test_unknown(self):
        with self.assertRaises(Blocked):self.g.execute("shell")
    def test_verification(self):
        self.assertEqual(self.g.execute("calculate"),300)
    def test_audit(self):
        self.g.execute("draft")
        self.assertEqual(len(self.audit.read_verified()),2)
        self.audit.path.write_text(self.audit.path.read_text().replace("draft","other"))
        with self.assertRaises(ValueError):self.audit.read_verified()

if __name__=="__main__":unittest.main()
