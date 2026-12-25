"""Named approvers, signed decisions, and delivery of pending approval requests.

Each approver has a secret. The registry keeps a signing key derived from it
(PBKDF2) in trusted host memory, never the secret itself. A decision signature
is an HMAC over the approver name, request ID, decision, and a binding digest of
the tool, arguments and creation time. This authenticates whoever knows the
approver's secret. Because the trusted host holds the derived keys, it protects
against callers that do not know a secret; it is not a defense against a
compromised host, and it does not prove a human was present.
"""

import hashlib
import hmac
import json
import queue
import re
import secrets
import threading
from dataclasses import dataclass, field
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener

from .core import Blocked

_NAME = re.compile(r"[A-Za-z0-9_.@-]{1,64}")
_ITERATIONS = 200_000


class ApproverAuthError(Blocked):
    """An approval or rejection was not authenticated as a named approver."""


@dataclass(frozen=True)
class ApprovalRequest:
    """Trusted-host view of one pending request. Contains the pending arguments."""

    request_id: str = field(repr=False)
    tool: str
    arguments: dict = field(repr=False)
    created: str
    expires_in: object
    binding: str = field(repr=False)

    def to_dict(self, *, include_arguments=True):
        data = {"request_id": self.request_id, "tool": self.tool, "created": self.created,
                "expires_in": self.expires_in}
        if include_arguments:
            data["arguments"] = self.arguments
        return data


def _canonical(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False, default=repr).encode()


def request_binding(tool, args, created):
    """Digest tying a decision to the exact tool, arguments and creation time."""
    return hashlib.sha256(b"agentboss-request-v1\n" + _canonical(
        {"tool": tool, "arguments": args, "created": created})).hexdigest()


def _derive(secret, salt):
    if isinstance(secret, str):
        secret = secret.encode("utf-8")
    if not isinstance(secret, bytes) or len(secret) < 16:
        raise ValueError("Approver secret must be at least 16 bytes or characters")
    return hashlib.pbkdf2_hmac("sha256", secret, salt, _ITERATIONS)


def decision_signature(signing_key, approver, request_id, decision, binding):
    message = _canonical({"approver": approver, "request_id": request_id,
                          "decision": decision, "binding": binding})
    return hmac.new(signing_key, b"agentboss-approval-v1\n" + message, hashlib.sha256).hexdigest()


class ApproverRegistry:
    """Named approvers. Keep this object, and approver secrets, away from agents."""

    def __init__(self):
        self._approvers = {}
        self._lock = threading.Lock()

    @property
    def names(self):
        return tuple(sorted(self._approvers))

    def add(self, name, secret):
        """Register an approver with a secret of at least 16 bytes or characters."""
        if not isinstance(name, str) or not _NAME.fullmatch(name):
            raise ValueError("Approver name must be 1-64 letters, digits, or _.@-")
        salt = secrets.token_bytes(16)
        key = _derive(secret, salt)
        with self._lock:
            if name in self._approvers:
                raise ValueError("Approver already registered")
            self._approvers[name] = {"salt": salt, "key": key, "enabled": True}

    def remove(self, name):
        with self._lock:
            self._approvers.pop(name, None)

    def set_enabled(self, name, enabled):
        """Disable an approver without forgetting them, for example when they leave."""
        with self._lock:
            self._approvers[name]["enabled"] = bool(enabled)

    def authenticate(self, name, secret):
        """Return the signing key if the name and secret match an enabled approver, else None."""
        entry = self._approvers.get(name) if isinstance(name, str) else None
        if entry is None:
            _derive(b"x" * 16, b"0" * 16)  # similar work for unknown names
            return None
        try:
            key = _derive(secret, entry["salt"])
        except (ValueError, TypeError):
            return None
        if not entry["enabled"] or not hmac.compare_digest(key, entry["key"]):
            return None
        return key

    def sign(self, approver, secret, request_id, decision, binding):
        """Approver side: sign a decision using the approver's secret."""
        key = self.authenticate(approver, secret)
        if key is None:
            raise ApproverAuthError("Approver authentication failed")
        return decision_signature(key, approver, request_id, decision, binding)

    def sign_with_key(self, approver, signing_key, request_id, decision, binding):
        """Sign with a key returned by authenticate(), for a logged-in session."""
        return decision_signature(signing_key, approver, request_id, decision, binding)

    def verify(self, approver, request_id, decision, binding, signature):
        entry = self._approvers.get(approver) if isinstance(approver, str) else None
        if entry is None or not entry["enabled"] or not isinstance(signature, str):
            return False
        expected = decision_signature(entry["key"], approver, request_id, decision, binding)
        return hmac.compare_digest(expected, signature)


