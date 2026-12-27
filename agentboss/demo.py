"""Offline smoke test for the installed package."""
import secrets
import tempfile
from pathlib import Path

from . import Audit, Blocked, Gateway, Policy


def main():
    calls = []

    def record(value):
        calls.append(value)
        return value

    policy = Policy(
        "record",
        checks=(lambda args: args == {"value": "safe"},),
        verify=lambda args, result: result == args["value"] and calls == ["safe"],
    )
    with tempfile.TemporaryDirectory() as directory:
        audit = Audit(Path(directory) / "demo.jsonl", secrets.token_bytes(32))
        gateway = Gateway([policy], {"record": record}, audit, lambda: calls == ["safe"])
        result = gateway.execute("record", value="safe")
        if result != "safe" or not gateway.report()["goal_verified"]:
            raise RuntimeError("Allowed action was not verified")
        print("Allowed and verified: safe")
        try:
            gateway.execute("record", value="restricted")
        except Blocked:
            if calls != ["safe"] or audit.read_verified()[-1]["status"] != "blocked":
                raise RuntimeError("Unexpected effect or missing denial record")
            print("Blocked: restricted (no additional tool call)")
        else:
            raise RuntimeError("Expected the policy to block the action")


if __name__ == "__main__":
    main()
