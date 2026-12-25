"""Optional live transport. Importing it performs no network or credential access."""

import json
import os
import socket
from urllib.error import HTTPError, URLError
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener


_ENDPOINT = "https://api.openai.com/v1/responses"
_MAX_RESPONSE_BYTES = 2 * 1024 * 1024

ERROR_CATEGORIES = (
    "timeout", "connection", "authentication", "permission", "not_found",
    "rate_limit", "redirect_blocked", "server_error", "http_error",
    "response_too_large", "invalid_response", "invalid_request", "unknown",
)


class TransportError(RuntimeError):
    """A transport failure with a safe category. The message never includes provider data.

    `category` is one of ERROR_CATEGORIES. `status` is the HTTP status code when
    the provider returned one, otherwise None. Response bodies and headers are
    never stored.
    """

    def __init__(self, message, category="unknown", status=None):
        super().__init__(message)
        self.category = category
        self.status = status


def classify_error(error):
    """Map an exception to (category, HTTP status or None) without reading any body."""
    if isinstance(error, HTTPError):
        code = error.code
        if code in (401,):
            category = "authentication"
        elif code in (403,):
            category = "permission"
        elif code == 404:
            category = "not_found"
        elif code == 429:
            category = "rate_limit"
        elif code in (301, 302, 303, 307, 308):
            category = "redirect_blocked"
        elif isinstance(code, int) and 500 <= code <= 599:
            category = "server_error"
        else:
            category = "http_error"
        return category, code if isinstance(code, int) else None
    if isinstance(error, (TimeoutError, socket.timeout)):
        return "timeout", None
    if isinstance(error, URLError):
        reason = error.reason
        if isinstance(reason, (TimeoutError, socket.timeout)):
            return "timeout", None
        return "connection", None
    if isinstance(error, ConnectionError):
        return "connection", None
    if isinstance(error, json.JSONDecodeError):
        return "invalid_response", None
    if isinstance(error, ValueError):
        return ("response_too_large" if error.args == ("Response too large",) else "invalid_response"), None
    if isinstance(error, TypeError):
        return "invalid_request", None
    return "unknown", None


class _NoRedirects(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def openai_responses_from_env():
    """Return a host-owned Responses transport using OPENAI_API_KEY."""
    key = os.environ.get("OPENAI_API_KEY", "").strip()
    if not key:
        raise RuntimeError("Set OPENAI_API_KEY in the trusted host environment")
    opener = build_opener(ProxyHandler({}), _NoRedirects())

    def respond(**payload):
        failure = None
        try:
            body = json.dumps(payload, allow_nan=False).encode("utf-8")
            request = Request(_ENDPOINT, data=body, method="POST", headers={
                "Authorization": "Bearer " + key,
                "Content-Type": "application/json",
            })
            with opener.open(request, timeout=30) as response:
                data = response.read(_MAX_RESPONSE_BYTES + 1)
            if len(data) > _MAX_RESPONSE_BYTES:
                raise ValueError("Response too large")
            result = json.loads(data)
            if not isinstance(result, dict):
                raise json.JSONDecodeError("Response is not an object", "", 0)
            return result
        except Exception as error:
            # Keep only the category; drop the exception so bodies, headers, or payloads cannot leak.
            failure = classify_error(error)
        # Do not chain HTTP errors or expose provider bodies, headers, or payloads.
        raise TransportError("OpenAI Responses request failed", *failure)

    return respond
