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
    """Explicit model-facing tool with required scalar arguments and opt-in output."""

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


def _arguments(raw, parameters):
    if not isinstance(raw, str) or len(raw) > _MAX_JSON:
        raise ValueError("Invalid argument payload")
    args = json.loads(raw, object_pairs_hook=_unique_object, parse_constant=_invalid_constant)
    if not isinstance(args, dict) or args.keys() != parameters.keys():
        raise ValueError("Invalid argument fields")
    for key, value in args.items():
        expected = _TYPES[parameters[key]]
        if (type(value) not in (expected if isinstance(expected, tuple) else (expected,))
                or (type(value) is float and not math.isfinite(value))):
            raise ValueError("Invalid argument type")
    return args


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
            parameters = dict(tool.parameters)
            if any(key in {"self", "tool"} or not key.isidentifier() or kind not in _TYPES
                   for key, kind in parameters.items()):
                raise ValueError("Unsupported tool parameters")
            self._tools[tool.name] = (parameters, tool.model_output)
            self._schemas.append({
                "type": "function",
                "name": tool.name,
                "description": tool.description,
                "strict": True,
                "parameters": {
                    "type": "object",
                    "properties": {key: {"type": kind} for key, kind in parameters.items()},
                    "required": list(parameters),
                    "additionalProperties": False,
                },
            })
        if not self._tools:
            raise ValueError("At least one model tool is required")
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

    def resolve_approval(self, *, approved):
        """Trusted host only. Review the returned request ID using Gateway.review()."""
        if self._state != "pending_approval" or type(approved) is not bool:
            raise RuntimeError("A pending request and an explicit boolean decision are required")
        request_id, name, call_id = self._approval
        self._approval = None
        self._state = "running"
        try:
            if approved:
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
                    tools=copy.deepcopy(self._schemas),
                    parallel_tool_calls=False,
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
