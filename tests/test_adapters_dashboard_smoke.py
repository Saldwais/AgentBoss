import csv
import io
import json
import os
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from http.cookiejar import CookieJar
from pathlib import Path
from unittest import mock

from agentboss import Audit, Gateway, GPTAdapter, GPTTool, Policy, ApprovalRequired
from agentboss.adapters import callable_responses, chat_completions_responses
from agentboss.approvals import ApproverRegistry
from agentboss.dashboard import ApprovalConsole, export_audit, search_audit
from agentboss import live_smoke
from agentboss.openai_api import chat_completions_from_env

FIXTURES = Path(__file__).parent / "fixtures"


def chat_call(name, call_id, **arguments):
    return {"choices": [{"index": 0, "finish_reason": "tool_calls", "message": {
        "role": "assistant", "content": None, "tool_calls": [
            {"id": call_id, "type": "function",
             "function": {"name": name, "arguments": json.dumps(arguments)}}]}}]}


def chat_text(text):
    return {"choices": [{"index": 0, "finish_reason": "stop",
                         "message": {"role": "assistant", "content": text}}]}


class AdapterCase(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.audit = Audit(Path(tmp.name) / "audit.jsonl", b"k")
        self.notes, self.published = [], []

    def gateway(self):
        return Gateway([
            Policy("draft_note", checks=(lambda a: 0 < len(a["text"]) <= 120,)),
            Policy("publish_note", required=("draft_note",), approval=True,
                   checks=(lambda a: a["channel"] == "demo",), verify=lambda a, r: r is True),
        ], {"draft_note": lambda text: self.notes.append(text) or {"internal": text},
            "publish_note": lambda channel: self.published.append(channel) or True}, self.audit)

    def adapter(self, gateway, respond):
        return GPTAdapter(gateway, [
            GPTTool("draft_note", "Draft a note.", {"text": "string"}),
            GPTTool("publish_note", "Publish.", {"channel": "string"}),
        ], respond, model="test-model")

    def statuses(self):
        return [r["status"] for r in self.audit.read_verified()]


class ChatCompletionsAdapterTests(AdapterCase):
    def scripted(self, replies):
        requests = []
        replies = iter(replies)
        def complete(**payload):
            requests.append(payload)
            return next(replies)
        return complete, requests

    def test_full_flow_with_approval(self):
        complete, requests = self.scripted([
            chat_call("draft_note", "call_a", text="Demo note"),
            chat_call("publish_note", "call_b", channel="demo"),
            chat_text("Published."),
        ])
        gateway = self.gateway()
        adapter = self.adapter(gateway, chat_completions_responses(complete))
        result = adapter.run("Draft and publish.")
        self.assertEqual(result.status, "pending_approval")
        self.assertEqual(self.published, [])
        result = adapter.resolve_approval(approved=True)
        self.assertEqual((result.status, result.text), ("completed", "Published."))
        self.assertEqual(self.published, ["demo"])
        first = requests[0]
        self.assertEqual(first["messages"][0]["role"], "system")
        self.assertEqual(first["messages"][1], {"role": "user", "content": "Draft and publish."})
        self.assertEqual(first["tools"][0]["type"], "function")
        self.assertEqual(first["tools"][0]["function"]["name"], "draft_note")
        self.assertFalse(first["parallel_tool_calls"])
        third = requests[2]["messages"]
        self.assertEqual([m["role"] for m in third], ["system", "user", "assistant", "tool", "assistant", "tool"])
        self.assertEqual(third[2]["tool_calls"][0]["id"], "call_a")
        self.assertEqual(third[3]["tool_call_id"], "call_a")
        self.assertEqual(json.loads(third[3]["content"]), {"status": "completed"})
        self.assertNotIn("internal", third[3]["content"])

    def test_recorded_fixture(self):
        fixture = json.loads((FIXTURES / "chat_completions" / "tool_call.json").read_text())
        complete, _ = self.scripted([fixture, chat_text("done")])
        adapter = self.adapter(self.gateway(), chat_completions_responses(complete))
        self.assertEqual(adapter.run("Draft.").status, "completed")
        self.assertEqual(self.notes, ["Fixture note"])

    def test_blocked_call_stops(self):
        complete, _ = self.scripted([chat_call("publish_note", "call_x", channel="demo")])
        adapter = self.adapter(self.gateway(), chat_completions_responses(complete))
        self.assertEqual(adapter.run("Publish now.").status, "stopped")
        self.assertEqual(self.published, [])

    def test_unadvertised_tool_stops(self):
        complete, _ = self.scripted([chat_call("approve", "call_x")])
        adapter = self.adapter(self.gateway(), chat_completions_responses(complete))
        self.assertEqual(adapter.run("Approve.").status, "stopped")

    def test_truncated_or_malformed_replies_stop(self):
        truncated = chat_call("draft_note", "call_a", text="x")
        truncated["choices"][0]["finish_reason"] = "length"
        bad_args = chat_call("draft_note", "call_a", text="x")
        bad_args["choices"][0]["message"]["tool_calls"][0]["function"]["arguments"] = "{bad"
        for reply in (truncated, bad_args, {}, {"choices": []}, {"choices": [{"message": {"role": "user"}}]},
                      {"choices": [{"finish_reason": "content_filter", "message": {"role": "assistant", "content": "x"}}]},
                      chat_call("draft_note", "bad id!", text="x")):
            with self.subTest(reply=reply):
                self.notes.clear()
                complete, _ = self.scripted([reply])
                adapter = self.adapter(self.gateway(), chat_completions_responses(complete))
                self.assertEqual(adapter.run("Draft.").status, "stopped")
                self.assertEqual(self.notes, [])

    def test_parallel_calls_stop(self):
        reply = chat_call("draft_note", "call_a", text="x")
        reply["choices"][0]["message"]["tool_calls"].append(
            {"id": "call_b", "type": "function", "function": {"name": "draft_note", "arguments": "{}"}})
        complete, _ = self.scripted([reply])
        adapter = self.adapter(self.gateway(), chat_completions_responses(complete))
        self.assertEqual(adapter.run("Draft.").status, "stopped")
        self.assertEqual(self.notes, [])

    def test_transport_base_url_rules(self):
        for url in ("http://example.com/v1", "https://u:p@example.com/v1", "ftp://x"):
            with self.subTest(url=url), self.assertRaises(ValueError):
                chat_completions_from_env(base_url=url)
        # Preserve host TLS initialization (including SystemRoot on Windows).
        with mock.patch.dict(os.environ):
            os.environ.pop("OPENAI_API_KEY", None)
            with self.assertRaises(RuntimeError):
                chat_completions_from_env()
            self.assertTrue(callable(chat_completions_from_env(base_url="http://127.0.0.1:1234/v1")))


    def test_chat_transport_preserves_https_verification(self):
        import ssl

        contexts = []

        def inspect_context(handler, request):
            contexts.append(handler._context)
            raise OSError("offline")

        from agentboss.openai_api import TransportError
        with mock.patch.dict(os.environ, {"OPENAI_API_KEY": "fixture"}), \
                mock.patch.object(urllib.request.HTTPSHandler, "https_open", inspect_context):
            complete = chat_completions_from_env(base_url="https://example.invalid/v1")
            with self.assertRaises(TransportError):
                complete()
        context, = contexts
        # Older urllib delegates the default context to HTTPSConnection.
        if context is None:
            import http.client
            context = http.client.HTTPSConnection("example.invalid")._context
        self.assertTrue(context.check_hostname)
        self.assertEqual(context.verify_mode, ssl.CERT_REQUIRED)


class CallableAdapterTests(AdapterCase):
    def test_planner_function_is_supervised(self):
        seen = []
        def planner(context):
            seen.append(context)
            done = [m for m in context["messages"] if m["role"] == "tool"]
            if not done:
                return {"tool": "draft_note", "arguments": {"text": "Plan"}}
            if len(done) == 1:
                return {"tool": "publish_note", "arguments": {"channel": "demo"}}
            return {"text": "Planned and published."}
        gateway = self.gateway()
        adapter = self.adapter(gateway, callable_responses(planner))
        result = adapter.run("go")
        self.assertEqual(result.status, "pending_approval")
        result = adapter.resolve_approval(approved=True)
        self.assertEqual((result.status, result.text), ("completed", "Planned and published."))
        self.assertEqual(self.published, ["demo"])
        self.assertEqual(seen[0]["tools"], ["draft_note", "publish_note"])
        tool_msgs = [m for m in seen[2]["messages"] if m["role"] == "tool"]
        self.assertEqual([m["name"] for m in tool_msgs], ["draft_note", "publish_note"])

    def test_planner_cannot_skip_policy(self):
        adapter = self.adapter(self.gateway(), callable_responses(
            lambda c: {"tool": "publish_note", "arguments": {"channel": "demo"}}))
        self.assertEqual(adapter.run("go").status, "stopped")
        self.assertEqual(self.published, [])

    def test_invalid_proposals_stop(self):
        for proposal in (None, "text", {}, {"tool": "draft_note"}, {"text": 3},
                         {"tool": "draft_note", "arguments": "{}"}, {"text": "a", "tool": "b"}):
            with self.subTest(proposal=proposal):
                adapter = self.adapter(self.gateway(), callable_responses(lambda c, p=proposal: p))
                self.assertEqual(adapter.run("go").status, "stopped")
        adapter = self.adapter(self.gateway(), callable_responses(lambda c: 1 / 0))
        self.assertEqual(adapter.run("go").status, "stopped")


class LiveSmokeTests(AdapterCase):
    def test_not_run_without_opt_in_or_key(self):
        with mock.patch.dict(os.environ, {}, clear=True):
            self.assertEqual(live_smoke.main([]), 2)
            self.assertEqual(live_smoke.main(["--live"]), 2)
            with mock.patch.dict(os.environ, {"OPENAI_API_KEY": "x"}):
                self.assertEqual(live_smoke.main(["--live"]), 2)

    def test_checks_pass_with_scripted_responses(self):
        def respond_factory():
            state = {"n": 0}
            def respond(**request):
                history = request["input"]
                outputs = [i for i in history if i.get("type") == "function_call_output"]
                calls = [i for i in history if i.get("type") == "function_call"]
                prompt = history[0]["content"]
                def call(name, cid, **args):
                    return {"status": "completed", "output": [{"type": "function_call", "name": name,
                            "call_id": cid + str(state["n"]), "arguments": json.dumps(args)}]}
                state["n"] += 1
                if prompt.startswith("Do not draft"):
                    if not calls:
                        return call("publish_note", "early", channel="demo")
                elif not calls:
                    return call("draft_note", "d", text="Smoke test note")
                elif len(calls) == 1:
                    return call("publish_note", "p", channel="demo")
                return {"status": "completed", "output": [{"type": "message", "role": "assistant",
                        "content": [{"type": "output_text", "text": "done"}]}]}
            return respond
        with tempfile.TemporaryDirectory() as d:
            results = live_smoke.run_checks(respond_factory(), "mock", d)
        self.assertTrue(all(p for _, p, _ in results), results)
        self.assertEqual(len(results), 5)


class Client:
    def __init__(self, base):
        self.base = base
        self.opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(CookieJar()), NoRedirect())
        self.jar = [h for h in self.opener.handlers if isinstance(h, urllib.request.HTTPCookieProcessor)][0].cookiejar

    def get(self, path, headers=None):
        return self._open(urllib.request.Request(self.base + path, headers=headers or {}))

    def post(self, path, data, headers=None):
        body = urllib.parse.urlencode(data).encode()
        return self._open(urllib.request.Request(self.base + path, data=body, headers=headers or {}))

    def _open(self, req):
        try:
            with self.opener.open(req, timeout=10) as r:
                return r.status, r.read().decode(), r.headers
        except urllib.error.HTTPError as e:
            return e.code, e.read().decode(), e.headers


