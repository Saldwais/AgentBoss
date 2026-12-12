"""Optional live transport. Importing it performs no network or credential access."""

import json
import os
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener


_ENDPOINT = "https://api.openai.com/v1/responses"
_MAX_RESPONSE_BYTES = 2 * 1024 * 1024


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
            return json.loads(data)
        except Exception:
            pass
        # Do not chain HTTP errors or expose provider bodies, headers, or payloads.
        raise RuntimeError("OpenAI Responses request failed")

    return respond
