"""Run a shared AgentBoss conversation with simulated or configured model providers."""

import argparse
import json
import os
from pathlib import Path
import secrets
import tempfile

from agentboss import Agent, Audit, Conversation, Gateway, GPTTool, Policy, ollama_responses
from agentboss.openai_api import openai_responses_from_env


def scripted_ollama(**request):
    if request["messages"][-1]["role"] == "tool":
        message = {"role": "assistant", "content": "The local review is marked."}
    elif json.loads(request["messages"][-1]["content"].split("\n", 1)[1])["user_request"] == "mark review":
        message = {"role": "assistant", "content": "", "tool_calls": [
            {"type": "function", "function": {"name": "mark_review", "arguments": {}}},
        ]}
    else:
        message = {"role": "assistant", "content": "Local agent draft for review."}
    return {"done": True, "message": message}


def scripted_gpt(**request):
    context = json.loads(request["input"][0]["content"].split("\n", 1)[1])
    names = ", ".join(dict.fromkeys(item["speaker"] for item in context["history"]))
    text = "I received shared context from " + (names or "no previous speakers") + "."
    return {"status": "completed", "output": [{
        "type": "message", "role": "assistant", "content": [{"type": "output_text", "text": text}],
    }]}


def show(event):
    if event["event"] == "supervision":
        print(f'[{event["agent"]}] {event["level"]} — {event["reason"]}')


def select(options, gateway, parser):
    room = Conversation(gateway, emit=show)
    tool = GPTTool("mark_review", "Mark the synthetic demo review as complete.")
    for index, model in enumerate(options.local):
        name = "local" if index == 0 else f"local{index + 1}"
        room.add_agent(Agent(name, model, ollama_responses(port=options.ollama_port), (tool,), local=True))
    if options.gpt:
        model = os.environ.get("OPENAI_MODEL", "").strip()
        if not model:
            parser.error("Set OPENAI_MODEL to use --gpt")
        try:
            respond = openai_responses_from_env()
        except RuntimeError as error:
            parser.error(str(error))
        room.add_agent(Agent("gpt", model, respond))
    if not options.local and not options.gpt:
        print("SIMULATED MODE — no model service is called.")
        room.add_agent(Agent("local", "mock", ollama_responses(scripted_ollama), (tool,), local=True))
        room.add_agent(Agent("gpt", "mock", scripted_gpt))
    return room


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--local", metavar="MODEL", action="append", default=[],
                        help="Add an Ollama model. Can be repeated.")
    parser.add_argument("--ollama-port", type=int, default=11434, help="Local Ollama port.")
    parser.add_argument("--gpt", action="store_true", help="Add live GPT using OPENAI_API_KEY and OPENAI_MODEL.")
    options = parser.parse_args()
    with tempfile.TemporaryDirectory() as directory:
        gateway = Gateway([Policy("mark_review", approval=True)], {"mark_review": lambda: True},
                          Audit(Path(directory) / "audit.jsonl", secrets.token_bytes(32)))
        room = select(options, gateway, parser)
        print("Agents:", ", ".join("@" + name for name in room.agents))
        print("Enter @agent message, use @local+share for a shareable local turn, or /quit.")
        while True:
            try:
                line = input("> ").strip()
            except EOFError:
                break
            if line == "/quit":
                break
            target, _, message = line.partition(" ")
            name, suffix, share = target.removeprefix("@").partition("+")
            if (not target.startswith("@") or not message.strip() or name not in room.agents
                    or (suffix and share != "share")):
                print("Choose an available @agent and enter a message.")
                continue
            result = room.ask(name, message, share=bool(suffix))
            while result.status == "pending_approval":
                print("Host review:", json.dumps(gateway.review(result.request_id)))
                try:
                    approved = input("Approve this local simulation? [y/N] ").strip().lower() == "y"
                except EOFError:
                    approved = False
                result = room.resolve_approval(approved=approved)
            if result.text is not None:
                # Escape terminal control characters in untrusted model text.
                print(f"{name}: {json.dumps(result.text, ensure_ascii=False)}")
            else:
                print(f"{name}: {result.status}")


if __name__ == "__main__":
    main()
