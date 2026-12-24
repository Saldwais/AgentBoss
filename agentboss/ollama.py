"""Translate Ollama's local chat API to the supervised Responses adapter protocol."""

import json
from urllib.request import ProxyHandler, Request, build_opener

from .gpt import _invalid_constant, _unique_object
from .openai_api import _MAX_RESPONSE_BYTES, _NoRedirects, TransportError, classify_error


def ollama_chat(*, port=11434):
    """Send native Ollama chat requests to this machine, without keys or proxies."""
    if type(port) is not int or not 1 <= port <= 65535:
        raise ValueError("Invalid Ollama port")
    endpoint = f"http://127.0.0.1:{port}/api/chat"
    opener = build_opener(ProxyHandler({}), _NoRedirects())

    def chat(**payload):
        try:
            body = json.dumps(payload, allow_nan=False).encode()
            request = Request(endpoint, data=body, headers={"Content-Type": "application/json"})
            with opener.open(request, timeout=120) as response:
                data = response.read(_MAX_RESPONSE_BYTES + 1)
            if len(data) > _MAX_RESPONSE_BYTES:
                raise ValueError("Response too large")
            return json.loads(data, object_pairs_hook=_unique_object, parse_constant=_invalid_constant)
        except Exception as error:
            # Keep only the category; drop the exception so response bodies cannot leak.
            failure = classify_error(error)
        raise TransportError("Local Ollama chat request failed", *failure)

    return chat


def ollama_responses(chat=None, *, port=11434):
    """Build a supervised transport. Inject a chat callable for offline tests."""
    if chat is None:
        chat = ollama_chat(port=port)

    def respond(*, model, input, instructions, max_output_tokens, tools=(), **_):
        messages = [{"role": "system", "content": instructions}]
        pending_names = {}
        for item in input:
            kind = item.get("type")
            if item.get("role") == "user":
                messages.append({"role": "user", "content": item["content"]})
            elif kind == "function_call":
                messages.append(item["_ollama_message"])
                pending_names[item["call_id"]] = item["name"]
            elif kind == "function_call_output":
                messages.append({"role": "tool", "tool_name": pending_names.pop(item["call_id"]),
                                 "content": item["output"]})

        payload = {
            "model": model, "messages": messages, "stream": False,
            "options": {"num_predict": max_output_tokens},
        }
        if tools:
            payload["tools"] = [{"type": "function", "function": {
                key: schema[key] for key in ("name", "description", "parameters")}}
                for schema in tools]
        reply = chat(**payload)
        if (not isinstance(reply, dict) or reply.get("done") is not True
                or reply.get("done_reason") == "length"):
            return {"status": "incomplete"}

        message = reply.get("message")
        if not isinstance(message, dict) or message.get("role") != "assistant":
            raise ValueError("Invalid Ollama assistant message")
        content = message.get("content", "")
        thinking = message.get("thinking", "")
        calls = message.get("tool_calls", [])
        if not isinstance(content, str) or not isinstance(thinking, str) or not isinstance(calls, list):
            raise ValueError("Invalid Ollama message fields")

        if calls:
            # Keep native thinking, text and the call together for same-model replay only.
            replay = {"role": "assistant", "content": content, "tool_calls": calls}
            if thinking:
                replay["thinking"] = thinking
            output = []
            for index, call in enumerate(calls):
                if not isinstance(call, dict) or not isinstance(call.get("function"), dict):
                    raise ValueError("Invalid Ollama tool call")
                function = call["function"]
                if not isinstance(function.get("arguments"), dict):
                    raise ValueError("Invalid Ollama tool arguments")
                output.append({
                    "type": "function_call", "name": function.get("name"),
                    "call_id": f"call_local_{len(input)}_{index}",
                    "arguments": json.dumps(function["arguments"], allow_nan=False),
                    "_ollama_message": replay,
                })
        elif content:
            output = [{"type": "message", "role": "assistant",
                       "content": [{"type": "output_text", "text": content}]}]
        else:
            output = []
        return {"status": "completed", "output": output}

    return respond
