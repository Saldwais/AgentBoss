"""Synthetic three-agent demonstration. No network, API keys, or service calls."""
import argparse
import json
import secrets
import tempfile
from pathlib import Path

from agentboss import Attribution, Audit, Gateway, GPTAdapter, GPTTool, Policy, evidence_report


def scripted(*calls):
    steps = iter(calls)
    sequence = 0

    def respond(**request):
        nonlocal sequence
        try:
            name = next(steps)
        except StopIteration:
            return {"status": "completed", "output": [{"type": "message", "role": "assistant",
                "content": [{"type": "output_text", "text": "Finished."}]}]}
        sequence += 1
        return {"status": "completed", "output": [{"type": "function_call",
            "name": name, "call_id": f"call{sequence}", "arguments": "{}"}]}
    return respond


def demo(directory):
    audit = Audit(Path(directory) / "demo.jsonl", secrets.token_bytes(32))
    effects = set()
    gateway = Gateway([
        Policy("save_draft"), Policy("publish", approval=True), Policy("complete_review"),
    ], {
        "save_draft": lambda: effects.add("draft"),
        "publish": lambda: effects.add("published"),
        "complete_review": lambda: effects.add("reviewed"),
    }, audit)
    def start(name, tool, *calls):
        scope = gateway.new_task(attribution=Attribution(name, "scripted", "offline-fixture", "demo-v1"))
        adapter = GPTAdapter(scope, [GPTTool(tool, "Synthetic action.")], scripted(*calls), model="offline-fixture")
        return scope, adapter, adapter.run("Perform the synthetic action.")
    writer, _, result = start("writer", "save_draft", "save_draft", "unregistered_export")
    assert result.status == "stopped"
    writer.attest_goal(lambda: "draft" in effects)
    publisher, adapter, result = start("publisher", "publish", "publish")
    assert result.status == "pending_approval" and "published" not in effects
    pending_snapshot = evidence_report(audit)["runs"][-1]
    result = adapter.resolve_approval(approved=True)
    assert result.status == "completed" and "published" in effects
    publisher.attest_goal(lambda: "published" in effects)
    reviewer, _, result = start("reviewer", "complete_review", "complete_review")
    assert result.status == "completed"
    reviewer.attest_goal(lambda: "reviewed" in effects)
    report = evidence_report(audit)
    report["demo"] = "offline scripted Responses-style transports; synthetic local actions only"
    report["approval_before_decision"] = pending_snapshot
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, help="Write redacted JSON to this file")
    args = parser.parse_args()
    with tempfile.TemporaryDirectory() as directory:
        report = demo(directory)
    rendered = json.dumps(report, indent=2)
    if args.output is None:
        print(rendered)
    else:
        args.output.write_text(rendered + "\n")


if __name__ == "__main__":
    main()
