"""Mocked HTTP transport checks. These never contact OpenAI."""

from io import BytesIO
import json
import os
import unittest
from unittest.mock import Mock, patch
from urllib.request import ProxyHandler

from agentboss.openai_api import _NoRedirects, openai_responses_from_env


class OpenAITransportTests(unittest.TestCase):
    def test_credential_only_in_authorization_header_at_fixed_endpoint(self):
        with patch.dict(os.environ, {"OPENAI_API_KEY": "fixture-not-a-real-key",
                                     "OPENAI_BASE_URL": "https://untrusted.example"}, clear=True):
            with patch("agentboss.openai_api.build_opener") as build:
                opener = build.return_value
                opener.open.return_value = BytesIO(b'{"status":"completed","output":[]}')
                respond = openai_responses_from_env()
                self.assertEqual(respond(model="mock", store=False)["status"], "completed")
                proxy, redirect = build.call_args.args
                self.assertIsInstance(proxy, ProxyHandler)
                self.assertEqual(proxy.proxies, {})
                self.assertIsInstance(redirect, _NoRedirects)
                self.assertIsNone(redirect.redirect_request(None, None, 302, "", {}, "https://untrusted.example"))
                request = opener.open.call_args.args[0]
                self.assertEqual(request.full_url, "https://api.openai.com/v1/responses")
                self.assertEqual(request.get_method(), "POST")
                self.assertEqual(request.get_header("Authorization"), "Bearer fixture-not-a-real-key")
                self.assertEqual(json.loads(request.data), {"model": "mock", "store": False})

    def test_provider_exception_is_sanitized(self):
        with patch.dict(os.environ, {"OPENAI_API_KEY": "fixture-not-a-real-key"}, clear=True):
            opener = Mock()
            opener.open.side_effect = ValueError("sensitive-provider-response")
            with patch("agentboss.openai_api.build_opener", return_value=opener):
                with self.assertRaisesRegex(RuntimeError, "^OpenAI Responses request failed$") as raised:
                    openai_responses_from_env()(model="mock")
                self.assertIsNone(raised.exception.__context__)

    def test_missing_key_does_not_construct_transport(self):
        with patch.dict(os.environ, {}, clear=True):
            with patch("agentboss.openai_api.build_opener") as build:
                with self.assertRaisesRegex(RuntimeError, "Set OPENAI_API_KEY"):
                    openai_responses_from_env()
                build.assert_not_called()
