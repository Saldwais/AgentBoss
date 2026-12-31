"""Local approval inbox and audit dashboard for the trusted host.

Run it inside the trusted host process that owns the Gateway. It serves a small
web UI on 127.0.0.1 by default. Approvers sign in with their name and secret
from an ApproverRegistry; decisions are signed and recorded with the approver's
name. Agents must never be able to reach this server or its approver secrets.

    console = ApprovalConsole(gateway, registry, audit)
    console.serve_in_background()

The audit key is not needed: the console reads through Audit.read_verified().
"""

import csv
import hmac
import html
import io
import json
import secrets
import threading
import time
from datetime import datetime, timezone
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit

from .approvals import ApproverAuthError, ApproverRegistry
from .core import Blocked

FIELDS = ("time", "tool", "status", "reason", "severity", "approver", "level")


class AuditFilterError(ValueError):
    '''The requested audit search filters are invalid.'''


def _audit_time(value):
    if not isinstance(value, str) or not value:
        raise ValueError("expected an ISO date or timestamp")
    text = value[:-1] + "+00:00" if value.endswith(("Z", "z")) else value
    parsed = datetime.fromisoformat(text)
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def search_audit(audit, *, tool=None, status=None, approver=None, text=None, since=None, until=None):
    """Return verified audit rows matching every given filter.

    text is a case-insensitive substring of tool, status, reason, approver or severity.
    since and until are inclusive ISO dates or timestamps, compared chronologically.
    Timestamps without a timezone are interpreted as UTC.
    Raises ValueError if the log fails verification.
    """
    rows = audit.read_verified()
    try:
        lower = _audit_time(since) if since else None
        upper = _audit_time(until) if until else None
    except (ValueError, TypeError, OverflowError) as exc:
        raise AuditFilterError("since and until must be ISO 8601 dates or timestamps") from exc
    if lower is not None and upper is not None and lower > upper:
        raise AuditFilterError("since must not be later than until")
    out = []
    for row in rows:
        if tool and row.get("tool") != tool:
            continue
        if status and row.get("status") != status:
            continue
        if approver and row.get("approver") != approver:
            continue
        if lower is not None or upper is not None:
            try:
                recorded = _audit_time(row.get("time"))
            except (ValueError, TypeError, OverflowError):
                continue
            if lower is not None and recorded < lower:
                continue
            if upper is not None and recorded > upper:
                continue
        if text:
            hay = " ".join(str(row.get(k, "")) for k in ("tool", "status", "reason", "approver", "severity")).casefold()
            if text.casefold() not in hay:
                continue
        out.append(row)
    return out


def _flat(row):
    flat = {}
    for key, value in row.items():
        flat[key] = json.dumps(value, sort_keys=True) if isinstance(value, (dict, list)) else value
    return flat


def export_audit(rows, fmt="json"):
    """Serialize verified rows as JSON or CSV text."""
    if fmt == "json":
        return json.dumps(rows, indent=2, sort_keys=True)
    if fmt == "csv":
        flat = [_flat(r) for r in rows]
        columns = [c for c in FIELDS if any(c in f for f in flat)]
        for f in flat:
            columns += [k for k in f if k not in columns]
        buffer = io.StringIO()
        writer = csv.DictWriter(buffer, fieldnames=columns, extrasaction="ignore")
        writer.writeheader()
        for f in flat:
            # Neutralize spreadsheet formulas in exported text.
            writer.writerow({k: ("'" + v if isinstance(v, str) and v[:1] in "=+-@" else v) for k, v in f.items()})
        return buffer.getvalue()
    raise ValueError("fmt must be json or csv")


