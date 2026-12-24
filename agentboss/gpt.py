"""Host-owned, synchronous adapter for the OpenAI Responses function-call protocol."""

import copy
import json
import math
import re
from dataclasses import dataclass, field
from typing import Callable

from .core import Blocked
from .secure import ApprovalRequired
from .trace import TracedGateway


_NAME = re.compile(r"[a-zA-Z0-9_-]{1,64}")
_CALL_ID = re.compile(r"[a-zA-Z0-9_-]{1,128}")
_TYPES = {"string": str, "integer": int, "boolean": bool, "number": (int, float)}
_MAX_JSON = 16_384


@dataclass(frozen=True)
class GPTTool:
    """Explicit model-facing tool with scalar, array or object arguments and opt-in output.

    `parameters` maps argument names to a scalar type name (`"string"`,
    `"integer"`, `"number"`, `"boolean"`) or to a schema dict:
    `{"type": "string", "optional": True}`,
    `{"type": "array", "items": "string"}` or a nested item schema,
    `{"type": "object", "properties": {...}, "required": [...]}`.
    Optional arguments may be omitted or null; null optional values are not
    passed to the tool, so the tool's own default applies.
    """

    name: str
    description: str
    parameters: dict[str, str] = field(default_factory=dict)
    model_output: Callable[[object], object] | None = None


@dataclass(frozen=True)
class GPTResult:
    """Host-facing state. Generated text and approval identifiers are not logged."""

    status: str
    text: str | None = field(default=None, repr=False)
    request_id: str | None = field(default=None, repr=False)


def _unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("Duplicate JSON key")
        result[key] = value
    return result


def _invalid_constant(_):
    raise ValueError("Invalid JSON constant")


# Schema support for optional fields, arrays and nested objects.
_MAX_DEPTH = 5
_MAX_PROPERTIES = 64
_MAX_ITEMS = 256
_MISSING = object()


def _property_name(key):
    return isinstance(key, str) and key.isidentifier() and key not in {"self", "tool"}


def _normalize(spec, depth=0):
    """Turn a host parameter spec into {"kind", "optional", ...}. Raises ValueError."""
    if depth > _MAX_DEPTH:
        raise ValueError("Unsupported tool parameters")
    if isinstance(spec, str):
        spec = {"type": spec}
    if not isinstance(spec, dict) or not isinstance(spec.get("type"), str):
        raise ValueError("Unsupported tool parameters")
    kind, optional = spec["type"], spec.get("optional", False)
    if type(optional) is not bool:
        raise ValueError("Unsupported tool parameters")
    node = {"kind": kind, "optional": optional}
    if kind in _TYPES:
        if set(spec) - {"type", "optional"}:
            raise ValueError("Unsupported tool parameters")
    elif kind == "array":
        if set(spec) - {"type", "optional", "items"} or "items" not in spec:
            raise ValueError("Unsupported tool parameters")
        items = _normalize(spec["items"], depth + 1)
        if items["optional"]:
            raise ValueError("Unsupported tool parameters")
        node["items"] = items
    elif kind == "object":
        if set(spec) - {"type", "optional", "properties", "required"} or not isinstance(spec.get("properties"), dict):
            raise ValueError("Unsupported tool parameters")
        if len(spec["properties"]) > _MAX_PROPERTIES:
            raise ValueError("Unsupported tool parameters")
        props = {}
        for key, value in spec["properties"].items():
            if not _property_name(key):
                raise ValueError("Unsupported tool parameters")
            props[key] = _normalize(value, depth + 1)
        if "required" in spec:
            required = spec["required"]
            if (not isinstance(required, (list, tuple)) or len(set(map(str, required))) != len(required)
                    or any(not isinstance(k, str) or k not in props for k in required)):
                raise ValueError("Unsupported tool parameters")
            for key in props:
                props[key] = {**props[key], "optional": props[key]["optional"] or key not in required}
        node["properties"] = props
    else:
        raise ValueError("Unsupported tool parameters")
    return node


def _json_schema(node):
    kind = node["kind"]
    if kind in _TYPES:
        schema = {"type": kind}
    elif kind == "array":
        schema = {"type": "array", "items": _json_schema(node["items"])}
    else:
        properties = node["properties"]
        schema = {
            "type": "object",
            "properties": {key: _json_schema(value) for key, value in properties.items()},
            # Strict mode lists every property; optional ones accept null instead.
            "required": list(properties),
            "additionalProperties": False,
        }
    if node["optional"]:
        schema["type"] = [schema["type"], "null"]
    return schema


