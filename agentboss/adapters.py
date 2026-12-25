"""Offline-testable adapters that let other model APIs use the supervised GPTAdapter.

Both helpers return a respond(**request) callable that GPTAdapter can use. They
translate between the Responses-style requests GPTAdapter makes and another
format. They never execute tools; GPTAdapter still routes every proposed call
through the gateway.
"""

import json

from .gpt import _invalid_constant, _unique_object


def _chat_tools(tools):
    return [{"type": "function", "function": {
        key: schema[key] for key in ("name", "description", "parameters") if key in schema}}
        for schema in tools]


def chat_completions_responses(complete):
    """Adapt an OpenAI-compatible Chat Completions callable to GPTAdapter.

    complete(**payload) receives model, messages, max_completion_tokens, and
    optionally tools and parallel_tool_calls=False, and returns the parsed JSON
    response of POST /v1/chat/completions. Use chat_completions_from_env() for
    the built-in HTTP transport, or wrap any client or local server.

    Assistant turns that called tools are replayed with the tool_calls the
    provider returned. Tool results are sent as role "tool" messages. A reply
    whose finish_reason is "length" or "content_filter", or that is otherwise not
    "stop" or "tool_calls", is reported as not completed, so GPTAdapter stops.
    """
    if not callable(complete):
        raise ValueError("complete must be callable")

    def respond(*, model, input, instructions, max_output_tokens, tools=(), **_):
        messages = [{"role": "system", "content": instructions}]
        replayed = set()
        for item in input:
            kind = item.get("type")
            if item.get("role") == "user":
                messages.append({"role": "user", "content": item["content"]})
            elif kind == "function_call":
                marker = id(item.get("_chat_message"))
                if marker not in replayed:
                    replayed.add(marker)
                    messages.append(item["_chat_message"])
            elif kind == "message":
                messages.append({"role": "assistant", "content": item.get("_chat_content", "")})
            elif kind == "function_call_output":
                messages.append({"role": "tool", "tool_call_id": item["call_id"], "content": item["output"]})
        payload = {"model": model, "messages": messages, "max_completion_tokens": max_output_tokens}
        if tools:
            payload["tools"] = _chat_tools(tools)
            payload["parallel_tool_calls"] = False
        reply = complete(**payload)
        if not isinstance(reply, dict):
            return {"status": "incomplete"}
        choices = reply.get("choices")
        if not isinstance(choices, list) or len(choices) != 1 or not isinstance(choices[0], dict):
            return {"status": "incomplete"}
        choice = choices[0]
        message = choice.get("message")
        if not isinstance(message, dict) or message.get("role") != "assistant":
            return {"status": "incomplete"}
        finish = choice.get("finish_reason")
        calls = message.get("tool_calls") or []
        if not isinstance(calls, list):
            return {"status": "incomplete"}
        if calls:
            if finish != "tool_calls":
                return {"status": "incomplete"}
            output = []
            replay = {"role": "assistant", "content": message.get("content"), "tool_calls": calls}
            for call in calls:
                if (not isinstance(call, dict) or call.get("type", "function") != "function"
                        or not isinstance(call.get("function"), dict)):
                    return {"status": "incomplete"}
                output.append({"type": "function_call", "name": call["function"].get("name"),
                               "call_id": call.get("id"),
                               "arguments": call["function"].get("arguments"),
                               "_chat_message": replay})
            return {"status": "completed", "output": output}
        if finish != "stop":
            return {"status": "incomplete"}
        content = message.get("content")
        refusal = message.get("refusal")
        if isinstance(refusal, str) and refusal:
            part = {"type": "refusal", "refusal": refusal}
        elif isinstance(content, str):
            part = {"type": "output_text", "text": content}
        else:
            return {"status": "incomplete"}
        return {"status": "completed", "output": [{
            "type": "message", "role": "assistant", "content": [part], "_chat_content": content or ""}]}

    return respond


def callable_responses(propose):
    """Adapt a plain Python function, such as a rule-based or local planner, to GPTAdapter.

    propose(context) is called with a dict:
      {"instructions": str, "messages": [{"role": "user"|"assistant"|"tool", "content": str,
        optional "name", "call_id"}], "tools": [names]}
    It returns one of:
      {"tool": name, "arguments": {...}}   propose one tool call
      {"text": "..."}                      finish with a final answer
    Anything else stops the run. Call IDs are generated by the adapter.
    """
    if not callable(propose):
        raise ValueError("propose must be callable")
    counter = {"n": 0}

    def respond(*, model, input, instructions, max_output_tokens, tools=(), **_):
        messages = []
        names = {}
        for item in input:
            kind = item.get("type")
            if item.get("role") == "user":
                messages.append({"role": "user", "content": item["content"]})
            elif kind == "function_call":
                names[item["call_id"]] = item["name"]
                messages.append({"role": "assistant", "name": item["name"], "call_id": item["call_id"],
                                 "content": item["arguments"]})
            elif kind == "message":
                messages.append({"role": "assistant", "content": item.get("_text", "")})
            elif kind == "function_call_output":
                messages.append({"role": "tool", "name": names.get(item["call_id"]),
                                 "call_id": item["call_id"], "content": item["output"]})
        proposal = propose({"instructions": instructions, "messages": messages,
                            "tools": [schema.get("name") for schema in tools]})
        if not isinstance(proposal, dict):
            return {"status": "incomplete"}
        if set(proposal) == {"tool", "arguments"} and isinstance(proposal["arguments"], dict):
            counter["n"] += 1
            return {"status": "completed", "output": [{
                "type": "function_call", "name": proposal["tool"],
                "call_id": "call_fn_" + str(counter["n"]),
                "arguments": json.dumps(proposal["arguments"], allow_nan=False)}]}
        if set(proposal) == {"text"} and isinstance(proposal["text"], str):
            return {"status": "completed", "output": [{
                "type": "message", "role": "assistant", "_text": proposal["text"],
                "content": [{"type": "output_text", "text": proposal["text"]}]}]}
        return {"status": "incomplete"}

    return respond


def parse_json_object(data):
    return json.loads(data, object_pairs_hook=_unique_object, parse_constant=_invalid_constant)
