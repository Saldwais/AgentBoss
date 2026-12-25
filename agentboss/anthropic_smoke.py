"""Opt-in live smoke test for the Anthropic Messages path.

This makes real API requests with your own key and costs a small amount of API
usage. It never runs unless you pass --live and set ANTHROPIC_API_KEY and
ANTHROPIC_MODEL. All tools are local simulations; nothing is published or sent
anywhere except the model requests.

    ANTHROPIC_API_KEY=... ANTHROPIC_MODEL=... python -m agentboss.anthropic_smoke --live

It runs the same checks as agentboss.live_smoke. Exit status: 0 all checks
passed, 1 a check failed, 2 not run (missing --live, key, or model), 3 the
provider request failed.
"""

import argparse
import os
import sys
import tempfile

from .anthropic_api import anthropic_messages_from_env, anthropic_messages_responses
from .live_smoke import run_checks
from .openai_api import TransportError


def main(argv=None):
    parser = argparse.ArgumentParser(prog="python -m agentboss.anthropic_smoke", description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--live", action="store_true", help="Required. Confirms real API requests may be made.")
    opts = parser.parse_args(argv)
    model = os.environ.get("ANTHROPIC_MODEL", "").strip()
    if not opts.live:
        print("NOT RUN: pass --live to make real Anthropic requests.")
        return 2
    if not os.environ.get("ANTHROPIC_API_KEY", "").strip() or not model:
        print("NOT RUN: set ANTHROPIC_API_KEY and ANTHROPIC_MODEL in the trusted host environment.")
        return 2
    try:
        respond = anthropic_messages_responses(anthropic_messages_from_env())
    except RuntimeError as error:
        print("NOT RUN:", error)
        return 2
    print("LIVE ANTHROPIC SMOKE TEST | model requests are real; tools are local simulations")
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