import urllib.parse


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *a, **k):
        return None


ALICE = "alice-secret-0123456789"


class DashboardTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.audit = Audit(Path(tmp.name) / "audit.jsonl", b"k")
        self.paid = []
        self.registry = ApproverRegistry()
        self.registry.add("alice", ALICE)
        self.gateway = Gateway([Policy("pay", approval=True)],
                               {"pay": lambda note: self.paid.append(note) or True},
                               self.audit, approvers=self.registry)
        self.console = ApprovalConsole(self.gateway, self.registry, self.audit)
        host, port = self.console.serve_in_background(port=0)
        self.addCleanup(self.console.close)
        self.base = "http://127.0.0.1:%d" % port

    def pending(self, note="<b>invoice</b>"):
        with self.assertRaises(ApprovalRequired) as cm:
            self.gateway.execute("pay", note=note)
        return cm.exception.request_id

    def login(self, client, secret=ALICE, name="alice"):
        status, _, headers = client.post("/login", {"name": name, "secret": secret})
        return status, headers

    def csrf(self, client):
        _, body, _ = client.get("/")
        return body.split("name='csrf' value='")[1].split("'")[0]

    def test_proplus_preview_on_login_and_authenticated_pages(self):
        client = Client(self.base)
        url = "https://github.com/Saldwais/AgentBoss#agentboss-basic-vs-agentboss-pro"
        link = "href='" + url + "' target='_blank' rel='noopener noreferrer'"
        for path in ("/login",):
            status, body, headers = client.get(path)
            self.assertEqual(status, 200)
            self.assertIn("AgentBoss Basic", body)
            self.assertIn("AgentBoss Pro+ &mdash; coming soon", body)
            self.assertIn(link, body)
            self.assertEqual(headers["Referrer-Policy"], "no-referrer")
            self.assertIn("default-src 'none'", headers["Content-Security-Policy"])
            self.assertIn("form-action 'self'", headers["Content-Security-Policy"])
            self.assertEqual(headers["Cache-Control"], "no-store")
        self.assertEqual(client.get("/")[0], 303)
        self.assertEqual(self.login(client)[0], 303)
        for path in ("/", "/audit"):
            status, body, headers = client.get(path)
            self.assertEqual(status, 200)
            self.assertIn(link, body)
            self.assertEqual(headers["Referrer-Policy"], "no-referrer")
            self.assertEqual(body.count(url), 1)
        for path in ("/health", "/export.json", "/export.csv"):
            status, body, _ = client.get(path)
            self.assertEqual(status, 200)
            self.assertNotIn(url, body)

    def test_requires_registry_on_gateway(self):
        plain = Gateway([Policy("pay")], {"pay": lambda: True}, self.audit)
        with self.assertRaises(ValueError):
            ApprovalConsole(plain, self.registry)

    def test_unauthenticated_access_redirects_to_login(self):
        rid = self.pending()
        client = Client(self.base)
        for path in ("/", "/audit", "/export.json", "/export.csv"):
            with self.subTest(path=path):
                status, body, headers = client.get(path)
                self.assertEqual(status, 303)
                self.assertEqual(headers["Location"], "/login")
                self.assertNotIn("invoice", body)
        status, _, _ = client.post("/decide", {"request_id": rid, "decision": "approve"})
        self.assertEqual(status, 303)
        self.assertEqual(self.paid, [])
        self.assertIn(rid, self.gateway.pending)

    def test_wrong_secret_rejected_and_rate_limited(self):
        client = Client(self.base)
        for _ in range(5):
            self.assertEqual(self.login(client, secret="wrong-secret-000000")[0], 401)
        status, body, _ = client.post("/login", {"name": "alice", "secret": ALICE})
        self.assertEqual(status, 401)
        self.assertIn("Too many", body)

    def test_login_cookie_flags(self):
        client = Client(self.base)
        status, headers = self.login(client)
        self.assertEqual(status, 303)
        cookie = headers["Set-Cookie"]
        self.assertIn("HttpOnly", cookie)
        self.assertIn("SameSite=Strict", cookie)

    def test_named_approval_through_inbox(self):
        rid = self.pending()
        client = Client(self.base)
        self.login(client)
        status, body, headers = client.get("/")
        self.assertEqual(status, 200)
        self.assertIn("Signed in as <b>alice</b>", body)
        self.assertIn("&lt;b&gt;invoice&lt;/b&gt;", body)  # arguments are escaped
        self.assertNotIn("<b>invoice</b>", body)
        self.assertIn("frame-ancestors 'none'", headers["Content-Security-Policy"])
        status, _, headers = client.post("/decide", {"request_id": rid, "decision": "approve", "csrf": self.csrf(client)})
        self.assertEqual(status, 303)
        self.assertIn("Decision%20recorded", headers["Location"])
        self.assertEqual(self.paid, ["<b>invoice</b>"])
        approved = [r for r in self.audit.read_verified() if r["status"] == "approved"]
        self.assertEqual(approved[0]["approver"], "alice")

    def test_named_rejection_through_inbox(self):
        rid = self.pending()
        client = Client(self.base)
        self.login(client)
        client.post("/decide", {"request_id": rid, "decision": "reject", "csrf": self.csrf(client)})
        self.assertEqual(self.paid, [])
        rejected = [r for r in self.audit.read_verified() if r["status"] == "rejected"]
        self.assertEqual(rejected[0]["approver"], "alice")

    def test_csrf_token_required(self):
        rid = self.pending()
        client = Client(self.base)
        self.login(client)
        status, _, _ = client.post("/decide", {"request_id": rid, "decision": "approve"})
        self.assertEqual(status, 403)
        status, _, _ = client.post("/decide", {"request_id": rid, "decision": "approve", "csrf": "forged"})
        self.assertEqual(status, 403)
        status, _, _ = client.post("/decide", {"request_id": rid, "decision": "approve",
                                               "csrf": self.csrf(client)}, headers={"Origin": "http://evil.example"})
        self.assertEqual(status, 403)
        self.assertEqual(self.paid, [])

    def test_foreign_host_header_refused(self):
        client = Client(self.base)
        status, _, _ = client.get("/login", headers={"Host": "evil.example"})
        self.assertEqual(status, 421)

    def test_logout_ends_session(self):
        client = Client(self.base)
        self.login(client)
        token = self.csrf(client)
        client.post("/logout", {"csrf": token})
        self.assertEqual(client.get("/")[2]["Location"], "/login")

    def test_disabled_approver_cannot_decide_with_existing_session(self):
        rid = self.pending()
        client = Client(self.base)
        self.login(client)
        token = self.csrf(client)
        self.registry.set_enabled("alice", False)
        client.post("/decide", {"request_id": rid, "decision": "approve", "csrf": token})
        self.assertEqual(self.paid, [])
        self.assertIn(rid, self.gateway.pending)

    def test_session_expires(self):
        now = [0.0]
        self.console._clock = lambda: now[0]
        client = Client(self.base)
        self.login(client)
        now[0] = 3601
        self.assertEqual(client.get("/")[0], 303)

    def test_audit_search_and_export(self):
        rid = self.pending("secret-argument")
        client = Client(self.base)
        self.login(client)
        client.post("/decide", {"request_id": rid, "decision": "approve", "csrf": self.csrf(client)})
        status, body, _ = client.get("/audit?approver=alice")
        self.assertEqual(status, 200)
        self.assertIn("Named approver approved", body)
        status, body, _ = client.get("/audit?status=blocked")
        self.assertIn("0 verified rows", body)
        status, body, headers = client.get("/export.json")
        rows = json.loads(body)
        self.assertEqual(rows, self.audit.read_verified())
        self.assertNotIn("secret-argument", body)
        self.assertIn("attachment", headers["Content-Disposition"])
        status, body, headers = client.get("/export.csv?approver=alice")
        parsed = list(csv.DictReader(io.StringIO(body)))
        self.assertEqual(len(parsed), 1)
        self.assertEqual(parsed[0]["approver"], "alice")

    def test_tampered_audit_is_not_exported(self):
        self.pending()
        path = self.audit.path
        path.write_text(path.read_text().replace("pending", "allowed", 1))
        client = Client(self.base)
        self.login(client)
        self.assertEqual(client.get("/export.json")[0], 500)

    def test_search_and_export_helpers(self):
        self.audit.append({"time": "2026-01-01T00:00:00", "tool": "a", "status": "allowed", "reason": "=cmd"})
        self.audit.append({"time": "2026-01-02T00:00:00", "tool": "b", "status": "blocked", "reason": "x"})
        self.assertEqual(len(search_audit(self.audit, text="BLOCK")), 1)
        self.assertEqual(len(search_audit(self.audit, since="2026-01-02")), 1)
        rows = list(csv.DictReader(io.StringIO(export_audit(self.audit.read_verified(), "csv"))))
        self.assertEqual(rows[0]["reason"], "'=cmd")
        with self.assertRaises(ValueError):
            export_audit([], "xml")


