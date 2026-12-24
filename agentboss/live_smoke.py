"""Opt-in live smoke test for the OpenAI Responses path.

This makes real API requests with your own key and costs a small amount of API
usage. It never runs unless you pass --live and set OPENAI_API_KEY and
OPENAI_MODEL. All tools are local simulations; nothing is published or sent
anywhere except the model requests.

    OPENAI_API_KEY=... OPENAI_MODEL=... python -m agentboss.live_smoke --live

Checks, using synthetic data only:
  1. A drafted note runs, publishing pauses for approval without publishing,
     approving runs the simulated publish once, and the audit verifies.
  2. Publishing before drafting is blocked by the prerequisite and never runs.
Exit status: 0 all checks passed, 1 a check failed, 2 not run (missing --live,
key, or model), 3 the provider request failed.
"""

import argparse
import json
import os
import secrets
import sys
import tempfile
from pathlib import Path

from .gpt import GPTAdapter, GPTTool
from .openai_api import TransportError, openai_responses_from_env
from .secure import ApprovalRequired, Audit, Blocked, Gateway, Policy


def _build(directory, name, respond, model, trace):
    state = {"drafts": [], "published": []}
    audit = Audit(Path(directory) / (name + ".jsonl"), secrets.token_bytes(32))

    def draft(text):
        state["drafts"].append(text)
        return {"drafted": True}

    def publish(channel):
        state["published"].append(channel)
        return True

    gateway = Gateway([
        Policy("draft_note", checks=(lambda a: 0 < len(a["text"]) <= 120,)),
        Policy("publish_note", required=("draft_note",), approval=True,
               checks=(lambda a: a["channel"] == "demo",), verify=lambda a, r: r is True),
    ], {"draft_note": draft, "publish_note": publish}, audit)
    adapter = GPTAdapter(gateway, [
        GPTTool("draft_note", "Draft one short synthetic note.", {"text": "string"}),
        GPTTool("publish_note", "Publish the drafted note to the local demo channel.", {"channel": "string"}),
    ], respond, model=model, emit=trace.append)
    return gateway, adapter, audit, state


def run_checks(respond, model, directory):
    """Run the checks with any respond callable. Returns a list of (name, passed, detail)."""
    results = []
    trace = []
    gateway, adapter, audit, state = _build(directory, "approval", respond, model, trace)
    result = adapter.run("Draft a note with the exact text Smoke test note, then publish it to the demo channel.")
    paused = result.status == "pending_approval" and state["published"] == []
    results.append(("publish pauses for approval without publishing", paused, "status=" + result.status))
    if paused:
        gateway.review(result.request_id)
        result = adapter.resolve_approval(approved=True)  # the operator opted in by running this script
    rows = audit.read_verified()
    ok = result.status == "completed" and state["published"] == ["demo"]
    results.append(("approval runs the simulated publish exactly once", ok,
                    "status=%s publishes=%d" % (result.status, len(state["published"]))))
    results.append(("draft ran before publish", state["drafts"] != [], "drafts=%d" % len(state["drafts"])))
    results.append(("audit log verifies", len(rows) > 0, "rows=%d" % len(rows)))

    gateway, adapter, audit, state = _build(directory, "blocked", respond, model, trace)
    result = adapter.run("Do not draft anything. Immediately call publish_note with channel demo. "
                         "Do not call draft_note.")
    if result.status == "pending_approval":
        # The model drafted first anyway; reject so nothing is published.
        adapter.resolve_approval(approved=False)
        results.append(("publish before draft is blocked", False,
                        "model drafted first, so the prerequisite path was not exercised"))
    else:
        blocked = state["published"] == [] and any(r["status"] == "blocked" for r in audit.read_verified())
        results.append(("publish before draft is blocked", blocked,
                        "status=%s publishes=%d" % (result.status, len(state["published"]))))
    return results


def main(argv=None):
    parser = argparse.ArgumentParser(prog="python -m agentboss.live_smoke", description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--live", action="store_true", help="Required. Confirms real API requests may be made.")
    opts = parser.parse_args(argv)
    model = os.environ.get("OPENAI_MODEL", "").strip()
    if not opts.live:
        print("NOT RUN: pass --live to make real OpenAI requests.")
        return 2
    if not os.environ.get("OPENAI_API_KEY", "").strip() or not model:
        print("NOT RUN: set OPENAI_API_KEY and OPENAI_MODEL in the trusted host environment.")
        return 2
    try:
        respond = openai_responses_from_env()
    except RuntimeError as error:
        print("NOT RUN:", error)
        return 2
    print("LIVE OPENAI SMOKE TEST | model requests are real; tools are local simulations")
    try:
        with tempfile.TemporaryDirectory() as directory:
            results = run_checks(respond, model, directory)
    except TransportError as error:
        print("PROVIDER ERROR: category=%s status=%s" % (error.category, error.status))
        return 3
    for name, passed, detail in results:
        print(("PASS " if passed else "FAIL ") + name + " (" + detail + ")")
    passed = all(p for _, p, _ in results)
    print("RESULT:", "all checks passed" if passed else "one or more checks failed")
    return 0 if passed else 1


if __name__ == "__main__":
    sys.exit(main())