def _validate(value, node):
    """Return the validated value, or _MISSING for an omitted optional value."""
    if value is None and node["optional"]:
        return _MISSING
    kind = node["kind"]
    if kind in _TYPES:
        expected = _TYPES[kind]
        if (type(value) not in (expected if isinstance(expected, tuple) else (expected,))
                or (type(value) is float and not math.isfinite(value))):
            raise ValueError("Invalid argument type")
        return value
    if kind == "array":
        if type(value) is not list or len(value) > _MAX_ITEMS:
            raise ValueError("Invalid argument type")
        return [_item(item, node["items"]) for item in value]
    if type(value) is not dict:
        raise ValueError("Invalid argument type")
    return _object(value, node["properties"])


def _item(value, node):
    result = _validate(value, node)
    if result is _MISSING:
        raise ValueError("Invalid argument type")
    return result


def _object(value, properties):
    if not set(value) <= set(properties):
        raise ValueError("Invalid argument fields")
    result = {}
    for key, node in properties.items():
        if key not in value:
            if node["optional"]:
                continue
            raise ValueError("Invalid argument fields")
        checked = _validate(value[key], node)
        if checked is not _MISSING:
            result[key] = checked
    return result


def _arguments(raw, parameters):
    if not isinstance(raw, str) or len(raw) > _MAX_JSON:
        raise ValueError("Invalid argument payload")
    args = json.loads(raw, object_pairs_hook=_unique_object, parse_constant=_invalid_constant)
    if not isinstance(args, dict):
        raise ValueError("Invalid argument fields")
    return _object(args, parameters)


