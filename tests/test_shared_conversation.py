import json
from io import BytesIO
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from agentboss import Agent, Audit, Conversation, Gateway, GPTTool, Policy, ollama_responses
from agentboss.ollama import ollama_chat


def native(text="", *, calls=None, thinking=""):
    message = {"role": "assistant", "content": text, "thinking": thinking}
    if calls is not None:
        message["tool_calls"] = calls
    return {"done": True, "message": message}


def call(name="mark", **args):
    return {"type": "function", "function": {"name": name, "arguments": args}}


class Replies:
    def __init__(self, *replies):
        self._replies = iter(replies)
        self.requests = []

    def __call__(self, **request):
        self.requests.append(request)
        return next(self._replies)


def final(text):
    return {"status": "completed", "output": [
        {"type": "message", "role": "assistant",
         "content": [{"type": "output_text", "text": text}]},
    ]}


class SharedConversationTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.effects, self.trace = [], []
        self.audit = Audit(Path(directory.name) / "audit.jsonl", b"test-only")
        self.gateway = Gateway([Policy("mark", approval=True)],
                               {"mark": lambda label: self.effects.append(label)}, self.audit)
        self.room = Conversation(self.gateway, emit=self.trace.append)

    def add_local(self, *replies, name="local"):
        transport = Replies(*replies)
        self.room.add_agent(Agent(name, "mock", ollama_responses(transport),
                                  (GPTTool("mark", "Synthetic mark", {"label": "string"}),), local=True))
        return transport

    def add_cloud(self, *replies, name="gpt"):
        transport = Replies(*replies)
        self.room.add_agent(Agent(name, "mock", transport))
        return transport

    def test_local_and_two_cloud_agents_exchange_shared_context(self):
        local = self.add_local(native("LOCAL SHARED DRAFT"), native("LOCAL FOLLOW-UP"))
        cloud_a = self.add_cloud(final("GPT SHARED REVIEW"))
        cloud_b = self.add_cloud(final("SECOND CLOUD REVIEW"), name="cloud2")
        self.assertEqual(self.room.agents, ("local", "gpt", "cloud2"))
        self.room.ask("local", "draft this", share=True)
        self.room.ask("gpt", "review")
        self.room.ask("cloud2", "compare")
        self.room.ask("local", "what did they say")
        self.assertIn("LOCAL SHARED DRAFT", repr(cloud_a.requests))
        self.assertIn("GPT SHARED REVIEW", repr(cloud_b.requests))
        self.assertIn("SECOND CLOUD REVIEW", repr(local.requests[-1]))
        self.assertNotIn("tools", cloud_a.requests[0])
        self.assertEqual(self.room.messages[-1].speaker, "local")

    def test_private_turn_never_becomes_cloud_or_shareable_local_history(self):
        local = self.add_local(native("PRIVATE ANSWER"), native("ANOTHER PRIVATE ANSWER"),
                               native("SHARED ANSWER"))
        cloud = self.add_cloud(final("cloud reply"))
        self.room.ask("local", "PRIVATE PROMPT")
        self.room.ask("local", "local follow-up")
        self.room.ask("local", "public request", share=True)
        self.room.ask("gpt", "cloud request")
        self.assertIn("PRIVATE ANSWER", repr(local.requests[1]))
        self.assertNotIn("PRIVATE", repr(local.requests[2]) + repr(cloud.requests))
        self.assertIn("SHARED ANSWER", repr(cloud.requests))
        self.assertTrue(self.room.messages[0].private)
        self.assertNotIn("PRIVATE", repr(self.room.messages))

    def test_local_approval_pauses_all_agents_then_replays_only_to_local(self):
        local = self.add_local(native("I approve", calls=[call(label="PRIVATE ARG")],
                                      thinking="PRIVATE THINKING"), native("local done"))
        cloud = self.add_cloud(final("cloud done"))
        result = self.room.ask("local", "make a mark")
        self.assertEqual(result.status, "pending_approval")
        self.assertEqual(self.gateway.review(result.request_id), ("mark", {"label": "PRIVATE ARG"}))
        self.assertEqual(self.effects, [])
        with self.assertRaises(RuntimeError):
            self.room.ask("gpt", "go now")
        self.assertEqual(len(local.requests), 1)
        self.assertEqual(cloud.requests, [])
        self.assertEqual(self.room.resolve_approval(approved=True).status, "completed")
        self.room.ask("gpt", "continue")
        self.assertEqual(self.effects, ["PRIVATE ARG"])
        messages = local.requests[-1]["messages"]
        self.assertEqual(messages[-2]["thinking"], "PRIVATE THINKING")
        self.assertEqual(messages[-2]["tool_calls"], [call(label="PRIVATE ARG")])
        self.assertEqual(messages[-1]["tool_name"], "mark")
        self.assertEqual(json.loads(messages[-1]["content"]), {"status": "completed"})
        supervise = [row for row in self.trace if row["event"] == "supervision"]
        self.assertEqual([(row["agent"], row["level"]) for row in supervise],
                         [("local", "amber"), ("local", "green")])
        self.assertNotIn("PRIVATE", repr(self.trace) + self.audit.path.read_text() + repr(cloud.requests))
        self.assertNotIn(result.request_id, repr(local.requests))

    def test_local_tool_does_not_run_on_host_rejection(self):
        local = self.add_local(native(calls=[call(label="synthetic")]))
        self.room.ask("local", "mark")
        self.assertEqual(self.room.resolve_approval(approved=False).status, "stopped")
        self.assertEqual(self.effects, [])
        self.assertEqual(len(local.requests), 1)
        self.assertEqual(self.trace[-1]["level"], "red")

    def test_local_cannot_call_hidden_tools_or_submit_batches(self):
        self.add_local(native(calls=[call("approve")]),
                       native(calls=[call(label="one"), call(label="two")]),
                       native(calls=[call(label=5)]))
        for i in range(3):
            self.assertEqual(self.room.ask("local", f"test {i}").status, "stopped")
        self.assertEqual(self.effects, [])
        self.assertEqual(self.gateway.pending, {})
        self.assertTrue(all(row["level"] == "red" for row in self.trace))

    def test_shared_turn_never_exports_local_tool_protocol(self):
        self.add_local(native(calls=[call(label="INTERNAL ARG")], thinking="INTERNAL THINKING"),
                       native("Shareable final text."))
        cloud = self.add_cloud(final("review done"))
        self.room.ask("local", "mark this", share=True)
        self.room.resolve_approval(approved=True)
        self.room.ask("gpt", "review")
        self.assertIn("Shareable final text", repr(cloud.requests))
        self.assertNotIn("INTERNAL", repr(cloud.requests))
        self.assertNotIn("function_call_output", repr(cloud.requests))

    def test_native_transport_does_not_read_cloud_keys(self):
        with patch.dict("os.environ", {"OPENAI_API_KEY": "mock-private-key",
                                       "OLLAMA_HOST": "https://untrusted.example"}, clear=True):
            with patch("agentboss.ollama.build_opener") as factory:
                opener = factory.return_value
                opener.open.return_value = BytesIO(b'{"done": true, "message": {"role": "assistant"}}')
                reply = ollama_chat(port=12345)(model="installed")
                request = opener.open.call_args.args[0]
                self.assertTrue(reply["done"])
                self.assertEqual(request.full_url, "http://127.0.0.1:12345/api/chat")
                self.assertIsNone(request.get_header("Authorization"))
                self.assertEqual(factory.call_args.args[0].proxies, {})
                self.assertNotIn("mock-private-key", repr(request.headers) + repr(request.data))

    def test_native_transport_rejects_duplicate_json_keys(self):
        with patch("agentboss.ollama.build_opener") as factory:
            factory.return_value.open.return_value = BytesIO(b'{"done":false,"done":true}')
            with self.assertRaisesRegex(RuntimeError, "^Local Ollama chat request failed$"):
                ollama_chat()(model="installed")
