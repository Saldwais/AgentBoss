"""Scripted by default. --live calls GPT, but both tools remain local simulations."""

import argparse
import json
import os
from pathlib import Path
import secrets
import tempfile

from agentboss import Audit, Gateway, GPTAdapter, GPTTool, Policy
from agentboss.openai_api import openai_responses_from_env


def function_call(name, call_id, **arguments):
    return {"status": "completed", "output": [{
        "type": "function_call", "name": name, "call_id": call_id,
        "arguments": json.dumps(arguments),
    }]}


def scripted_responses():
    replies = iter([
        function_call("draft_note", "call_draft", text="Demo note"),
        function_call("publish_note", "call_publish", channel="demo"),
        {"status": "completed", "output": [{
            "type": "message", "role": "assistant",
            "content": [{"type": "output_text", "text": "Local demo note published."}],
        }]},
    ])
    return lambda **_: next(replies)


def emit(event):
    if event["event"] == "supervision":
        print(f'{event["level"]:5}  {event["tool"]}  {event["reason"]}')


def run_demo(directory, respond, model, *, live=False, filename="audit.jsonl"):
    notes = []
    published = []
    audit = Audit(Path(directory) / filename, secrets.token_bytes(32))

    def draft(text):
        notes.append(text)
        return {"internal_draft": text}

    def publish(channel):
        published.append(channel)
        return True

    gateway = Gateway([
        Policy("draft_note", checks=(lambda a: 0 < len(a["text"]) <= 120,)),
        Policy("publish_note", required=("draft_note",), approval=True,
               checks=(lambda a: a["channel"] == "demo",), verify=lambda a, r: r is True),
    ], {"draft_note": draft, "publish_note": publish}, audit,
        goal_check=lambda: published == ["demo"])
    adapter = GPTAdapter(gateway, [
        GPTTool("draft_note", "Draft one short synthetic note.", {"text": "string"}),
        GPTTool("publish_note", "Publish the drafted note to the local demo channel.",
                {"channel": "string"}),
    ], respond, model=model, emit=emit)

    result = adapter.run("Draft a note with the exact text Demo note, then publish it to demo.")
    while result.status == "pending_approval":
        if live:
            # The local operator makes this decision. No model output is evaluated as approval.
            print("Trusted host review:", json.dumps(gateway.review(result.request_id)))
            choice = input("Approve this simulated publish? [y/N] ").strip().lower()
            approved = choice == "y"
        else:
            print("Trusted host review: scripted approval of the synthetic publish")
            gateway.review(result.request_id)
            approved = True
        result = adapter.resolve_approval(approved=approved)

    rows = audit.read_verified()
    print(f"Adapter: {result.status} | verified audit rows: {len(rows)} "
          f"| local publish verified: {gateway.report()['goal_verified']}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--live", action="store_true", help="Make real OpenAI Responses requests.")
    opts = parser.parse_args()
    with tempfile.TemporaryDirectory() as directory:
        if opts.live:
            model = os.environ.get("OPENAI_MODEL", "").strip()
            if not model:
                parser.error("set OPENAI_MODEL to a tool-capable model available to your project")
            try:
                respond = openai_responses_from_env()
            except RuntimeError as error:
                parser.error(str(error))
            print("LIVE MODEL REQUESTS | local tools are simulated")
            run_demo(directory, respond, model, live=True)
        else:
            print("SIMULATED MODEL AND TOOLS | no API requests")
            run_demo(directory, scripted_responses(), "mock")
            print("\nSIMULATED POLICY BLOCK")
            run_demo(directory, lambda **_: function_call("publish_note", "call_early",
                                                          channel="demo"), "mock",
                     filename="blocked.jsonl")


if __name__ == "__main__":
    main()