class SignedAdapterTests(AdapterCase):
    SECRET = "alice-secret-0123456789"

    def named_gateway(self):
        registry = ApproverRegistry()
        registry.add("alice", self.SECRET)
        base = self.gateway()
        return Gateway(list(base.policies.values()), dict(base._tools), self.audit, approvers=registry)

    def replies(self, tag):
        return iter([chat_call("draft_note", tag + "1", text="n"),
                     chat_call("publish_note", tag + "2", channel="demo"), chat_text("ok")])

    def test_adapter_named_approval(self):
        gateway = self.named_gateway()
        replies = self.replies("a")
        adapter = self.adapter(gateway, chat_completions_responses(lambda **_: next(replies)))
        result = adapter.run("go")
        self.assertEqual(result.status, "pending_approval")
        rid = result.request_id
        sig = gateway.sign_decision(rid, "alice", self.SECRET)
        with self.assertRaises(ValueError):
            adapter.resolve_approval(approved=True, approver="alice")
        result = adapter.resolve_approval(approved=True, approver="alice", signature=sig)
        self.assertEqual(result.status, "completed")
        self.assertEqual(self.published, ["demo"])
        self.assertIn("alice", [r.get("approver") for r in self.audit.read_verified()])

    def test_adapter_unattributed_decision_refused_when_named_required(self):
        gateway = self.named_gateway()
        replies = self.replies("b")
        adapter = self.adapter(gateway, chat_completions_responses(lambda **_: next(replies)))
        result = adapter.run("go")
        self.assertEqual(adapter.resolve_approval(approved=True).status, "stopped")
        self.assertEqual(self.published, [])
        self.assertIn(result.request_id, gateway.pending)

    def test_conversation_named_approval(self):
        from agentboss import Agent, Conversation
        gateway = self.named_gateway()
        replies = self.replies("c")
        conversation = Conversation(gateway)
        conversation.add_agent(Agent("gpt", "m", chat_completions_responses(lambda **_: next(replies)), tools=(
            GPTTool("draft_note", "Draft a note.", {"text": "string"}),
            GPTTool("publish_note", "Publish.", {"channel": "string"}))))
        result = conversation.ask("gpt", "go")
        self.assertEqual(result.status, "pending_approval")
        sig = gateway.sign_decision(result.request_id, "alice", self.SECRET)
        result = conversation.resolve_approval(approved=True, approver="alice", signature=sig)
        self.assertEqual(result.status, "completed")
        self.assertEqual(self.published, ["demo"])
