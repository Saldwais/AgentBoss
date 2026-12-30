# Release notes

## Unreleased — chronological audit search

- `search_audit()` and the dashboard compare time filters chronologically across time zones. Invalid or reversed ranges return HTTP 400. The dashboard includes Since and Until fields. Timestamps without a zone are treated as UTC.

## Unreleased — Anthropic adapter and MCP server

**Compatibility**

- Existing OpenAI, Chat Completions, Ollama, and callable paths are unchanged. The package version stays `0.4.0a1`.
- `MCPServer` wraps the `approve()`, `reject()`, `approve_signed()`, and `reject_signed()` methods of the gateway it is given, and of its root, to observe decisions. The methods behave the same.

**Additions**

- `anthropic_messages_responses()` adapts Anthropic Messages API replies, including Claude `tool_use` blocks, to `GPTAdapter`. `anthropic_messages_from_env()` is an optional live transport that reads `ANTHROPIC_API_KEY` only when the host creates it and reports failures as `TransportError` with a safe category.
- `python -m agentboss.anthropic_smoke --live`: opt-in live Anthropic smoke test. Not run against the live API.
- `MCPServer`: a standard-library MCP stdio server that routes client tool calls through the gateway. Clients cannot approve; approvals stay with the trusted host. Undeclared tools are denied. `examples/mcp_stdio.py` is a sample launcher. Tested offline only.

## Unreleased — production readiness

**Compatibility**

- Without `approvers=`, `approve()` and `reject()` behave as before. With an `ApproverRegistry`, they refuse unattributed decisions unless `allow_unattributed_approval=True`.
- Prerequisites given as tool names behave as before. `Prerequisite` adds optional resource and freshness checks.
- Audit logs and checkpoints from earlier versions stay readable. A checkpoint that is behind the log, for example after a crash, is now accepted when the extra rows chain correctly from it; before, any mismatch failed verification.
- The package version is `0.4.0a1`.

**Additions**

- `ApproverRegistry`, `Gateway.sign_decision()`, `approve_signed()`, and `reject_signed()`. Decisions are recorded with the approver name; failed authentication is audited. `resolve_approval()` on `GPTAdapter` and `Conversation` accepts `approver=` and `signature=`.
- `approval_notifier=` on `Gateway`, with `CallbackNotifier`, `WebhookNotifier` (HTTPS JSON POST with optional HMAC signature), and `BackgroundNotifier`. Failed delivery is audited as `approval_notify_failed` and leaves the request pending.
- `Gateway.approval_request()` and `list_approval_requests()` for trusted hosts.
- `Policy.resource` and `Prerequisite(tool, same_resource=..., max_age=...)`.
- Checkpoint stores: `FileCheckpointStore(directory=...)` or any object with `read()` and `write()`. Advisory file locking coordinates `Audit` writers across threads and processes on Unix. `Audit.repair()` rewrites a lagging checkpoint.
- `agentboss.dashboard.ApprovalConsole`: local approval inbox and audit dashboard with approver sign-in, search, and JSON/CSV export. `search_audit()` and `export_audit()`.
- `chat_completions_responses()`, `chat_completions_from_env()`, and `callable_responses()`.
- `python -m agentboss.live_smoke --live`: opt-in live OpenAI smoke test. Not yet run against the live API.
- Packaging metadata: readme, license expression, authors, URLs, classifiers. Built and checked locally; not published.

## Unreleased — improvements

**Behavior changes**

- `content_check` matches whole words by default, so banning `"cat"` no longer blocks `"category"`. Pass `match="substring"` to keep the old behavior.
- Each `Conversation` turn gets its own gateway task scope by default. Prerequisites and per-turn reports no longer carry across turns or agents. Pass `task_scope="conversation"` to keep the old shared behavior. `Conversation.turn_reports` lists per-turn reports.
- New audit logs include a signed header and maintain a signed checkpoint file, so removal of trailing rows is detected. Existing logs stay readable.

**Additions**

- Optional `Gateway(approval_ttl=...)`. Expired approvals and rejections fail with `ApprovalExpired` and are audited. Expiry is off by default. A pending request is also refused if the policy object for its tool was replaced.
- `GPTTool` schemas accept optional fields, arrays, and nested objects, with local validation.
- `TransportError` adds a safe `category` (and HTTP `status`) to OpenAI and Ollama transport failures without exposing provider data. Error messages are unchanged.
- Recorded-style offline tests for the OpenAI transport and adapter. The live OpenAI API is still untested.


## 0.3.0-alpha.1 — Developer preview

AgentBoss is a free, MIT-licensed Python gateway for supervising tool-using agents. A successful task does not erase an earlier policy violation. The robot simulation in the quick start demonstrates that distinction.

- Route model-proposed tool calls through host-defined rules. Green records a successful tool call, amber pauses for trusted-host approval, and red records a block or failure.
- Run a local Ollama agent and an optional GPT agent in the same terminal conversation. Local turns are private by default. Only explicitly shareable local turns contribute their text to cloud context.
- Review the host's decisions in an HMAC-chained audit log without exposing raw tool arguments or results in the log.

**Verified:** 35 offline tests passed. A live smoke test on CPU with Ollama 0.40.22 and Qwen3 1.7B verified approval, single execution after approval, and blocking before execution. Its cloud participant was simulated. The live OpenAI GPT API has not been tested.

**Scope:** This developer preview is not a hosted service, multi-user chat product, sandbox, or production security boundary. Optional GPT usage requires the operator's own API credentials.
