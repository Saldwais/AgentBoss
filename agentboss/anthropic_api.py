"""Anthropic Messages API adapter for the supervised GPTAdapter.

anthropic_messages_responses() returns a respond(**request) callable that
GPTAdapter can use, like the adapters in agentboss.adapters. It translates the
Responses-style requests GPTAdapter makes into Anthropic Messages requests and
translates Claude replies back. It never executes tools; GPTAdapter still routes
every proposed call through the gateway, validates arguments locally, and keeps
approval with the trusted host.

anthropic_messages_from_env() is an optional live transport. Importing this
module performs no network or credential access.
"""

import json
import os
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener

from .openai_api import TransportError, _MAX_RESPONSE_BYTES, classify_error


_REPLAY = "_anthropic_content"
_TEXT = "_anthropic_text"
_ASSISTANT_BLOCKS = {"text", "tool_use", "thinking", "redacted_thinking"}


def _anthropic_tools(tools):
    converted = []
    for schema in tools:
        tool = {"name": schema.get("name"), "input_schema": schema.get("parameters", {"type": "object"})}
        if "description" in schema:
            tool["description"] = schema["description"]
        converted.append(tool)
    return converted


def _append(messages, role, blocks):
    """Append blocks, merging into the previous message when the role repeats.

    The Messages API expects user and assistant turns to alternate.
    """
    if messages and messages[-1]["role"] == role:
        previous = messages[-1]["content"]
        if isinstance(previous, str):
            previous = [{"type": "text", "text": previous}]
        messages[-1]["content"] = previous + blocks
    else:
        messages.append({"role": role, "content": blocks})


def anthropic_messages_responses(create):
    """Adapt an Anthropic Messages callable to GPTAdapter.

    create(**payload) receives model, max_tokens, system, messages, and
    optionally tools and tool_choice with disable_parallel_tool_use=True, and
    returns the parsed JSON response of POST /v1/messages. Use
    anthropic_messages_from_env() for the built-in HTTP transport, or wrap an
    SDK client.

    Assistant turns are replayed with the content blocks Claude returned,
    including thinking blocks, so tool results line up with their tool_use IDs.
    Tool results are sent as tool_result blocks in a user turn. Only a reply
    whose stop_reason is "tool_use" may propose a call, and only "end_turn" or
    "stop_sequence" finishes with text. "max_tokens", "pause_turn", "refusal",
    and unknown reasons are reported as not completed, so GPTAdapter stops.
    """
    if not callable(create):
        raise ValueError("create must be callable")

    def respond(*, model, input, instructions, max_output_tokens, tools=(), **_):
        messages = []
        replayed = set()
        for item in input:
            kind = item.get("type")
            if item.get("role") == "user" and kind in (None, "message"):
                content = item.get("content")
                if not isinstance(content, str):
                    return {"status": "incomplete"}
                _append(messages, "user", [{"type": "text", "text": content}])
            elif kind == "function_call":
                blocks = item.get(_REPLAY)
                if blocks is None:
                    try:
                        parsed = json.loads(item.get("arguments") or "{}")
                    except ValueError:
                        return {"status": "incomplete"}
                    blocks = [{"type": "tool_use", "id": item.get("call_id"),
                               "name": item.get("name"), "input": parsed}]
                marker = id(blocks)
                if marker not in replayed:
                    replayed.add(marker)
                    _append(messages, "assistant", list(blocks))
            elif kind == "message":
                _append(messages, "assistant", [{"type": "text", "text": item.get(_TEXT, "")}])
            elif kind == "function_call_output":
                _append(messages, "user", [{"type": "tool_result", "tool_use_id": item.get("call_id"),
                                            "content": item.get("output", "")}])
            # Reasoning items from other providers carry nothing Claude needs.
        payload = {"model": model, "max_tokens": max_output_tokens, "system": instructions,
                   "messages": messages}
        if tools:
            payload["tools"] = _anthropic_tools(tools)
            payload["tool_choice"] = {"type": "auto", "disable_parallel_tool_use": True}
        reply = create(**payload)
        return _translate(reply)

    return respond


def _translate(reply):
    incomplete = {"status": "incomplete"}
    if not isinstance(reply, dict) or reply.get("type", "message") != "message":
        return incomplete
    if reply.get("role", "assistant") != "assistant":
        return incomplete
    content = reply.get("content")
    if not isinstance(content, list):
        return incomplete
    stop = reply.get("stop_reason")
    calls, texts = [], []
    for block in content:
        if not isinstance(block, dict) or block.get("type") not in _ASSISTANT_BLOCKS:
            return incomplete
        if block["type"] == "tool_use":
            calls.append(block)
        elif block["type"] == "text":
            if not isinstance(block.get("text"), str):
                return incomplete
            texts.append(block["text"])
    if calls:
        if stop != "tool_use":
            return incomplete
        output = []
        for block in calls:
            arguments = block.get("input")
            if not isinstance(arguments, dict):
                return incomplete
            try:
                encoded = json.dumps(arguments, allow_nan=False)
            except (TypeError, ValueError):
                return incomplete
            output.append({"type": "function_call", "name": block.get("name"),
                           "call_id": block.get("id"), "arguments": encoded, _REPLAY: content})
        return {"status": "completed", "output": output}
    if stop == "refusal":
        text = "\n".join(texts)
        return {"status": "completed", "output": [{"type": "message", "role": "assistant", _TEXT: text,
                                                   "content": [{"type": "refusal", "refusal": text}]}]}
    if stop not in ("end_turn", "stop_sequence"):
        return incomplete
    text = "\n".join(texts)
    return {"status": "completed", "output": [{"type": "message", "role": "assistant", _TEXT: text,
                                               "content": [{"type": "output_text", "text": text}]}]}


class _NoRedirects(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def anthropic_messages_from_env(*, api_key_env="ANTHROPIC_API_KEY", anthropic_version="2023-06-01"):
    """Return a host-owned Messages transport using the key in api_key_env.

    The key is read only when the host calls this function. Requests go to
    https://api.anthropic.com/v1/messages with no redirects and no environment
    proxies. Failures raise TransportError with a safe category and never
    include provider bodies, headers, or payloads.
    """
    key = os.environ.get(api_key_env, "").strip()
    if not key:
        raise RuntimeError("Set " + api_key_env + " in the trusted host environment")
    opener = build_opener(ProxyHandler({}), _NoRedirects())
    endpoint = "https://api.anthropic.com/v1/messages"

    def create(**payload):
        failure = None
        try:
            body = json.dumps(payload, allow_nan=False).encode("utf-8")
            request = Request(endpoint, data=body, method="POST", headers={
                "x-api-key": key,
                "anthropic-version": anthropic_version,
                "Content-Type": "application/json",
            })
            with opener.open(request, timeout=60) as response:
                data = response.read(_MAX_RESPONSE_BYTES + 1)
            if len(data) > _MAX_RESPONSE_BYTES:
                raise ValueError("Response too large")
            result = json.loads(data)
            if not isinstance(result, dict):
                raise json.JSONDecodeError("Response is not an object", "", 0)
            return result
        except Exception as error:
            failure = classify_error(error)
        raise TransportError("Anthropic Messages request failed", *failure)

    return create