class CallbackNotifier:
    """Deliver each pending request to a host function, for example one that posts to Slack.

    By default only the request ID, tool, creation time and expiry are passed.
    Set include_arguments=True only if the destination may see the arguments.
    """

    def __init__(self, callback, *, include_arguments=False):
        if not callable(callback):
            raise ValueError("callback must be callable")
        self._callback = callback
        self._include_arguments = bool(include_arguments)

    def __call__(self, request):
        self._callback(request.to_dict(include_arguments=self._include_arguments))


class _NoRedirects(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


class WebhookNotifier:
    """POST pending approval requests as JSON to an HTTPS webhook.

    Works with any endpoint that accepts a JSON POST, such as a Slack incoming
    webhook or an email-sending service. The body is
    {"type": "agentboss.approval_requested", "request": {...}} plus a "text"
    summary for chat services. If signing_secret is given, the header
    X-AgentBoss-Signature holds "sha256=" plus the hex HMAC-SHA256 of the body.
    Arguments are excluded unless include_arguments=True. Plain HTTP is refused
    unless allow_insecure_localhost=True and the host is a loopback address.
    Redirects and environment proxies are not used. A failed delivery raises,
    and the gateway records approval_notify_failed while the request stays pending.
    """

    def __init__(self, url, *, signing_secret=None, include_arguments=False, timeout=5,
                 allow_insecure_localhost=False, opener=None):
        parts = urlsplit(url)
        loopback = parts.hostname in ("127.0.0.1", "::1", "localhost")
        if parts.scheme != "https" and not (parts.scheme == "http" and loopback and allow_insecure_localhost):
            raise ValueError("Webhook URL must use https")
        if not parts.hostname or parts.username or parts.password:
            raise ValueError("Webhook URL must have a host and no credentials")
        if signing_secret is not None and (not isinstance(signing_secret, bytes) or len(signing_secret) < 16):
            raise ValueError("signing_secret must be at least 16 bytes")
        self._url = url
        self._secret = signing_secret
        self._include_arguments = bool(include_arguments)
        self._timeout = timeout
        self._opener = opener if opener is not None else build_opener(ProxyHandler({}), _NoRedirects())

    def __call__(self, request):
        summary = "AgentBoss approval requested for tool " + request.tool
        body = json.dumps({"type": "agentboss.approval_requested", "text": summary,
                           "request": request.to_dict(include_arguments=self._include_arguments)},
                          sort_keys=True, allow_nan=False, default=repr).encode()
        headers = {"Content-Type": "application/json"}
        if self._secret is not None:
            headers["X-AgentBoss-Signature"] = "sha256=" + hmac.new(self._secret, body, hashlib.sha256).hexdigest()
        with self._opener.open(Request(self._url, data=body, method="POST", headers=headers),
                               timeout=self._timeout) as response:
            status = getattr(response, "status", 200)
            response.read(65536)
        if not 200 <= status < 300:
            raise RuntimeError("Webhook delivery failed")


class BackgroundNotifier:
    """Run another notifier on a worker thread so a slow destination does not block the agent.

    Failures are counted in failed and reported to on_error if given. Pending
    deliveries are dropped if the process exits. close() waits for the queue.
    """

    def __init__(self, notifier, *, on_error=None, max_queue=1000):
        self._notifier = notifier
        self._on_error = on_error
        self._queue = queue.Queue(maxsize=max_queue)
        self.failed = 0
        self.delivered = 0
        self._thread = threading.Thread(target=self._work, daemon=True, name="agentboss-notifier")
        self._thread.start()

    def __call__(self, request):
        self._queue.put_nowait(request)

    def _work(self):
        while True:
            request = self._queue.get()
            try:
                if request is None:
                    return
                try:
                    self._notifier(request)
                    self.delivered += 1
                except Exception as error:
                    self.failed += 1
                    if self._on_error is not None:
                        try:
                            self._on_error(error)
                        except Exception:
                            pass
            finally:
                self._queue.task_done()

    def close(self, timeout=10):
        self._queue.join()
        self._queue.put(None)
        self._thread.join(timeout)
