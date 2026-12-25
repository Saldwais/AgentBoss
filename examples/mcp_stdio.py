"""Example trusted-host launcher for the AgentBoss MCP server.

Uses local simulated tools only. An MCP client starts this script as a stdio
server. Approvals are not available over MCP: while the server runs, this
example watches stdin only for protocol messages, so a real deployment should
let approvers decide from another trusted channel, such as the approval
dashboard in the same host process. This example auto-approves nothing.

    python -m examples.mcp_stdio
"""

import secrets
import sys
import tempfile
from pathlib import Path

from agentboss import Audit, Gateway, GPTTool, Policy
from agentboss.mcp_server import MCPServer


def build(directory):
    notes, published = [], []
    audit = Audit(Path(directory) / "mcp-audit.jsonl", secrets.token_bytes(32))
    gateway = Gateway([
        Policy("draft_note", checks=(lambda a: 0 < len(a["text"]) <= 120,)),
        Policy("publish_note", required=("draft_note",), approval=True,
               checks=(lambda a: a["channel"] == "demo",), verify=lambda a, r: r is True),
    ], {"draft_note": lambda text: notes.append(text) or {"internal": text},
        "publish_note": lambda channel: published.append(channel) or True}, audit)
    tools = [
        GPTTool("draft_note", "Draft one short synthetic note.", {"text": "string"}),
        GPTTool("publish_note", "Publish the drafted note to the local demo channel. Needs human approval.",
                {"channel": "string"}),
    ]
    return gateway, MCPServer(gateway, tools)


def main():
    with tempfile.TemporaryDirectory() as directory:
        _, server = build(directory)
        print("AgentBoss MCP example: simulated tools; approvals stay with the trusted host", file=sys.stderr)
        server.serve_stdio()


if __name__ == "__main__":
    main()