class ApprovalConsole:
    """Approval inbox, audit search and export over HTTP, for named approvers."""

    def __init__(self, gateway, registry, audit=None, *, session_ttl=3600, clock=time.monotonic):
        if not isinstance(registry, ApproverRegistry):
            raise ValueError("registry must be an ApproverRegistry")
        if getattr(gateway, "approvers", None) is not registry:
            raise ValueError("Create the gateway with approvers=registry so decisions are verified")
        self.gateway = gateway
        self.registry = registry
        self.audit = audit if audit is not None else gateway.audit
        self.session_ttl = session_ttl
        self._clock = clock
        self._sessions = {}
        self._failures = {}
        self._lock = threading.Lock()
        self._server = None
        self._thread = None

    # -- sessions ----------------------------------------------------------
    def _login(self, name, secret, client):
        now = self._clock()
        with self._lock:
            fails = [t for t in self._failures.get(client, []) if now - t < 300]
            self._failures[client] = fails
            if len(fails) >= 5:
                return None, "Too many failed sign-ins. Try again later."
        key = self.registry.authenticate(name, secret)
        if key is None:
            with self._lock:
                self._failures.setdefault(client, []).append(now)
            return None, "Sign-in failed."
        token = secrets.token_urlsafe(32)
        with self._lock:
            self._failures.pop(client, None)
            self._sessions[token] = {"name": name, "key": key, "csrf": secrets.token_urlsafe(24),
                                     "expires": now + self.session_ttl}
        return token, None

    def _session(self, token):
        if not token:
            return None
        with self._lock:
            session = self._sessions.get(token)
            if session is None:
                return None
            if self._clock() >= session["expires"]:
                del self._sessions[token]
                return None
            entry_ok = session["name"] in self.registry.names
            if not entry_ok:
                del self._sessions[token]
                return None
            return dict(session)

    def _logout(self, token):
        with self._lock:
            self._sessions.pop(token, None)

    def decide(self, session, request_id, decision):
        """Sign and apply a decision as the signed-in approver."""
        if decision not in ("approve", "reject"):
            raise ValueError("decision must be approve or reject")
        gateway = self.gateway
        signature = self.registry.sign_with_key(
            session["name"], session["key"], request_id, decision,
            gateway.approval_request(request_id).binding)
        if decision == "approve":
            return gateway.approve_signed(request_id, session["name"], signature)
        return gateway.reject_signed(request_id, session["name"], signature)

    # -- server ------------------------------------------------------------
    def make_server(self, host="127.0.0.1", port=8765):
        console = self

        class Handler(_Handler):
            pass

        Handler.console = console
        server = ThreadingHTTPServer((host, port), Handler)
        server.daemon_threads = True
        return server

    def serve_in_background(self, host="127.0.0.1", port=8765):
        """Start the server on a daemon thread. Returns the bound (host, port)."""
        self._server = self.make_server(host, port)
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)
        self._thread.start()
        return self._server.server_address

    def close(self):
        if self._server is not None:
            self._server.shutdown()
            self._server.server_close()
            self._server = None


_STYLE = ("body{font-family:system-ui,sans-serif;max-width:960px;margin:2em auto;padding:0 1em}"
          "table{border-collapse:collapse;width:100%}td,th{border:1px solid #ccc;padding:4px 6px;"
          "text-align:left;vertical-align:top;font-size:14px}pre{white-space:pre-wrap;margin:0}"
          ".err{color:#a00}.muted{color:#666}"
          ".edition{border:1px solid #c5ccd5;background:#f5f7fa;border-radius:6px;"
          "padding:10px 12px;font-size:14px}.edition a{color:#0645ad}")


# A static public documentation link only; it never receives console data.
_EDITION_PREVIEW = (
    "<aside class='edition' aria-label='AgentBoss editions'><strong>AgentBoss Basic</strong>"
    " &middot; Free, open-source developer preview<br>"
    "AgentBoss Pro+ &mdash; coming soon (planned paid edition). "
    "<a href='https://github.com/Saldwais/AgentBoss#agentboss-basic-vs-agentboss-pro' "
    "target='_blank' rel='noopener noreferrer'>Compare editions</a></aside>"
)


def _page(title, body):
    return ("<!doctype html><html><head><meta charset='utf-8'><title>" + html.escape(title)
            + "</title><style>" + _STYLE + "</style></head><body><h1>" + html.escape(title) + "</h1>"
            + _EDITION_PREVIEW + body + "</body></html>")


