"""MCP server that routes client tool calls through an AgentBoss gateway.

The server speaks the Model Context Protocol over newline-delimited JSON-RPC on
standard input and output, using only the standard library. It is meant to run
inside the trusted host process. An MCP client, such as a coding tool, can list
the tools the host declared and propose calls. Every call goes through
Gateway.execute(), so policy, prerequisites, approval, verification, and the
audit log apply.

The client cannot approve anything. There is no approval method, and a call
that needs approval returns a pending status without running. The trusted host
approves or rejects through the gateway, as usual, and the client collects the
outcome by repeating the same call. Unregistered or undeclared tools are denied.
"""

import copy
import json
import sys
import threading

from .core import Blocked
from .gpt import GPTTool, _NAME, _normalize, _json_schema, _object
from .secure import ApprovalRequired


PROTOCOL_VERSIONS = ("2025-06-18", "2025-03-26", "2024-11-05")
_MAX_LINE = 1024 * 1024
_MAX_TRACKED = 256

_INSTRUCTIONS = (
    "Tools are supervised by AgentBoss. A result with status pending_approval means the tool "
    "has not run and is waiting for a trusted human approver. Repeat the same call later to "
    "collect the outcome. You cannot approve requests yourself."
)


def _key(name, args):
    return name + "\n" + json.dumps(args, sort_keys=True, separators=(",", ":"), allow_nan=False)


def _text_result(payload, *, is_error):
    return {"content": [{"type": "text", "text": json.dumps(payload, sort_keys=True)}],
            "structuredContent": payload, "isError": is_error}


class _Outcome:
    __slots__ = ("tool", "key", "request_id", "state", "result")

    def __init__(self, tool, key, request_id):
        self.tool, self.key, self.request_id = tool, key, request_id
        self.state = "pending"
        self.result = None