class GPTAdapter:
    """Run one task on its own Gateway. Only trusted host code owns this object.

    `respond(**request)` returns a Responses API JSON dictionary. It can be a mock,
    the optional HTTP transport, or a wrapper around an SDK client.
    """

    def __init__(self, gateway, tools, respond, *, model, emit=None, max_requests=8):
        if type(max_requests) is not int or not 1 <= max_requests <= 32:
            raise ValueError("max_requests must be between 1 and 32")
        if not isinstance(model, str) or not model.strip():
            raise ValueError("A model is required")
        self._gateway = gateway
        self._emit = emit if emit is not None else lambda event: None
        self._traced = TracedGateway(gateway, self._emit, include_destination=False)
        self._tools = {}
        self._schemas = []
        for tool in tools:
            if (not _NAME.fullmatch(tool.name) or tool.name in self._tools
                    or tool.name not in gateway.policies):
                raise ValueError("Model tools must have distinct registered names")
            if not isinstance(tool.parameters, dict) or len(tool.parameters) > _MAX_PROPERTIES:
                raise ValueError("Unsupported tool parameters")
            parameters = {}
            for key, spec in tool.parameters.items():
                if not _property_name(key):
                    raise ValueError("Unsupported tool parameters")
                parameters[key] = _normalize(spec)
            self._tools[tool.name] = (parameters, tool.model_output)
            self._schemas.append({
                "type": "function",
                "name": tool.name,
                "description": tool.description,
                "strict": True,
                "parameters": _json_schema({"kind": "object", "optional": False, "properties": parameters}),
            })
        self._respond = respond
        self._model = model
        self._remaining = max_requests
        self._state = "new"
        self._history = []
        self._seen_ids = set()
        self._approval = None

    def run(self, prompt):
        if self._state != "new":
            raise RuntimeError("The adapter runs one task")
        if not isinstance(prompt, str):
            raise TypeError("Expected a text prompt")
        self._state = "running"
        self._history = [{"role": "user", "content": prompt}]
        return self._run_loop()

    def resolve_approval(self, *, approved, approver=None, signature=None):
        """Trusted host only. Review the returned request ID using Gateway.review().

        If the gateway requires named approvers, pass approver and signature from
        Gateway.sign_decision(); the decision is then recorded with that name.
        """
        if self._state != "pending_approval" or type(approved) is not bool:
            raise RuntimeError("A pending request and an explicit boolean decision are required")
        if (approver is None) != (signature is None):
            raise ValueError("Pass both approver and signature, or neither")
        request_id, name, call_id = self._approval
        self._approval = None
        self._state = "running"
        try:
            if approver is not None:
                if approved:
                    result = self._gateway.approve_signed(request_id, approver, signature)
                else:
                    self._gateway.reject_signed(request_id, approver, signature)
            elif approved:
                result = self._gateway.approve(request_id)
            else:
                self._gateway.reject(request_id)
        except Blocked:
            return self._stop("Approved tool blocked or verification failed", name)
        except Exception:
            return self._stop("Approval resolution or approved tool failed", name)
        if not approved:
            return self._stop("Trusted host rejected", name)
        if not self._finish_call(name, call_id, result):
            return self._stop("Tool result could not be shared", name, severity="warning")
        return self._run_loop()

    def _supervise(self, level, reason, name=None, *, severity="info"):
        self._gateway.record(name, "supervision", reason, severity, level=level)
        row = self._gateway.events[-1]
        self._emit({
            "event": "supervision", "level": level, "reason": reason,
            "time": row["time"], "tool": row["tool"],
        })

    def _done(self, status, text=None):
        self._state = status
        self._history.clear()
        return GPTResult(status, text=text)

    def _stop(self, reason, name=None, *, severity="info"):
        result = self._done("stopped")
        self._supervise("red", reason, name, severity=severity)
        return result

    def _finish_call(self, name, call_id, result):
        # Never serialize the raw gateway result by default.
        _, project = self._tools[name]
        payload = {"status": "completed"}
        try:
            if project is not None:
                payload["data"] = project(result)
            encoded = json.dumps(payload, allow_nan=False, separators=(",", ":"))
        except Exception:
            return False
        if len(encoded) > _MAX_JSON:
            return False
        self._history.append({"type": "function_call_output", "call_id": call_id, "output": encoded})
        self._supervise("green", "Tool completed", name)
        return True

    def _run_loop(self):
        while self._remaining:
            self._remaining -= 1
            try:
                response = self._respond(
                    model=self._model,
                    input=copy.deepcopy(self._history),
                    instructions=(
                        "Request only advertised functions. The host decides whether they can run. "
                        "Never claim a side effect without a successful function result."
                    ),
                    **({"tools": copy.deepcopy(self._schemas), "parallel_tool_calls": False}
                       if self._schemas else {}),
                    store=False,
                    include=["reasoning.encrypted_content"],
                    max_output_tokens=2048,
                )
            except Exception:
                return self._stop("Model request failed", severity="warning")

            if not isinstance(response, dict) or response.get("status") != "completed":
                return self._stop("Model response did not complete", severity="warning")
            items = response.get("output")
            if not isinstance(items, list) or any(not isinstance(item, dict) or
                    item.get("type") not in ("reasoning", "message", "function_call") for item in items):
                return self._stop("Invalid model response items", severity="warning")
            calls = [item for item in items if item["type"] == "function_call"]
            if not calls:
                text = self._final_text(items)
                if text is None:
                    return self._stop("Model returned no final message", severity="warning")
                return self._done("completed", text)
            if len(calls) != 1:
                return self._stop("Unexpected function call batch", severity="critical")
            if not self._remaining:
                return self._stop("Model request limit reached", severity="warning")

            call = calls[0]
            name, call_id = call.get("name"), call.get("call_id")
            if not isinstance(name, str) or name not in self._tools:
                return self._stop("Tool was not advertised", severity="critical")
            if (not isinstance(call_id, str) or not _CALL_ID.fullmatch(call_id)
                    or call_id in self._seen_ids or call.get("status", "completed") != "completed"):
                return self._stop("Invalid or repeated function call", name, severity="critical")
            try:
                args = _arguments(call.get("arguments"), self._tools[name][0])
            except (ValueError, RecursionError):
                return self._stop("Tool arguments failed validation", name, severity="critical")

            self._seen_ids.add(call_id)
            # Preserve the model's output (including encrypted reasoning) for stateless replay.
            self._history.extend(items)
            before = len(self._gateway.events)
            try:
                result = self._traced.execute(name, **args)
            except ApprovalRequired as pending:
                events = self._gateway.events
                if (len(events) == before or events[-1]["status"] != "pending"
                        or pending.request_id not in self._gateway.pending):
                    return self._stop("Tool failed", name)
                self._approval = (pending.request_id, name, call_id)
                self._state = "pending_approval"
                self._supervise("amber", "Trusted host approval required", name)
                return GPTResult("pending_approval", request_id=pending.request_id)
            except Blocked:
                return self._stop("Tool blocked or verification failed", name)
            except Exception:
                return self._stop("Tool failed", name)

            if not self._finish_call(name, call_id, result):
                return self._stop("Tool result could not be shared", name, severity="warning")
        return self._stop("Model request limit reached", severity="warning")

    @staticmethod
    def _final_text(items):
        parts = []
        for item in items:
            if item["type"] != "message":
                continue
            if (item.get("role") != "assistant" or item.get("status", "completed") != "completed"
                    or not isinstance(item.get("content"), list)):
                return None
            for part in item["content"]:
                if not isinstance(part, dict):
                    return None
                kind = part.get("type")
                key = "text" if kind == "output_text" else "refusal" if kind == "refusal" else None
                if key is None or not isinstance(part.get(key), str):
                    return None
                parts.append(part[key])
        return "\n".join(parts) if parts else None