class _Handler(BaseHTTPRequestHandler):
    console = None
    server_version = "AgentBoss"
    sys_version = ""

    def log_message(self, format, *args):
        pass  # request lines can contain request IDs; do not log them

    # -- helpers -----------------------------------------------------------
    def _send(self, status, body, content_type="text/html; charset=utf-8", headers=()):
        data = body.encode("utf-8") if isinstance(body, str) else body
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Content-Security-Policy", "default-src 'none'; style-src 'unsafe-inline'; form-action 'self'; frame-ancestors 'none'")
        for key, value in headers:
            self.send_header(key, value)
        self.end_headers()
        self.wfile.write(data)

    def _token(self):
        cookie = SimpleCookie()
        try:
            cookie.load(self.headers.get("Cookie", ""))
        except Exception:
            return None
        item = cookie.get("agentboss_session")
        return item.value if item else None

    def _host_ok(self):
        host = (self.headers.get("Host") or "").rsplit(":", 1)[0].strip("[]")
        bound = self.server.server_address[0]
        return host in ("127.0.0.1", "localhost", "::1", bound)

    def _origin_ok(self):
        origin = self.headers.get("Origin")
        if origin is None:
            return True
        return urlsplit(origin).netloc == self.headers.get("Host")

    def _form(self):
        try:
            length = int(self.headers.get("Content-Length", "0"))
        except ValueError:
            return {}
        if length < 0 or length > 16384:
            return {}
        raw = self.rfile.read(length).decode("utf-8", "replace")
        return {k: v[0] for k, v in parse_qs(raw, keep_blank_values=True).items()}

    def _redirect(self, location, headers=()):
        self._send(303, "", headers=[("Location", location), *headers])

    # -- routes ------------------------------------------------------------
    def do_GET(self):
        if not self._host_ok():
            return self._send(421, "Misdirected request", "text/plain")
        url = urlsplit(self.path)
        query = {k: v[0] for k, v in parse_qs(url.query).items()}
        session = self.console._session(self._token())
        if url.path == "/health":
            return self._send(200, "ok", "text/plain")
        if url.path == "/login":
            return self._send(200, self._login_page())
        if session is None:
            return self._redirect("/login")
        if url.path == "/":
            return self._send(200, self._inbox(session, query.get("msg")))
        if url.path == "/audit":
            return self._audit(session, query, download=False)
        if url.path in ("/export.json", "/export.csv"):
            return self._audit(session, query, download=url.path.rsplit(".", 1)[1])
        return self._send(404, "Not found", "text/plain")

    def do_POST(self):
        if not self._host_ok():
            return self._send(421, "Misdirected request", "text/plain")
        if not self._origin_ok():
            return self._send(403, "Cross-origin request refused", "text/plain")
        path = urlsplit(self.path).path
        form = self._form()
        if path == "/login":
            token, error = self.console._login(form.get("name", ""), form.get("secret", ""), self.client_address[0])
            if token is None:
                return self._send(401, self._login_page(error))
            cookie = "agentboss_session=" + token + "; HttpOnly; SameSite=Strict; Path=/"
            return self._redirect("/", [("Set-Cookie", cookie)])
        session = self.console._session(self._token())
        if session is None:
            return self._redirect("/login")
        if not hmac.compare_digest(form.get("csrf", ""), session["csrf"]):
            return self._send(403, "Invalid form token", "text/plain")
        if path == "/logout":
            self.console._logout(self._token())
            return self._redirect("/login", [("Set-Cookie", "agentboss_session=; Max-Age=0; Path=/")])
        if path == "/decide":
            rid, decision = form.get("request_id", ""), form.get("decision", "")
            try:
                self.console.decide(session, rid, decision)
                msg = "Decision recorded: " + decision
            except KeyError:
                msg = "That request is no longer pending."
            except ApproverAuthError:
                msg = "Approver authentication failed."
            except Blocked as error:
                msg = "Not executed: " + str(error)
            except ValueError:
                msg = "Unknown decision."
            except Exception:
                msg = "The approved tool failed. Check the audit log."
            from urllib.parse import quote
            return self._redirect("/?msg=" + quote(msg))
        return self._send(404, "Not found", "text/plain")

    def _login_page(self, error=None):
        body = ""
        if error:
            body += "<p class='err'>" + html.escape(error) + "</p>"
        body += ("<form method='post' action='/login'><p><label>Approver name<br>"
                 "<input name='name' autocomplete='username'></label></p>"
                 "<p><label>Approver secret<br><input name='secret' type='password' "
                 "autocomplete='current-password'></label></p><button>Sign in</button></form>"
                 "<p class='muted'>Trusted approvers only.</p>")
        return _page("AgentBoss sign in", body)

    def _nav(self, session):
        csrf = html.escape(session["csrf"])
        return ("<p>Signed in as <b>" + html.escape(session["name"]) + "</b> | <a href='/'>Inbox</a> | "
                "<a href='/audit'>Audit log</a> | <form method='post' action='/logout' style='display:inline'>"
                "<input type='hidden' name='csrf' value='" + csrf + "'><button>Sign out</button></form></p>")

    def _inbox(self, session, msg):
        body = self._nav(session)
        if msg:
            body += "<p><b>" + html.escape(msg) + "</b></p>"
        gateway = self.console.gateway
        gateway.expire_pending()
        requests = gateway.list_approval_requests()
        if not requests:
            body += "<p>No pending approvals.</p>"
        csrf = html.escape(session["csrf"])
        for request in requests:
            body += "<h2>" + html.escape(request.tool) + "</h2><p class='muted'>Requested " + html.escape(request.created)
            if request.expires_in is not None:
                body += " | expires in " + html.escape(str(round(request.expires_in))) + " s"
            body += "</p><pre>" + html.escape(json.dumps(request.arguments, indent=2, default=repr)) + "</pre>"
            body += ("<form method='post' action='/decide'><input type='hidden' name='csrf' value='" + csrf + "'>"
                     "<input type='hidden' name='request_id' value='" + html.escape(request.request_id) + "'>"
                     "<button name='decision' value='approve'>Approve</button> "
                     "<button name='decision' value='reject'>Reject</button></form>")
        report = gateway.report()
        body += ("<h2>Gateway report</h2><p>Score " + str(report["score"]) + " | task " + str(report["task"])
                 + " | process " + str(report["process"]) + " | security " + str(report["security"]) + "</p>")
        return _page("AgentBoss approval inbox", body)

    def _audit(self, session, query, download):
        filters = {k: query.get(k) or None for k in ("tool", "status", "approver", "text", "since", "until")}
        try:
            rows = search_audit(self.console.audit, **filters)
        except AuditFilterError as exc:
            return self._send(400, str(exc), "text/plain")
        except (ValueError, KeyError, TypeError):
            return self._send(500, "Audit integrity failure: the log did not verify.", "text/plain")
        if download:
            fmt = download
            data = export_audit(rows, fmt)
            ctype = "application/json" if fmt == "json" else "text/csv; charset=utf-8"
            return self._send(200, data, ctype, [("Content-Disposition", "attachment; filename=agentboss-audit." + fmt)])
        from urllib.parse import urlencode
        keep = urlencode({k: v for k, v in filters.items() if v})
        body = self._nav(session) + "<form method='get' action='/audit'>"
        for name in ("tool", "status", "approver", "text"):
            body += ("<label>" + name + " <input name='" + name + "' value='" + html.escape(filters[name] or "")
                     + "'></label> ")
        for name, label in (("since", "Since"), ("until", "Until")):
            body += ("<label>" + label + " <input name='" + name + "' value='" + html.escape(filters[name] or "")
                     + "' placeholder='2026-01-02T12:00:00Z'></label> ")
        body += "<button>Search</button></form><p>" + str(len(rows)) + " verified rows. <a href='/export.json?" + html.escape(keep) + "'>Export JSON</a> | <a href='/export.csv?" + html.escape(keep) + "'>Export CSV</a></p>"
        body += "<table><tr><th>Time</th><th>Tool</th><th>Status</th><th>Reason</th><th>Severity</th><th>Approver</th></tr>"
        for row in rows[-500:]:
            body += "<tr>" + "".join("<td>" + html.escape(str(row.get(k, ""))) + "</td>"
                                     for k in ("time", "tool", "status", "reason", "severity", "approver")) + "</tr>"
        body += "</table>"
        if len(rows) > 500:
            body += "<p class='muted'>Showing the last 500 rows. Export for all.</p>"
        return self._send(200, _page("AgentBoss audit log", body))
