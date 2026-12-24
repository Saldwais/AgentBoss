"""Transport error categories and recorded-style OpenAI responses. No network."""

import io
import json
import os
from pathlib import Path
import socket
import tempfile
import unittest
from unittest.mock import Mock, patch
from urllib.error import HTTPError, URLError

from agentboss import Audit, Gateway, GPTAdapter, GPTTool, Policy
from agentboss.ollama import ollama_chat
from agentboss.openai_api import TransportError, openai_responses_from_env

FIXTURES = Path(__file__).parent / "fixtures" / "openai"


def http_error(code):
    return HTTPError("https://api.openai.com/v1/responses", code, "secret-reason",
                     {"x-request-id": "secret-header"}, io.BytesIO(b'{"error":"secret-body"}'))


class ErrorCategoryTests(unittest.TestCase):
    def openai_failure(self, error=None, body=None):
        with patch.dict(os.environ, {"OPENAI_API_KEY": "fixture-not-a-real-key"}, clear=True):
            opener = Mock()
            if error is not None:
                opener.open.side_effect = error
            else:
                opener.open.return_value = io.BytesIO(body)
            with patch("agentboss.openai_api.build_opener", return_value=opener):
                with self.assertRaises(TransportError) as raised:
                    openai_responses_from_env()(model="mock")
        exc = raised.exception
        self.assertEqual(str(exc), "OpenAI Responses request failed")
        self.assertIsNone(exc.__context__)
        self.assertNotIn("secret", repr(exc) + repr(exc.__dict__) + repr(exc.args))
        return exc

    def test_http_status_categories(self):
        for code, category in [(401, "authentication"), (403, "permission"), (404, "not_found"),
                               (429, "rate_limit"), (500, "server_error"), (503, "server_error"),
                               (302, "redirect_blocked"), (400, "http_error")]:
            with self.subTest(code=code):
                exc = self.openai_failure(http_error(code))
                self.assertEqual((exc.category, exc.status), (category, code))

    def test_network_categories(self):
        cases = [
            (socket.timeout("secret"), "timeout"),
            (URLError(socket.timeout("secret")), "timeout"),
            (URLError(ConnectionRefusedError("secret")), "connection"),
            (ConnectionResetError("secret"), "connection"),
            (ValueError("secret"), "invalid_response"),
        ]
        for error, category in cases:
            with self.subTest(category=category):
                exc = self.openai_failure(error)
                self.assertEqual((exc.category, exc.status), (category, None))

    def test_bad_bodies(self):
        self.assertEqual(self.openai_failure(body=b"secret not json").category, "invalid_response")
        self.assertEqual(self.openai_failure(body=b'["secret"]').category, "invalid_response")
        self.assertEqual(self.openai_failure(body=b"x" * (2 * 1024 * 1024 + 1)).category, "response_too_large")

    def test_category_is_runtime_error_for_existing_handlers(self):
        self.assertTrue(issubclass(TransportError, RuntimeError))

    def test_ollama_categories_keep_message(self):
        for error, category in [(URLError(ConnectionRefusedError("secret")), "connection"),
                                (http_error(404), "not_found")]:
            with self.subTest(category=category), patch("agentboss.ollama.build_opener") as factory:
                factory.return_value.open.side_effect = error
                with self.assertRaises(TransportError) as raised:
                    ollama_chat()(model="installed")
                self.assertEqual(str(raised.exception), "Local Ollama chat request failed")
                self.assertEqual(raised.exception.category, category)
                self.assertIsNone(raised.exception.__context__)
        with patch("agentboss.ollama.build_opener") as factory:
            factory.return_value.open.return_value = io.BytesIO(b'{"done":false,"done":true}')
            with self.assertRaises(TransportError) as raised:
                ollama_chat()(model="installed")
            self.assertEqual(raised.exception.category, "invalid_response")


class RecordedOpenAIResponseTests(unittest.TestCase):
    """Feed recorded-style Responses API JSON through the real transport parsing, offline."""

    def transport(self, names):
        bodies = [(FIXTURES / name).read_bytes() for name in names]
        opener = Mock()
        opener.open.side_effect = [io.BytesIO(b) for b in bodies]
        self.opener = opener
        with patch("agentboss.openai_api.build_opener", return_value=opener):
            return openai_responses_from_env()

    def adapter(self, names):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.audit = Audit(Path(tmp.name) / "audit.jsonl", b"mock-audit-key")
        self.notes, self.published = [], []

        def draft(text):
            self.notes.append(text)
            return {"internal": text}

        def publish(channel):
            self.published.append(channel)
            return True

        gateway = Gateway([
            Policy("draft_note"),
            Policy("publish_note", required=("draft_note",), approval=True,
                   checks=(lambda a: a["channel"] == "demo",)),
        ], {"draft_note": draft, "publish_note": publish}, self.audit)
        self.gateway = gateway
        return GPTAdapter(gateway, [
            GPTTool("draft_note", "Draft", {"text": "string"}),
            GPTTool("publish_note", "Publish", {"channel": "string"}),
        ], self.transport(names), model="recorded-model")

    def test_recorded_tool_calls_approval_and_final_message(self):
        with patch.dict(os.environ, {"OPENAI_API_KEY": "fixture-not-a-real-key"}, clear=True), \
                patch("agentboss.openai_api.build_opener") as build:
            adapter = self.adapter(["draft_call.json", "publish_call.json", "final_message.json"])
            result = adapter.run("Draft and publish")
            self.assertEqual(result.status, "pending_approval")
            self.assertEqual(self.notes, ["Demo note"])
            self.assertEqual(self.published, [])
            self.assertEqual(adapter.resolve_approval(approved=True).text, "Local demo note published.")
        self.assertEqual(self.published, ["demo"])
        sent = [json.loads(c.args[0].data) for c in self.opener.open.call_args_list]
        self.assertEqual(len(sent), 3)
        replay = sent[2]["input"]
        self.assertIn("encrypted_content", json.dumps(replay))
        self.assertEqual([i["type"] for i in replay if i.get("type") == "function_call_output"],
                         ["function_call_output", "function_call_output"])
        self.assertTrue(all(s["store"] is False for s in sent))

    def test_recorded_incomplete_response_stops(self):
        with patch.dict(os.environ, {"OPENAI_API_KEY": "fixture-not-a-real-key"}, clear=True), \
                patch("agentboss.openai_api.build_opener") as build:
            adapter = self.adapter(["incomplete.json"])
            self.assertEqual(adapter.run("Draft").status, "stopped")
        self.assertEqual(self.notes, [])