class MCPServer:
    """Expose host-declared tools to MCP clients through a gateway.

    tools is a list of GPTTool declarations, the same ones GPTAdapter uses.
    Each must name a tool registered in the gateway. model_output, if set, is
    the only way tool results reach the client; otherwise the client sees only
    a completion status.

    Approval decisions are observed by wrapping the gateway's approve and reject
    methods on this gateway object and its root. Decide on that gateway object.
    If a request is resolved some other way, the client is told the outcome is
    unavailable and the tool is not run again.
    """

    def __init__(self, gateway, tools, *, name="agentboss", version="0.4.0a1"):
        self._gateway = gateway
        self._name = name
        self._version = version
        self._lock = threading.RLock()
        self._tools = {}
        self._schemas = []
        for tool in tools:
            if not isinstance(tool, GPTTool):
                raise ValueError("Tools must be GPTTool declarations")
            if (not _NAME.fullmatch(tool.name) or tool.name in self._tools
                    or tool.name not in gateway.policies):
                raise ValueError("MCP tools must have distinct registered names")
            if not isinstance(tool.parameters, dict):
                raise ValueError("Unsupported tool parameters")
            parameters = {key: _normalize(spec) for key, spec in tool.parameters.items()}
            self._tools[tool.name] = (parameters, tool.model_output)
            self._schemas.append({
                "name": tool.name,
                "description": tool.description,
                "inputSchema": _json_schema({"kind": "object", "optional": False, "properties": parameters}),
            })
        self._outcomes = []
        self._initialized = False
        self._install_observers()

    # -- observing trusted-host decisions ---------------------------------

    def _install_observers(self):
        targets = [self._gateway]
        root = getattr(self._gateway, "_root", self._gateway)
        if root is not self._gateway:
            targets.append(root)
        for target in targets:
            for method in ("approve", "reject", "approve_signed", "reject_signed"):
                original = getattr(target, method)
                if getattr(original, "_agentboss_mcp_observer", None) is self:
                    continue
                setattr(target, method, self._observe(original, method))

    def _observe(self, original, method):
        server = self

        def observed(rid, *args, **kwargs):
            try:
                result = original(rid, *args, **kwargs)
            except BaseException as error:
                server._decision_failed(rid, error)
                raise
            server._decision_done(rid, method.startswith("reject"), result)
            return result

        observed._agentboss_mcp_observer = self
        observed.__doc__ = original.__doc__
        return observed

    def _find(self, rid):
        for outcome in self._outcomes:
            if outcome.request_id == rid and outcome.state == "pending":
                return outcome
        return None

    def _decision_done(self, rid, rejected, result):
        with self._lock:
            outcome = self._find(rid)
            if outcome is None:
                return
            if rejected:
                outcome.state = "rejected"
            else:
                outcome.state = "completed"
                outcome.result = result

    def _decision_failed(self, rid, error):
        from .approvals import ApproverAuthError
        if isinstance(error, ApproverAuthError):
            return  # the request stays pending
        with self._lock:
            outcome = self._find(rid)
            if outcome is None:
                return
            if rid in self._gateway.pending:
                return
            outcome.state = "expired" if type(error).__name__ == "ApprovalExpired" else "failed"

    # -- tool calls ---------------------------------------------------------

    def _project(self, name, result):
        project = self._tools[name][1]
        payload = {"status": "completed"}
        if project is not None:
            try:
                payload["data"] = project(copy.deepcopy(result))
                json.dumps(payload, allow_nan=False)
            except Exception:
                return _text_result({"status": "completed", "note": "result withheld"}, is_error=False)
        return _text_result(payload, is_error=False)

    def _settle(self, outcome):
        """Mark a pending outcome whose request left the gateway without an observed decision."""
        if outcome.state == "pending" and outcome.request_id not in self._gateway.pending:
            outcome.state = "unavailable"

    def _deliver(self, outcome):
        self._outcomes.remove(outcome)
        state = outcome.state
        if state == "completed":
            return self._project(outcome.tool, outcome.result)
        messages = {
            "rejected": "The trusted approver rejected this call. It did not run.",
            "expired": "The approval request expired. The tool did not run.",
            "failed": "The approved call failed or did not pass verification.",
            "unavailable": "The approval request was resolved outside this server. Ask the operator for the outcome.",
        }
        return _text_result({"status": state, "message": messages[state]}, is_error=True)

    def call_tool(self, name, arguments):
        """Handle one tools/call. Returns an MCP tool result."""
        if not isinstance(name, str) or not isinstance(arguments, dict):
            return _text_result({"status": "invalid", "message": "Expected a tool name and an arguments object."},
                                is_error=True)
        if name not in self._tools:
            # Default deny, including tools registered in the gateway but not declared here.
            try:
                self._gateway.execute("[undeclared MCP tool]")
            except Exception:
                pass
            return _text_result({"status": "blocked", "message": "This tool is not available."}, is_error=True)
        parameters, _ = self._tools[name]
        try:
            args = _object(copy.deepcopy(arguments), parameters)
            key = _key(name, args)
        except (ValueError, TypeError):
            self._gateway.record(name, "blocked", "Argument validation failed", "warning")
            return _text_result({"status": "invalid", "message": "Arguments did not match the tool schema."},
                                is_error=True)
        with self._lock:
            for outcome in self._outcomes:
                if outcome.tool == name and outcome.key == key:
                    self._settle(outcome)
                    if outcome.state == "pending":
                        return _text_result({"status": "pending_approval",
                                             "message": "Waiting for a trusted approver. The tool has not run."},
                                            is_error=True)
                    return self._deliver(outcome)
            try:
                result = self._gateway.execute(name, **args)
            except ApprovalRequired as pending:
                if len(self._outcomes) >= _MAX_TRACKED:
                    self._outcomes = [o for o in self._outcomes if o.state == "pending"][-_MAX_TRACKED:]
                self._outcomes.append(_Outcome(name, key, pending.request_id))
                return _text_result({"status": "pending_approval",
                                     "message": "Waiting for a trusted approver. The tool has not run."},
                                    is_error=True)
            except Blocked:
                return _text_result({"status": "blocked", "message": "Blocked by policy."}, is_error=True)
            except Exception:
                return _text_result({"status": "failed", "message": "The tool failed."}, is_error=True)
        return self._project(name, result)

    def pending_calls(self):
        """Trusted host only. Request IDs of MCP calls still waiting for approval."""
        with self._lock:
            return [o.request_id for o in self._outcomes
                    if o.state == "pending" and o.request_id in self._gateway.pending]

    # -- JSON-RPC -----------------------------------------------------------

    @staticmethod
    def _error(mid, code, message):
        return {"jsonrpc": "2.0", "id": mid, "error": {"code": code, "message": message}}

    def handle_message(self, message):
        """Handle one parsed JSON-RPC message. Returns a response dict, or None for notifications."""
        if isinstance(message, list):
            return self._error(None, -32600, "Batches are not supported")
        if not isinstance(message, dict) or message.get("jsonrpc") != "2.0" or not isinstance(message.get("method"), str):
            if isinstance(message, dict) and "method" not in message and ("result" in message or "error" in message):
                return None
            return self._error(None, -32600, "Invalid request")
        method = message["method"]
        has_id = "id" in message and message["id"] is not None
        mid = message.get("id")
        if has_id and not isinstance(mid, (str, int)):
            return self._error(None, -32600, "Invalid request id")
        params = message.get("params", {})
        if not has_id:
            return None
        if params is None:
            params = {}
        if not isinstance(params, dict):
            return self._error(mid, -32602, "Invalid params")
        if method == "initialize":
            requested = params.get("protocolVersion")
            version = requested if requested in PROTOCOL_VERSIONS else PROTOCOL_VERSIONS[0]
            self._initialized = True
            return {"jsonrpc": "2.0", "id": mid, "result": {
                "protocolVersion": version,
                "capabilities": {"tools": {"listChanged": False}},
                "serverInfo": {"name": self._name, "version": self._version},
                "instructions": _INSTRUCTIONS,
            }}
        if method == "ping":
            return {"jsonrpc": "2.0", "id": mid, "result": {}}
        if not self._initialized:
            return self._error(mid, -32002, "Server not initialized")
        if method == "tools/list":
            return {"jsonrpc": "2.0", "id": mid, "result": {"tools": copy.deepcopy(self._schemas)}}
        if method == "tools/call":
            if "name" not in params:
                return self._error(mid, -32602, "Missing tool name")
            arguments = params.get("arguments", {})
            if arguments is None:
                arguments = {}
            return {"jsonrpc": "2.0", "id": mid, "result": self.call_tool(params.get("name"), arguments)}
        # Approval, rejection, and every other method are unavailable to clients.
        return self._error(mid, -32601, "Method not found")

    def handle_line(self, line):
        """Parse one line and return the response line, or None."""
        try:
            message = json.loads(line)
        except ValueError:
            return json.dumps(self._error(None, -32700, "Parse error"))
        response = self.handle_message(message)
        return None if response is None else json.dumps(response)

    def serve_stdio(self, stdin=None, stdout=None):
        """Serve newline-delimited JSON-RPC until end of input. stdout carries only protocol messages."""
        stdin = sys.stdin.buffer if stdin is None else stdin
        stdout = sys.stdout.buffer if stdout is None else stdout
        while True:
            line = stdin.readline(_MAX_LINE + 1)
            if not line:
                return
            if len(line) > _MAX_LINE:
                while line and not line.endswith(b"\n"):
                    line = stdin.readline(_MAX_LINE + 1)
                response = json.dumps(self._error(None, -32600, "Message too large"))
            else:
                text = line.decode("utf-8", errors="replace").strip()
                if not text:
                    continue
                response = self.handle_line(text)
            if response is not None:
                stdout.write(response.encode("utf-8") + b"\n")
                stdout.flush()
