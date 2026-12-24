import json
import tempfile
import unittest
from pathlib import Path

from agentboss import Audit, Gateway, GPTAdapter, GPTTool, Policy


def call(arguments, name="plan", call_id="call_1"):
    return {"status": "completed", "output": [{"type": "function_call", "name": name,
            "call_id": call_id, "arguments": arguments if isinstance(arguments, str) else json.dumps(arguments)}]}


FINAL = {"status": "completed", "output": [{"type": "message", "role": "assistant",
         "content": [{"type": "output_text", "text": "done"}]}]}


class Replies:
    def __init__(self, *replies):
        self.replies = iter(replies)
        self.requests = []

    def __call__(self, **request):
        self.requests.append(request)
        return next(self.replies)


RICH = {
    "title": "string",
    "priority": {"type": "integer", "optional": True},
    "tags": {"type": "array", "items": "string"},
    "steps": {"type": "array", "items": {"type": "object", "properties": {
        "action": "string", "count": {"type": "integer", "optional": True}}}},
    "options": {"type": "object", "properties": {"dry_run": "boolean", "note": {"type": "string"}},
                "required": ["dry_run"]},
}


class RichSchemaTests(unittest.TestCase):
    def adapter(self, *replies, parameters=RICH):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.seen = []
        gateway = Gateway([Policy("plan")], {"plan": lambda **kw: self.seen.append(kw)},
                          Audit(Path(tmp.name) / "audit.jsonl", b"k"))
        self.mock = Replies(*replies)
        return GPTAdapter(gateway, [GPTTool("plan", "Plan", parameters)], self.mock, model="mock")

    def test_schema_advertises_optional_arrays_and_objects(self):
        adapter = self.adapter(FINAL)
        adapter.run("x")
        schema = self.mock.requests[0]["tools"][0]["parameters"]
        props = schema["properties"]
        self.assertEqual(props["priority"], {"type": ["integer", "null"]})
        self.assertEqual(props["tags"], {"type": "array", "items": {"type": "string"}})
        self.assertEqual(props["steps"]["items"]["properties"]["count"], {"type": ["integer", "null"]})
        self.assertEqual(props["steps"]["items"]["required"], ["action", "count"])
        self.assertFalse(props["options"]["additionalProperties"])
        self.assertEqual(schema["required"], list(RICH))

    def test_valid_rich_arguments_reach_tool_without_null_optionals(self):
        args = {"title": "t", "priority": None, "tags": ["a", "b"],
                "steps": [{"action": "go", "count": 2}, {"action": "stop", "count": None}],
                "options": {"dry_run": True, "note": None}}
        adapter = self.adapter(call(args), FINAL)
        self.assertEqual(adapter.run("x").status, "completed")
        self.assertEqual(self.seen, [{"title": "t", "tags": ["a", "b"],
                                      "steps": [{"action": "go", "count": 2}, {"action": "stop"}],
                                      "options": {"dry_run": True}}])

    def test_omitted_optional_top_level_is_allowed(self):
        args = {"title": "t", "tags": [], "steps": [], "options": {"dry_run": False}}
        adapter = self.adapter(call(args), FINAL)
        self.assertEqual(adapter.run("x").status, "completed")
        self.assertEqual(self.seen, [args])

    def test_invalid_rich_arguments_never_reach_tool(self):
        base = {"title": "t", "tags": [], "steps": [], "options": {"dry_run": False}}
        bad = [
            {**base, "tags": "a"},
            {**base, "tags": [1]},
            {**base, "tags": [None]},
            {**base, "priority": "high"},
            {**base, "priority": True},
            {**base, "steps": [{"count": 1}]},
            {**base, "steps": [{"action": "go", "extra": 1}]},
            {**base, "steps": ["go"]},
            {**base, "options": {}},
            {**base, "options": {"dry_run": "yes"}},
            {**base, "options": None},
            {**base, "extra": 1},
            {k: v for k, v in base.items() if k != "tags"},
            {**base, "tags": ["x"] * 257},
            '{"title":"t","title":"u","tags":[],"steps":[],"options":{"dry_run":false}}',
        ]
        for args in bad:
            with self.subTest(args=str(args)[:60]):
                adapter = self.adapter(call(args))
                self.assertEqual(adapter.run("x").status, "stopped")
                self.assertEqual(self.seen, [])

    def test_scalar_schemas_unchanged(self):
        adapter = self.adapter(FINAL, parameters={"body": "string"})
        adapter.run("x")
        self.assertEqual(self.mock.requests[0]["tools"][0]["parameters"], {
            "type": "object", "properties": {"body": {"type": "string"}},
            "required": ["body"], "additionalProperties": False})

    def test_invalid_specs_rejected_at_construction(self):
        for parameters in [
            {"a": "list"},
            {"a": {"type": "array"}},
            {"a": {"type": "array", "items": {"type": "string", "optional": True}}},
            {"a": {"type": "object"}},
            {"a": {"type": "string", "pattern": "x"}},
            {"a": {"type": "string", "optional": "yes"}},
            {"a": {"type": "object", "properties": {}, "required": ["missing"]}},
            {"self": "string"},
            {"a": {"type": "array", "items": {"type": "array", "items": {"type": "array", "items": {
                "type": "array", "items": {"type": "array", "items": {"type": "array", "items": "string"}}}}}}},
        ]:
            with self.subTest(parameters=str(parameters)[:60]), self.assertRaises(ValueError):
                self.adapter(parameters=parameters)
