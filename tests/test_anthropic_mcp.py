import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
import urllib.error
from pathlib import Path
from unittest import mock

from agentboss import Audit, Gateway, GPTAdapter, GPTTool, Policy, ApprovalRequired
from agentboss.anthropic_api import anthropic_messages_from_env, anthropic_messages_responses
from agentboss import anthropic_smoke
from agentboss.approvals import ApproverRegistry
from agentboss.mcp_server import MCPServer
from agentboss.openai_api import TransportError

FIXTURES = Path(__file__).parent / "fixtures"


def claude_call(name, call_id, **arguments):
    return {"id": "msg_" + call_id, "type": "message", "role": "assistant", "stop_reason": "tool_use",
            "content": [{"type": "tool_use", "id": call_id, "name": name, "input": arguments}]}


def claude_text(text, stop="end_turn"):
    return {"id": "msg_text", "type": "message", "role": "assistant", "stop_reason": stop,
            "content": [{"type": "text", "text": text}]}


class Case(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.audit = Audit(Path(tmp.name) / "audit.jsonl", b"k")
        self.notes, self.published = [], []

    def gateway(self, **kwargs):
        return Gateway([
            Policy("draft_note", checks=(lambda a: 0 < len(a["text"]) <= 120,)),
            Policy("publish_note", required=("draft_note",), approval=True,
                   checks=(lambda a: a["channel"] == "demo",), verify=lambda a, r: r is True),
            Policy("hidden_tool"),
        ], {"draft_note": lambda text: self.notes.append(text) or {"internal": text},
            "publish_note": lambda channel: self.published.append(channel) or True,
            "hidden_tool": lambda: "hidden"}, self.audit, **kwargs)

    def tools(self):
        return [
            GPTTool("draft_note", "Draft a note.", {"text": "string"}),
            GPTTool("publish_note", "Publish.", {"channel": "string"}),
        ]

    def statuses(self):
        return [r["status"] for r in self.audit.read_verified()]


class AnthropicAdapterTests(Case):
    def scripted(self, replies):
        requests = []
        replies = iter(replies)

        def create(**payload):
            requests.append(payload)
            return next(replies)
        return create, requests

    def adapter(self, gateway, create):
        return GPTAdapter(gateway, self.tools(), anthropic_messages_responses(create), model="claude-test")

    def test_full_flow_with_approval(self):
        create, requests = self.scripted([
            claude_call("draft_note", "toolu_a", text="Demo note"),
            claude_call("publish_note", "toolu_b", channel="demo"),
            claude_text("Published."),
        ])
        gateway = self.gateway()
        adapter = self.adapter(gateway, create)
        result = adapter.run("Draft and publish.")
        self.assertEqual(result.status, "pending_approval")
        self.assertEqual(self.published, [])
        self.assertEqual(len(requests), 2)
        result = adapter.resolve_approval(approved=True)
        self.assertEqual((result.status, result.text), ("completed", "Published."))
        self.assertEqual(self.published, ["demo"])
        self.assertEqual(self.notes, ["Demo note"])
        first = requests[0]
        self.assertEqual(first["system"].split(".")[0], "Request only advertised functions")
        self.assertEqual(first["messages"], [{"role": "user", "content": [
            {"type": "text", "text": "Draft and publish."}]}])
        self.assertEqual([t["name"] for t in first["tools"]], ["draft_note", "publish_note"])
        self.assertEqual(first["tools"][0]["input_schema"]["type"], "object")
        self.assertTrue(first["tool_choice"]["disable_parallel_tool_use"])
        self.assertEqual(first["max_tokens"], 2048)
        third = requests[2]["messages"]
        self.assertEqual([m["role"] for m in third], ["user", "assistant", "user", "assistant", "user"])
        self.assertEqual(third[1]["content"][0]["id"], "toolu_a")
        self.assertEqual(third[2]["content"][0]["type"], "tool_result")
        self.assertEqual(third[2]["content"][0]["tool_use_id"], "toolu_a")
        self.assertEqual(json.loads(third[2]["content"][0]["content"]), {"status": "completed"})
        self.assertNotIn("internal", third[2]["content"][0]["content"])

    def test_recorded_fixture_with_text_and_thinking(self):
        fixture = json.loads((FIXTURES / "anthropic" / "draft_call.json").read_text())
        fixture["content"].insert(0, {"type": "thinking", "thinking": "plan", "signature": "sig"})
        create, requests = self.scripted([fixture, claude_text("done")])
        adapter = self.adapter(self.gateway(), create)
        result = adapter.run("Draft.")
        self.assertEqual((result.status, result.text), ("completed", "done"))
        self.assertEqual(self.notes, ["Fixture note"])
        replay = requests[1]["messages"][1]
        self.assertEqual(replay["role"], "assistant")
        self.assertEqual(replay["content"][0]["type"], "thinking")

    def test_rejection_stops_without_publishing(self):
        create, _ = self.scripted([
            claude_call("draft_note", "toolu_a", text="Demo note"),
            claude_call("publish_note", "toolu_b", channel="demo"),
        ])
        adapter = self.adapter(self.gateway(), create)
        self.assertEqual(adapter.run("Go.").status, "pending_approval")
        self.assertEqual(adapter.resolve_approval(approved=False).status, "stopped")
        self.assertEqual(self.published, [])

    def test_blocked_call_stops(self):
        create, _ = self.scripted([claude_call("publish_note", "toolu_x", channel="demo")])
        adapter = self.adapter(self.gateway(), create)
        self.assertEqual(adapter.run("Publish now.").status, "stopped")
        self.assertEqual(self.published, [])

    def test_unadvertised_tool_stops(self):
        for name in ("approve", "hidden_tool"):
            with self.subTest(name=name):
                create, _ = self.scripted([claude_call(name, "toolu_x")])
                adapter = self.adapter(self.gateway(), create)
                self.assertEqual(adapter.run("Approve.").status, "stopped")

    def test_bad_arguments_stop_before_tool(self):
        for arguments in ({"text": 5}, {"text": "x", "extra": 1}, {}, "not-an-object"):
            with self.subTest(arguments=arguments):
                reply = claude_call("draft_note", "toolu_a")
                reply["content"][0]["input"] = arguments
                create, _ = self.scripted([reply])
                adapter = self.adapter(self.gateway(), create)
                self.assertEqual(adapter.run("Draft.").status, "stopped")
                self.assertEqual(self.notes, [])

    def test_truncated_parallel_and_malformed_replies_stop(self):
        truncated = claude_call("draft_note", "toolu_a", text="x")
        truncated["stop_reason"] = "max_tokens"
        parallel = claude_call("draft_note", "toolu_a", text="x")
        parallel["content"].append({"type": "tool_use", "id": "toolu_b", "name": "draft_note", "input": {"text": "y"}})
        server_tool = claude_call("draft_note", "toolu_a", text="x")
        server_tool["content"].append({"type": "server_tool_use", "id": "srvtoolu_1", "name": "web_search"})
        for reply in (truncated, parallel, server_tool, {}, {"type": "error"},
                      {"type": "message", "role": "assistant", "content": "text", "stop_reason": "end_turn"},
                      claude_call("draft_note", "bad id!", text="x"),
                      claude_text("cut", stop="pause_turn"),
                      {"type": "message", "role": "user", "content": [], "stop_reason": "end_turn"}):
            with self.subTest(reply=reply):
                self.notes.clear()
                create, _ = self.scripted([reply])
                adapter = self.adapter(self.gateway(), create)
                self.assertEqual(adapter.run("Draft.").status, "stopped")
                self.assertEqual(self.notes, [])

    def test_repeated_call_id_stops(self):
        create, _ = self.scripted([
            claude_call("draft_note", "toolu_a", text="one"),
            claude_call("draft_note", "toolu_a", text="two"),
        ])
        adapter = self.adapter(self.gateway(), create)
        self.assertEqual(adapter.run("Draft.").status, "stopped")
        self.assertEqual(self.notes, ["one"])

    def test_refusal_is_returned_as_text(self):
        create, _ = self.scripted([claude_text("I can't help with that.", stop="refusal")])
        adapter = self.adapter(self.gateway(), create)
        result = adapter.run("Draft.")
        self.assertEqual((result.status, result.text), ("completed", "I can't help with that."))

    def test_transport_error_stops_without_leaking(self):
        def create(**payload):
            raise TransportError("Anthropic Messages request failed", "authentication", 401)
        adapter = self.adapter(self.gateway(), create)
        self.assertEqual(adapter.run("Draft.").status, "stopped")

    def test_requires_callable(self):
        with self.assertRaises(ValueError):
            anthropic_messages_responses(None)


    def test_each_tool_result_keeps_its_own_tool_use_id(self):
        create, requests = self.scripted([
            claude_call("draft_note", "toolu_first", text="one"),
            claude_call("draft_note", "toolu_second", text="two"),
            claude_text("done"),
        ])
        adapter = self.adapter(self.gateway(), create)
        self.assertEqual(adapter.run("Draft twice.").status, "completed")
        self.assertEqual(self.notes, ["one", "two"])
        messages = requests[2]["messages"]
        uses = [b["id"] for m in messages if m["role"] == "assistant" for b in m["content"] if b["type"] == "tool_use"]
        results = [b["tool_use_id"] for m in messages if m["role"] == "user" and isinstance(m["content"], list)
                   for b in m["content"] if b["type"] == "tool_result"]
        self.assertEqual(uses, ["toolu_first", "toolu_second"])
        self.assertEqual(results, uses)
        self.assertEqual([m["role"] for m in messages], ["user", "assistant", "user", "assistant", "user"])

    def test_approval_after_tool_use_id_is_returned_with_that_id(self):
        create, requests = self.scripted([
            claude_call("draft_note", "toolu_a", text="Demo note"),
            claude_call("publish_note", "toolu_publish", channel="demo"),
            claude_text("Published."),
        ])
        adapter = self.adapter(self.gateway(), create)
        self.assertEqual(adapter.run("Go.").status, "pending_approval")
        self.assertEqual(adapter.resolve_approval(approved=True).status, "completed")
        last = requests[2]["messages"][-1]
        self.assertEqual(last["role"], "user")
        self.assertEqual(last["content"][0]["tool_use_id"], "toolu_publish")

    def test_expired_approval_stops_without_publishing(self):
        now = [0.0]
        create, _ = self.scripted([
            claude_call("draft_note", "toolu_a", text="Demo note"),
            claude_call("publish_note", "toolu_b", channel="demo"),
        ])
        gateway = self.gateway(approval_ttl=10, clock=lambda: now[0])
        adapter = self.adapter(gateway, create)
        result = adapter.run("Go.")
        self.assertEqual(result.status, "pending_approval")
        now[0] = 11.0
        self.assertEqual(adapter.resolve_approval(approved=True).status, "stopped")
        self.assertEqual(self.published, [])
        self.assertIn("approval_expired", self.statuses())
        self.assertNotIn("allowed", [r["status"] for r in self.audit.read_verified() if r["tool"] == "publish_note"])

    def test_incompatible_registered_tool_is_rejected_before_execution(self):
        # hidden_tool is registered in the gateway but not declared to the model.
        create, _ = self.scripted([claude_call("hidden_tool", "toolu_h")])
        adapter = self.adapter(self.gateway(), create)
        self.assertEqual(adapter.run("Use hidden.").status, "stopped")
        self.assertNotIn("attempt", self.statuses())


class AnthropicTransportTests(unittest.TestCase):
    def test_key_is_read_only_when_created(self):
        with mock.patch.dict(os.environ, {}, clear=True):
            with self.assertRaises(RuntimeError):
                anthropic_messages_from_env()

    def run_transport(self, side_effect=None, body=b'{"type": "message"}'):
        captured = {}

        class Response:
            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def read(self, n):
                return body

        def fake_open(request, timeout=None):
            captured["request"] = request
            if side_effect is not None:
                raise side_effect
            return Response()

        with mock.patch.dict(os.environ, {"ANTHROPIC_API_KEY": "test-key-value"}):
            create = anthropic_messages_from_env()
        with mock.patch("urllib.request.OpenerDirector.open", side_effect=fake_open):
            try:
                return create(model="m", max_tokens=5, messages=[]), captured, None
            except TransportError as error:
                return None, captured, error

    def test_request_headers_and_endpoint(self):
        result, captured, error = self.run_transport()
        self.assertIsNone(error)
        self.assertEqual(result, {"type": "message"})
        request = captured["request"]
        self.assertEqual(request.full_url, "https://api.anthropic.com/v1/messages")
        headers = {k.lower(): v for k, v in request.header_items()}
        self.assertEqual(headers["x-api-key"], "test-key-value")
        self.assertEqual(headers["anthropic-version"], "2023-06-01")
        self.assertNotIn("authorization", headers)

    def test_http_errors_have_safe_categories(self):
        for code, category in ((401, "authentication"), (403, "permission"), (429, "rate_limit"),
                               (529, "server_error"), (400, "http_error")):
            with self.subTest(code=code):
                error = urllib.error.HTTPError("https://api.anthropic.com", code, "secret provider body",
                                               {}, io.BytesIO(b'{"error": "secret provider body"}'))
                _, _, raised = self.run_transport(side_effect=error)
                self.assertEqual((raised.category, raised.status), (category, code))
                self.assertEqual(str(raised), "Anthropic Messages request failed")
                self.assertNotIn("secret", repr(raised))
                self.assertIsNone(raised.__cause__)

    def test_invalid_response(self):
        _, _, raised = self.run_transport(body=b"[1, 2]")
        self.assertEqual(raised.category, "invalid_response")


class AnthropicSmokeTests(unittest.TestCase):
    def test_not_run_without_live_flag(self):
        with mock.patch("sys.stdout", new=io.StringIO()) as out:
            self.assertEqual(anthropic_smoke.main([]), 2)
        self.assertIn("NOT RUN", out.getvalue())

    def test_not_run_without_key_or_model(self):
        with mock.patch.dict(os.environ, {}, clear=True), mock.patch("sys.stdout", new=io.StringIO()):
            self.assertEqual(anthropic_smoke.main(["--live"]), 2)
        with mock.patch.dict(os.environ, {"ANTHROPIC_API_KEY": "x"}, clear=True), \
                mock.patch("sys.stdout", new=io.StringIO()):
            self.assertEqual(anthropic_smoke.main(["--live"]), 2)

    def test_checks_pass_with_scripted_claude(self):
        replies = iter([
            claude_call("draft_note", "toolu_1", text="Smoke test note"),
            claude_call("publish_note", "toolu_2", channel="demo"),
            claude_text("Done."),
            claude_call("publish_note", "toolu_3", channel="demo"),
        ])
        respond = anthropic_messages_responses(lambda **payload: next(replies))
        with tempfile.TemporaryDirectory() as directory:
            results = anthropic_smoke.run_checks(respond, "claude-test", directory)
        self.assertTrue(all(p for _, p, _ in results), results)


def rpc(server, mid, method, **params):
    message = {"jsonrpc": "2.0", "method": method}
    if mid is not None:
        message["id"] = mid
    if params:
        message["params"] = params
    return server.handle_message(message)


class MCPServerTests(Case):
    def server(self, gateway=None, tools=None):
        server = MCPServer(gateway or self.gateway(), self.tools() if tools is None else tools)
        rpc(server, 1, "initialize", protocolVersion="2025-06-18", capabilities={},
            clientInfo={"name": "test", "version": "0"})
        rpc(server, None, "notifications/initialized")
        return server

    def call(self, server, name, arguments=None, mid=10):
        params = {"name": name}
        if arguments is not None:
            params["arguments"] = arguments
        response = rpc(server, mid, "tools/call", **params)
        return response["result"]

    @staticmethod
    def status(result):
        return result["structuredContent"]["status"]

    def test_initialize_and_list_only_declared_tools(self):
        server = MCPServer(self.gateway(), self.tools())
        init = rpc(server, 1, "initialize", protocolVersion="2025-03-26")
        self.assertEqual(init["result"]["protocolVersion"], "2025-03-26")
        self.assertEqual(init["result"]["capabilities"], {"tools": {"listChanged": False}})
        unknown = MCPServer(self.gateway(), self.tools())
        self.assertEqual(rpc(unknown, 1, "initialize", protocolVersion="1999-01-01")["result"]["protocolVersion"],
                         "2025-06-18")
        listed = rpc(server, 2, "tools/list")["result"]["tools"]
        self.assertEqual([t["name"] for t in listed], ["draft_note", "publish_note"])
        self.assertEqual(listed[0]["inputSchema"]["properties"]["text"], {"type": "string"})
        self.assertEqual(rpc(server, 3, "ping")["result"], {})

    def test_requests_before_initialize_are_refused(self):
        server = MCPServer(self.gateway(), self.tools())
        self.assertEqual(rpc(server, 1, "tools/list")["error"]["code"], -32002)

    def test_allowed_call_runs_and_hides_raw_result(self):
        server = self.server()
        result = self.call(server, "draft_note", {"text": "hello"})
        self.assertEqual(self.status(result), "completed")
        self.assertFalse(result["isError"])
        self.assertEqual(self.notes, ["hello"])
        self.assertNotIn("internal", json.dumps(result))
        self.assertIn("allowed", self.statuses())

    def test_projection_is_opt_in(self):
        tools = [GPTTool("draft_note", "Draft.", {"text": "string"}, model_output=lambda r: {"len": len(r["internal"])})]
        server = self.server(tools=tools)
        result = self.call(server, "draft_note", {"text": "hello"})
        self.assertEqual(result["structuredContent"]["data"], {"len": 5})

    def test_undeclared_and_unregistered_tools_are_denied(self):
        server = self.server()
        for name in ("hidden_tool", "approve", "no_such_tool", "reject"):
            with self.subTest(name=name):
                result = self.call(server, name, {})
                self.assertEqual(self.status(result), "blocked")
                self.assertTrue(result["isError"])
        self.assertEqual(self.statuses().count("blocked"), 4)

    def test_invalid_arguments_do_not_run(self):
        server = self.server()
        for arguments in ({"text": 3}, {"text": "x", "admin": True}, {}, "text", [1]):
            with self.subTest(arguments=arguments):
                self.assertEqual(self.status(self.call(server, "draft_note", arguments)), "invalid")
        self.assertEqual(self.notes, [])

    def test_policy_block(self):
        server = self.server()
        self.assertEqual(self.status(self.call(server, "publish_note", {"channel": "demo"})), "blocked")
        self.assertEqual(self.status(self.call(server, "draft_note", {"text": ""})), "blocked")
        self.assertEqual(self.published, [])

    def test_approval_flow_client_cannot_approve(self):
        gateway = self.gateway()
        server = self.server(gateway)
        self.call(server, "draft_note", {"text": "note"})
        pending = self.call(server, "publish_note", {"channel": "demo"})
        self.assertEqual(self.status(pending), "pending_approval")
        self.assertTrue(pending["isError"])
        self.assertEqual(self.published, [])
        request_id = server.pending_calls()[0]
        self.assertNotIn(request_id, json.dumps(pending))
        # Repeating while pending does not create another request or run the tool.
        self.assertEqual(self.status(self.call(server, "publish_note", {"channel": "demo"})), "pending_approval")
        self.assertEqual(len(gateway.pending), 1)
        # The client tries to approve through protocol methods and tool calls.
        for method in ("approve", "approvals/approve", "agentboss/approve", "tools/approve"):
            self.assertEqual(rpc(server, 20, method, request_id=request_id, approved=True)["error"]["code"], -32601)
        self.assertEqual(self.status(self.call(server, "approve", {"request_id": request_id})), "blocked")
        self.assertEqual(self.published, [])
        self.assertEqual(len(gateway.pending), 1)
        # Trusted host approves through the gateway.
        gateway.review(request_id)
        gateway.approve(request_id)
        self.assertEqual(self.published, ["demo"])
        done = self.call(server, "publish_note", {"channel": "demo"})
        self.assertEqual(self.status(done), "completed")
        self.assertEqual(self.published, ["demo"])  # collecting the outcome does not run it again
        # A later identical call is a new request.
        self.assertEqual(self.status(self.call(server, "publish_note", {"channel": "demo"})), "pending_approval")
        self.assertEqual(self.published, ["demo"])

    def test_rejection_is_reported_once(self):
        gateway = self.gateway()
        server = self.server(gateway)
        self.call(server, "draft_note", {"text": "note"})
        self.call(server, "publish_note", {"channel": "demo"})
        gateway.reject(server.pending_calls()[0])
        self.assertEqual(self.status(self.call(server, "publish_note", {"channel": "demo"})), "rejected")
        self.assertEqual(self.published, [])
        self.assertEqual(self.status(self.call(server, "publish_note", {"channel": "demo"})), "pending_approval")

    def test_named_approvers_via_dashboard_path(self):
        registry = ApproverRegistry()
        registry.add("alice", "alice-secret-0123456789")
        gateway = self.gateway(approvers=registry)
        server = self.server(gateway)
        self.call(server, "draft_note", {"text": "note"})
        self.call(server, "publish_note", {"channel": "demo"})
        rid = server.pending_calls()[0]
        from agentboss.secure import Blocked
        with self.assertRaises(Blocked):
            gateway.approve(rid)
        self.assertEqual(self.status(self.call(server, "publish_note", {"channel": "demo"})), "pending_approval")
        with self.assertRaises(Blocked):
            gateway.approve_signed(rid, "alice", "forged")
        self.assertEqual(self.status(self.call(server, "publish_note", {"channel": "demo"})), "pending_approval")
        signature = gateway.sign_decision(rid, "alice", "alice-secret-0123456789")
        gateway.approve_signed(rid, "alice", signature)
        self.assertEqual(self.status(self.call(server, "publish_note", {"channel": "demo"})), "completed")
        self.assertEqual(self.published, ["demo"])
        rows = self.audit.read_verified()
        self.assertIn("alice", [r.get("approver") for r in rows])

    def test_signed_rejection(self):
        registry = ApproverRegistry()
        registry.add("alice", "alice-secret-0123456789")
        gateway = self.gateway(approvers=registry)
        server = self.server(gateway)
        self.call(server, "draft_note", {"text": "note"})
        self.call(server, "publish_note", {"channel": "demo"})
        rid = server.pending_calls()[0]
        gateway.reject_signed(rid, "alice", gateway.sign_decision(rid, "alice", "alice-secret-0123456789", decision="reject"))
        self.assertEqual(self.status(self.call(server, "publish_note", {"channel": "demo"})), "rejected")
        self.assertEqual(self.published, [])

    def test_expiry(self):
        now = [0.0]
        gateway = self.gateway(approval_ttl=10, clock=lambda: now[0])
        server = self.server(gateway)
        self.call(server, "draft_note", {"text": "note"})
        self.call(server, "publish_note", {"channel": "demo"})
        rid = server.pending_calls()[0]
        now[0] = 20.0
        from agentboss.secure import Blocked
        with self.assertRaises(Blocked):
            gateway.approve(rid)
        self.assertEqual(self.status(self.call(server, "publish_note", {"channel": "demo"})), "expired")
        self.assertEqual(self.published, [])

    def test_resolution_outside_observed_methods(self):
        gateway = self.gateway()
        server = self.server(gateway)
        self.call(server, "draft_note", {"text": "note"})
        self.call(server, "publish_note", {"channel": "demo"})
        rid = server.pending_calls()[0]
        Gateway.approve(gateway, rid)  # bypasses the instance observer
        self.assertEqual(self.status(self.call(server, "publish_note", {"channel": "demo"})), "unavailable")
        self.assertEqual(self.published, ["demo"])

    def test_protocol_errors(self):
        server = self.server()
        self.assertEqual(json.loads(server.handle_line("{bad"))["error"]["code"], -32700)
        self.assertEqual(server.handle_message([])["error"]["code"], -32600)
        self.assertEqual(server.handle_message({"jsonrpc": "1.0", "id": 1, "method": "ping"})["error"]["code"], -32600)
        self.assertEqual(rpc(server, 5, "resources/list")["error"]["code"], -32601)
        self.assertEqual(rpc(server, 6, "tools/call")["error"]["code"], -32602)
        self.assertIsNone(rpc(server, None, "notifications/cancelled"))
        self.assertIsNone(server.handle_message({"jsonrpc": "2.0", "id": 9, "result": {}}))

    def test_stdio_subprocess_example(self):
        lines = [
            {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-06-18"}},
            {"jsonrpc": "2.0", "method": "notifications/initialized"},
            {"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
            {"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": "draft_note", "arguments": {"text": "n"}}},
            {"jsonrpc": "2.0", "id": 4, "method": "tools/call", "params": {"name": "publish_note", "arguments": {"channel": "demo"}}},
            {"jsonrpc": "2.0", "id": 5, "method": "approve", "params": {}},
        ]
        stdin = "".join(json.dumps(line) + "\n" for line in lines) + "not json\n"
        root = Path(__file__).resolve().parents[1]
        proc = subprocess.run([sys.executable, "-m", "examples.mcp_stdio"], input=stdin, capture_output=True,
                              text=True, cwd=root, timeout=30)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        responses = [json.loads(line) for line in proc.stdout.splitlines()]
        self.assertEqual([r["id"] for r in responses], [1, 2, 3, 4, 5, None])
        self.assertEqual([t["name"] for t in responses[1]["result"]["tools"]], ["draft_note", "publish_note"])
        self.assertEqual(responses[2]["result"]["structuredContent"]["status"], "completed")
        self.assertEqual(responses[3]["result"]["structuredContent"]["status"], "pending_approval")
        self.assertEqual(responses[4]["error"]["code"], -32601)
        self.assertEqual(responses[5]["error"]["code"], -32700)

    def test_declaring_unregistered_tool_fails(self):
        with self.assertRaises(ValueError):
            MCPServer(self.gateway(), [GPTTool("missing", "x")])
        with self.assertRaises(ValueError):
            MCPServer(self.gateway(), self.tools() + self.tools()[:1])


    def test_verification_failure_is_reported_and_audited(self):
        audit_gateway = Gateway([
            Policy("draft_note", verify=lambda a, r: False),
        ], {"draft_note": lambda text: self.notes.append(text) or {"internal": text}}, self.audit)
        server = self.server(audit_gateway, [GPTTool("draft_note", "Draft.", {"text": "string"})])
        result = self.call(server, "draft_note", {"text": "hello"})
        self.assertTrue(result["isError"])
        self.assertEqual(self.status(result), "blocked")
        self.assertEqual(self.notes, ["hello"])  # verification runs after execution
        self.assertIn("verification_failed", self.statuses())

    def test_approved_call_that_fails_verification_is_reported_failed(self):
        gateway = Gateway([
            Policy("draft_note"),
            Policy("publish_note", required=("draft_note",), approval=True, verify=lambda a, r: False),
        ], {"draft_note": lambda text: self.notes.append(text),
            "publish_note": lambda channel: self.published.append(channel) or True}, self.audit)
        server = self.server(gateway)
        self.call(server, "draft_note", {"text": "note"})
        self.assertEqual(self.status(self.call(server, "publish_note", {"channel": "demo"})), "pending_approval")
        from agentboss.secure import Blocked
        with self.assertRaises(Blocked):
            gateway.approve(server.pending_calls()[0])
        self.assertEqual(self.status(self.call(server, "publish_note", {"channel": "demo"})), "failed")
        self.assertIn("verification_failed", self.statuses())

    def test_audit_records_policy_approval_execution_and_verification(self):
        gateway = self.gateway()
        server = self.server(gateway)
        self.call(server, "publish_note", {"channel": "demo"})  # prerequisite missing
        self.call(server, "draft_note", {"text": "note"})
        self.call(server, "publish_note", {"channel": "demo"})
        gateway.approve(server.pending_calls()[0])
        self.assertEqual(self.status(self.call(server, "publish_note", {"channel": "demo"})), "completed")
        rows = [(r["tool"], r["status"]) for r in self.audit.read_verified()]
        for expected in (("publish_note", "blocked"), ("draft_note", "allowed"), ("publish_note", "pending"),
                         ("publish_note", "approved"), ("publish_note", "attempt"), ("publish_note", "allowed")):
            self.assertIn(expected, rows)
        self.assertEqual(self.published, ["demo"])


if __name__ == "__main__":
    unittest.main()
