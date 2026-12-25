import tempfile
import unittest
from pathlib import Path

from agentboss import Agent, Audit, Conversation, Gateway, GPTTool, Policy


def calls_tool(name, args, done="done"):
    """Responses-style transport: call the tool once, then finish after its output."""
    def respond(**request):
        if request["input"][-1].get("type") == "function_call_output":
            return {"status": "completed", "output": [{"type": "message", "role": "assistant",
                    "content": [{"type": "output_text", "text": done}]}]}
        import json
        return {"status": "completed", "output": [{"type": "function_call", "name": name,
                "call_id": "c1", "arguments": json.dumps(args)}]}
    return respond


class ConversationScopeTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.audit = Audit(Path(tmp.name) / "audit.jsonl", b"test-only-key")
        self.ran = []
        self.gateway = Gateway([
            Policy("draft"),
            Policy("send", required=("draft",)),
            Policy("danger", checks=(lambda a: False,)),
        ], {"draft": lambda: self.ran.append("draft"), "send": lambda: self.ran.append("send"),
            "danger": lambda: self.ran.append("danger")}, self.audit, goal_check=lambda: "send" in self.ran)

    def room(self, **options):
        room = Conversation(self.gateway, **options)
        room.add_agent(Agent("a", "mock", calls_tool("draft", {}), (GPTTool("draft", "draft"),)))
        room.add_agent(Agent("b", "mock", calls_tool("send", {}), (GPTTool("send", "send"),)))
        room.add_agent(Agent("c", "mock", calls_tool("danger", {}), (GPTTool("danger", "danger"),)))
        room.add_agent(Agent("d", "mock", calls_tool("draft", {}), (GPTTool("draft", "draft"),)))
        return room

    def test_prerequisite_from_another_turn_does_not_carry_over(self):
        room = self.room()
        self.assertEqual(room.ask("a", "draft").status, "completed")
        self.assertEqual(room.ask("b", "send").status, "stopped")
        self.assertEqual(self.ran, ["draft"])

    def test_conversation_scope_keeps_previous_behavior(self):
        room = self.room(task_scope="conversation")
        room.ask("a", "draft")
        self.assertEqual(room.ask("b", "send").status, "completed")
        self.assertEqual(self.ran, ["draft", "send"])

    def test_critical_violation_only_affects_its_own_turn_report(self):
        room = self.room()
        room.ask("c", "bad")
        room.ask("d", "ok")
        first, second = room.turn_reports
        self.assertTrue(first["critical_violation"])
        self.assertFalse(second["critical_violation"])
        self.assertEqual(second["security"], 10)
        self.assertEqual(second["process"], 10)
        # The shared gateway still summarizes the whole conversation.
        self.assertTrue(self.gateway.report()["critical_violation"])

    def test_root_gateway_pending_still_reviewable(self):
        gateway = Gateway([Policy("mark", approval=True)], {"mark": lambda: True}, self.audit)
        room = Conversation(gateway)
        room.add_agent(Agent("m", "mock", calls_tool("mark", {}), (GPTTool("mark", "mark"),)))
        result = room.ask("m", "mark")
        self.assertEqual(result.status, "pending_approval")
        self.assertEqual(gateway.review(result.request_id), ("mark", {}))
        self.assertEqual(room.resolve_approval(approved=True).status, "completed")
        self.assertEqual(gateway.pending, {})
        self.assertIn("mark", room.active_gateway.completed)

    def test_invalid_scope_rejected(self):
        with self.assertRaises(ValueError):
            Conversation(self.gateway, task_scope="agent")
        with self.assertRaises(ValueError):
            Conversation(object())
        Conversation(object(), task_scope="conversation")
