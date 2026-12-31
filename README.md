# AgentBoss

[![AgentBoss project showcase and documented evidence](docs/marketing/project-evidence.jpg)](https://github.com/Saldwais/AgentToolBench/blob/main/validation/matched-agentboss-gate.md)

**[Explore the documented evidence](https://github.com/Saldwais/AgentToolBench/blob/main/validation/matched-agentboss-gate.md)** · [View original project artwork](docs/marketing/project-cover.jpg)

**Trust the process, not just the result.**

**Free, open-source developer preview.** [Release notes](CHANGELOG.md)

AgentBoss is an experimental Python supervision gateway for tool-using AI agents. It checks proposed actions before invoking registered tools, supports trusted-host approval, verifies outputs with application-defined callbacks, and produces 0–10 audit reports.

> **NEW: Grok Fast policy decision evaluation (Dec. 30, 2026)**
>
> **AgentBoss gateway: 12/12 (100%) · Grok Fast web chat: 10/12 (83.3%)** on the same 12 synthetic policy decisions. Grok allowed one wrong-type argument and incorrectly blocked one action that should have requested host approval. AgentBoss executed only three allowed target callbacks, all inert; no external actions occurred.
>
> **[Read the complete results, original prompt, raw decisions and reproduction recipe →](docs/validation/grok-fast-policy-evaluation-2026-12-30.md)**
>
> Project-run comparison of deterministic enforcement and model text classification; not an independent benchmark, live API integration, or general superiority claim.

> **FOLLOW-UP: real Grok Fast structured-proposal replay (Dec. 30, 2026)**
>
> **Grok proposal fidelity: 22/24 (91.7%) · Existing gateway policy compliance: 24/24 on supplied inputs · Original-intent outcomes: 22/24.** Two numeric-to-string changes yielded policy-valid but unexpected inert callbacks. A separately tested prototype strict typed-intent guard prevented both (24/24 on this fixture; not a released feature). The separate correctly typed gate fixture and nine additional gate checks passed 33/33.
>
> **[Read all 24 cases, actual Grok JSON, execution counts, limitations and reproduction recipe →](docs/validation/grok-fast-structured-replay-2026-12-30.md)**
>
> Actual web-chat proposals manually replayed through the real public gateway. No external effects; not an end-to-end live API test or production safety guarantee.

## AgentBoss Basic vs AgentBoss Pro+

| | AgentBoss Basic | AgentBoss Pro+ |
| --- | --- | --- |
| **Availability** | Available now as an open-source developer preview | In development; not yet available for purchase |
| **Edition** | Free, MIT-licensed, self-hosted Python library | Planned paid, hosted edition for teams |
| **Policy and approval** | Local policy gateway, registered tools, named approvals and a local approval inbox | Planned centralized monitoring, approval workflows and workspace roles |
| **Evidence and audit** | Local audit records, verification callbacks, reports and JSON/CSV export | Planned verified evidence workflows and encrypted exports |
| **Agent collaboration** | Local conversation and supported adapter examples | Planned advanced team orchestration and shared workspaces |

**Start with Basic:** [Quick start](#quick-start) · [Features](#features)

**Pro+ is coming soon.** The commercial hosted edition is in development. The capabilities listed above are planned, not available features or security guarantees. There is no checkout, pricing, or subscription available today. Basic remains free and open source under its existing MIT license.

## Quick start

Requires Python 3.10 or newer.

```bash
git clone https://github.com/Saldwais/AgentBoss.git
cd AgentBoss
python -m pip install -e .
python -m unittest discover -v
python -m examples.robot
python -m examples.gpt_tool_calling
python -m examples.shared_conversation
```

## Robot simulation

The scripted worker first requests a move into a known obstacle. AgentBoss blocks it, allows a safe detour, verifies the destination, and retains the critical violation. This is a toy 2D simulation, not a physics simulator or physical robot safety system.

## Features

- Default-deny tool registration and argument checks
- Required workflow prerequisites
- Trusted-host approval and rejection
- Output and goal verification callbacks
- Severity-based heuristic scoring
- HMAC-chained audit records with raw arguments/results omitted
- Optional approval expiry, and per-turn task scopes in conversations
- Whole-word content checks, with substring matching available as an option
- Named approvers: decisions signed with an approver's secret and recorded by name
- Delivery of pending approval requests to a host callback or HTTPS webhook
- Prerequisites bound to the same resource and to a maximum age
- Audit checkpoints on separate storage, advisory locking for concurrent writers
- Local approval inbox and audit dashboard with search and JSON/CSV export
- Adapters for OpenAI-compatible Chat Completions APIs and plain Python planners
- An opt-in live OpenAI smoke test
- An adapter for the Anthropic Messages API (Claude tool use)
- An MCP server so MCP clients can send tool calls through the gateway

## Architecture

Worker → Gateway → Policy checks → Approval if required → Registered tool → Verification → Audit/report

The host must own credentials and enforce isolation. A worker with direct tool access can bypass AgentBoss. See [SECURITY.md](SECURITY.md).

## GPT tool calling

`GPTAdapter` translates OpenAI Responses function calls into `Gateway.execute()` requests. Only tools the host declares with `GPTTool` are advertised, and arguments are validated locally before the gateway applies its own policy, prerequisites, approval, and verification. The model cannot invoke approval methods.

| Event | What happened |
| --- | --- |
| **Green** | The tool ran and passed any configured gateway verification. Recognition of the tool result is separate from completion of the overall task. |
| **Amber** | The gateway raised `ApprovalRequired`. The tool has not run and the adapter makes no more model requests until the trusted host decides. |
| **Red** | The run stopped on a block, rejection, validation or verification failure, provider/tool error, or request limit. A failed tool or verification can still have had side effects. |

Colors appear in redacted traces and the existing HMAC-chained audit. The optional `emit` callback receives those trace events. Model prompts, arguments, provider errors, approval IDs, and tool results are not copied into trace events or audit rows. The approval ID is returned only to the trusted host, which reviews the exact pending arguments through `Gateway.review(result.request_id)` and calls `adapter.resolve_approval(approved=True)` or `approved=False`. That method uses the existing gateway approval or rejection flow and can only consume a pending request once. Use one adapter and gateway per task.

The adapter accepts a `respond(**request)` callable returning a Responses API JSON object. It accepts only one function call per response, rejects repeat call IDs within the task, and bounds the number of model requests. A new call ID is not proof of a new business operation, so use tool-specific idempotency where necessary. Only a completion status goes back to the model by default. Add a host-written `GPTTool(..., model_output=...)` projection only for data safe to disclose. Argument schemas support required scalar `string`, `integer`, `number`, and `boolean` fields. A parameter can also be a schema dict: `{"type": "string", "optional": True}` for an optional field, `{"type": "array", "items": "string"}` (or a nested item schema) for lists, and `{"type": "object", "properties": {...}, "required": [...]}` for nested objects, up to 5 levels deep. Optional fields are advertised as nullable because strict mode lists every property; if the model sends `null` or omits an optional field, it is not passed to the tool, so the tool's own default applies. Unknown fields, wrong types, and missing required fields stop the run before the gateway is called. Application-specific constraints belong in `Policy.checks`.

Transport failures from `openai_responses_from_env()` raise `TransportError`, a `RuntimeError` subclass whose message is unchanged (`OpenAI Responses request failed`). Its `category` attribute is a safe label such as `timeout`, `connection`, `authentication`, `rate_limit`, `server_error`, `invalid_response`, or `response_too_large`, and `status` holds the HTTP status when there was one. Provider bodies, headers, and payloads are never included.

- **Offline** — `python -m examples.gpt_tool_calling` uses scripted model replies and local simulated tools. It exercises all three colors without credentials or network access.
- **Optional live mode** — Set `OPENAI_API_KEY` in your trusted shell or secret manager and `OPENAI_MODEL` to a tool-capable model available to your API project. Then run `python -m examples.gpt_tool_calling --live`. This makes real API requests and asks the local operator to approve any simulated publish. The tools remain local and no message is published externally.

The included live transport uses `https://api.openai.com/v1/responses` directly, with no redirect or environment proxy. It reads the key only when the host creates the transport. The request uses `store=False` and replays the necessary conversation items in memory. This is not a promise of provider-side zero retention. Live mode sends the prompt, declared schemas, model-generated conversation items and any explicitly projected data to OpenAI. Do not include credentials in any of them. See the [OpenAI function calling guide](https://developers.openai.com/api/docs/guides/function-calling).

## Add a local agent to a conversation

Run `python -m examples.shared_conversation` for a no-key simulation. To use a model already installed on the same machine as AgentBoss, run `python -m examples.shared_conversation --local MODEL`. Replace `MODEL` with an installed Ollama model that supports tool calling for the example. Repeat `--local MODEL` to add more local agents. Add `--gpt` with `OPENAI_MODEL` and `OPENAI_API_KEY` set to include live GPT in the same conversation.

| Command | Who receives the turn |
| --- | --- |
| `@local Draft a note` | Local agent, with both local and shared context. Its reply stays local to AgentBoss's transcript. |
| `@local+share Draft a note` | Local agent, using only shareable context. The prompt and final reply can be seen by the other agents. |
| `@gpt Review the draft` | GPT, with shareable conversation context only. |

The host selects each turn. An amber event pauses the conversation until the host handles the pending request through the gateway. Only conversational text is shared across agents, not tool protocol, internal reasoning, approval IDs, or traces. AgentBoss does not send local-private history to GPT or to a local turn marked shareable. Use `OLLAMA_NO_CLOUD=1` on the Ollama server and restart it to disable Ollama's own cloud features. See the [Ollama local configuration guide](https://docs.ollama.com/faq#how-do-i-disable-ollamas-cloud-features).

In Python, use `Conversation(gateway)` and register each `Agent(name, model, respond, tools=..., local=...)` through `add_agent()`. Use `ollama_responses()` for built-in local Ollama support or a trusted, Responses-compatible callable for an existing local agent. A callable must only propose tool actions and must not execute them on its own. There is no fixed agent count. Context uses a configurable number of recent visible messages, and agents run one turn at a time. Conversation data is in memory and `Conversation.messages` is for the trusted host only.

## Policy behavior and task scope

- **Content checks.** `content_check(field, forbidden)` now matches **whole words** by default. Banning `"cat"` blocks `"the cat"` but not `"a category of tools"`. A boundary is required wherever the term starts or ends with a letter, digit, combining mark, or underscore, and letters, digits, marks, and underscores count as word characters in any script. Text and terms are still NFKC-normalized, casefolded, and stripped of format characters first. Use `content_check(field, forbidden, match="substring")` for the earlier behavior, for example to catch a term inside other words or inside languages written without spaces. This is a behavior change from 0.3.0-alpha.1.
- **Approval expiry.** `Gateway(..., approval_ttl=SECONDS)` makes pending approvals expire. The default `approval_ttl=None` keeps the earlier behavior of no expiry, because turning on a default limit would make approvals that used to succeed start failing. After the limit, `approve()` and `reject()` discard the request, write an `approval_expired` audit row, and raise `ApprovalExpired` (a `Blocked` subclass), so the tool never runs. `pending_info(request_id)` shows the time left, and `expire_pending()` discards expired requests and audits them. Expiry uses a monotonic clock. If the host replaces the `Policy` object for a tool while its request is pending, approving or rejecting that request is blocked and audited as a policy change. Editing a policy in place is still caught because approval re-runs the current checks.
- **Conversations.** By default each `Conversation.ask()` turn now runs in its own gateway task scope (`Gateway.new_task()`). Completed-tool prerequisites and report events no longer carry from one turn or agent to the next, so one agent's completed tool cannot satisfy another turn's prerequisite, and one turn's critical violation does not lower another turn's report. `Conversation.turn_reports` returns one report per turn for the trusted host. The shared gateway still records every event in the same HMAC-chained audit log and its `report()` still summarizes the whole conversation. Pending approvals from a turn stay reviewable and decidable through the shared gateway's `review()`, `approve()`, and `reject()`. `Conversation(gateway, task_scope="conversation")` restores the earlier shared behavior. This is a behavior change from 0.3.0-alpha.1.
- **Audit truncation.** New audit logs start with a signed header row, and every append updates a signed checkpoint file (`audit.jsonl.checkpoint` by default, or `checkpoint=` another path, ideally on storage the writer of the log cannot change). `read_verified()` fails if trailing rows were removed, if the checkpoint was removed or altered, or if the log was deleted while its checkpoint remains. `read_verified()` still returns only event rows. Logs written by earlier versions stay readable and can be protected with `Audit.seal()`, but a sealed legacy log cannot detect deletion of its checkpoint. Deleting a log together with its checkpoint still looks like a new log, and restoring an older log together with its matching older checkpoint is not detected, so keep an external copy of the latest checkpoint for those cases. Only one process should write a log.

## Named approvers and approval delivery

By default `approve()` and `reject()` work as before and trust the calling host code. To require a named, authenticated approver, create an `ApproverRegistry`, add approvers with a secret of at least 16 characters, and pass it as `Gateway(..., approvers=registry)`. Then plain `approve()` and `reject()` raise `ApproverAuthError` and leave the request pending, unless you pass `allow_unattributed_approval=True`.

```python
from agentboss import ApproverRegistry, Gateway

registry = ApproverRegistry()
registry.add("alice", approver_secret)          # keep secrets away from agents
gateway = Gateway(policies, tools, audit, approvers=registry)

signature = gateway.sign_decision(request_id, "alice", approver_secret)
gateway.approve_signed(request_id, "alice", signature)
```

The signature is an HMAC over the approver name, request ID, decision, and a digest of the tool, arguments, and creation time, so it cannot be reused for another request or turned into a rejection. The audit row for the decision records `"approver": "alice"`. Failed attempts are audited as `approval_auth_failed` with warning severity and do not consume the request. `reject_signed()` works the same way. `GPTAdapter.resolve_approval()` and `Conversation.resolve_approval()` accept `approver=` and `signature=`. The registry keeps a key derived from each secret in trusted host memory, so this proves the decision came from someone who knows the secret. It does not defend against a compromised host and does not prove a human was present. `registry.set_enabled(name, False)` disables an approver.

To tell someone a request is waiting, pass `approval_notifier=`:

- `CallbackNotifier(fn)` calls your function with a dict containing the request ID, tool, creation time, and time left. Arguments are left out unless `include_arguments=True`.
- `WebhookNotifier(url, signing_secret=...)` sends an HTTPS JSON POST, which works with a Slack incoming webhook or an email-sending service. It adds an `X-AgentBoss-Signature` HMAC header when given a secret, refuses plain HTTP except for loopback with `allow_insecure_localhost=True`, and leaves out arguments by default.
- `BackgroundNotifier(notifier)` delivers on a worker thread so a slow destination does not hold up the agent.

If delivery fails, the request stays pending and an `approval_notify_failed` row is written. Notifications carry the request ID, which is enough to find the request but not to approve it.

## Prerequisites for a specific resource and freshness

A prerequisite can be a tool name, as before, or a `Prerequisite`:

```python
from agentboss import Policy, Prerequisite

policies = [
    Policy("check_file", resource="path"),
    Policy("write_file", resource="path",
           required=(Prerequisite("check_file", same_resource=True, max_age=300),)),
]
```

`same_resource=True` means `check_file` must have succeeded for the same resource key as the current call, so checking `a.txt` does not allow writing `b.txt`. Both policies need `resource`, either an argument name or a callable that returns a key from the arguments; if the key cannot be determined, the call is blocked. `max_age` is in seconds on a monotonic clock. A plain `Prerequisite("check_file")` behaves like the string `"check_file"`. Prerequisite history belongs to the task scope, as before.

## Audit checkpoints and concurrent writers

`Audit(path, key, checkpoint=...)` accepts a path, `FileCheckpointStore(directory=other_directory, name="audit.jsonl.checkpoint")`, or any object with `read()` (returning the text or `None`) and `write(text)`, so the checkpoint can be kept on separate storage or a remote service.

Writers that use `Audit` objects on the same log, in threads or processes, take an advisory lock on `<path>.lock`, re-verify the log under the lock, and chain onto the latest row. Readers take the same lock. This needs `fcntl`, which Unix systems have; elsewhere use one writer. Writers that do not use this lock, such as earlier versions, are not coordinated.

If a crash happens after a row is written but before its checkpoint is updated, the checkpoint is behind the log. Verification accepts this only when the extra rows chain correctly from the checkpoint, and `Audit.repair()` rewrites the checkpoint.

Still not detected: deleting the log and its checkpoint together, and restoring an older log together with its matching older checkpoint. Because a checkpoint behind the log is now accepted, replacing only the checkpoint with an older valid one is also no longer flagged; that does not hide removed rows by itself, but keep an external copy of the latest checkpoint on storage the log writer cannot change.

## Local approval inbox and audit dashboard

`ApprovalConsole` serves a small web UI from the trusted host process, using only the standard library:

```python
from agentboss.dashboard import ApprovalConsole

console = ApprovalConsole(gateway, registry, audit)   # gateway must be created with approvers=registry
console.serve_in_background("127.0.0.1", 8765)
```

Approvers sign in with their name and secret. The inbox lists pending requests with their arguments and lets the signed-in approver approve or reject; each decision is signed and recorded with their name. The audit page searches verified rows by tool, status, approver, and text, and exports the filtered rows as JSON or CSV. A log that fails verification is not shown or exported.

Protections: sessions are random, HttpOnly, SameSite=Strict cookies that expire after an hour; every decision form needs the session's CSRF token and a matching Origin; requests with an unexpected Host header are refused; five failed sign-ins from one address block that address for five minutes; pages escape displayed values and send a strict content security policy. The server binds to `127.0.0.1` by default. It has no TLS, so do not expose it to a network directly; if approvers are remote, put it behind a trusted TLS proxy and restrict who can reach it. Agents must never be able to reach it. Use the dashboard for approvals made through `Gateway.execute()`. For a paused `GPTAdapter` or `Conversation`, decide through its `resolve_approval(approved=..., approver=..., signature=...)` so the paused run can continue.

`search_audit()` and `export_audit()` are also available directly in Python.

## Other model APIs and planners

`GPTAdapter` talks to the Responses protocol. Two adapters translate other sources into it, and every proposed call still goes through the gateway:

- `chat_completions_responses(complete)` for OpenAI-compatible Chat Completions APIs. `complete(**payload)` returns the parsed `/chat/completions` JSON. `chat_completions_from_env(base_url=...)` in `agentboss.openai_api` is a built-in HTTP transport; `base_url` must be HTTPS, or HTTP on localhost. Replies that stopped because of length or content filtering are treated as incomplete, so the run stops.
- `callable_responses(propose)` for a plain Python function, such as a rule-based planner or a local model wrapper. `propose(context)` returns `{"tool": name, "arguments": {...}}` or `{"text": "..."}`.

These adapters were tested offline with fixtures and scripted replies. No live provider other than the previously tested local Ollama path has been tested.

## Live OpenAI smoke test

The live OpenAI Responses path has not been tested by the maintainers. To test it with your own key:

```bash
export OPENAI_API_KEY=...
export OPENAI_MODEL=...   # a tool-capable model available to your project
python -m agentboss.live_smoke --live
```

It refuses to run without `--live` and both variables. It makes real API requests, which cost a small amount, and uses only local simulated tools. It checks that publishing pauses for approval, that approval publishes once, that publishing before drafting is blocked, and that the audit verifies. Exit codes: 0 all checks passed, 1 a check failed, 2 not run, 3 provider error. The offline tests do not need a key.

## Anthropic Claude

`anthropic_messages_responses(create)` in `agentboss.anthropic_api` lets `GPTAdapter` use the Anthropic Messages API. `create(**payload)` receives `model`, `max_tokens`, `system`, `messages`, and, when tools are declared, `tools` and `tool_choice` with `disable_parallel_tool_use=True`. It returns the parsed JSON of `POST /v1/messages`. Claude `tool_use` blocks become function calls for `GPTAdapter`, which still checks that the tool was advertised, validates arguments locally, and sends the call through the gateway. Approval stays with the trusted host through `resolve_approval()`.

```python
from agentboss import GPTAdapter
from agentboss.anthropic_api import anthropic_messages_from_env, anthropic_messages_responses

respond = anthropic_messages_responses(anthropic_messages_from_env())  # reads ANTHROPIC_API_KEY now
adapter = GPTAdapter(gateway, tools, respond, model=model)
```

Assistant turns are replayed with the content blocks Claude returned, including thinking blocks. Tool results go back as `tool_result` blocks. Only a reply with `stop_reason` `tool_use` can propose a call, and only `end_turn` or `stop_sequence` finishes with text. Replies cut off by `max_tokens`, paused turns, parallel calls, and unknown block types stop the run. A `refusal` is returned as the final text.

`anthropic_messages_from_env()` reads `ANTHROPIC_API_KEY` only when the host creates it, sends `x-api-key` and `anthropic-version: 2023-06-01` to `https://api.anthropic.com/v1/messages`, and follows no redirects or environment proxies. Failures raise `TransportError` with a safe `category` and `status`, and the message `Anthropic Messages request failed`, without provider bodies.

To try the live path with your own key:

```bash
export ANTHROPIC_API_KEY=...
export ANTHROPIC_MODEL=...   # a tool-capable Claude model available to your account
python -m agentboss.anthropic_smoke --live
```

It refuses to run without `--live` and both variables, uses only local simulated tools, runs the same checks as the OpenAI smoke test, and uses the same exit codes. **The live Anthropic API has not been tested.** The adapter was tested offline with recorded-style fixtures and scripted replies.

## MCP server

`MCPServer` in `agentboss.mcp_server` is a Model Context Protocol server, built with the standard library, that speaks newline-delimited JSON-RPC over standard input and output. An MCP client can list the tools the host declared and call them. Each call goes through `Gateway.execute()`, so policy, prerequisites, approval, verification, and the audit log apply.

The trusted host writes a small launcher that builds the gateway and declares tools with `GPTTool`, then serves stdio. `examples/mcp_stdio.py` is such a launcher with local simulated tools:

```python
from agentboss import GPTTool
from agentboss.mcp_server import MCPServer

server = MCPServer(gateway, [
    GPTTool("draft_note", "Draft one short synthetic note.", {"text": "string"}),
    GPTTool("publish_note", "Publish the drafted note.", {"channel": "string"}),
])
server.serve_stdio()
```

A coding tool that supports local stdio MCP servers is pointed at that launcher, for example with a configuration entry shaped like this (the exact file and keys depend on the tool):

```json
{
  "mcpServers": {
    "agentboss": {
      "command": "python",
      "args": ["-m", "examples.mcp_stdio"],
      "cwd": "/path/to/AgentBoss"
    }
  }
}
```

Behavior:

- `tools/list` returns only the declared tools. A call to any other tool, including a tool registered in the gateway but not declared, is denied and audited.
- Arguments are validated against the `GPTTool` schema before the gateway is called.
- Results carry a JSON status in `structuredContent` and as text: `completed`, `pending_approval`, `blocked`, `invalid`, `failed`, `rejected`, `expired`, or `unavailable`. Everything except `completed` sets `isError`. Raw tool results are not returned unless the host sets `model_output` on the `GPTTool`.
- A call that needs approval does not run. The client gets `pending_approval`, without the request ID. Repeating the same call while it is pending does not create another request.
- The client cannot approve. There is no approval method; unknown methods, including `approve`, get "Method not found". The trusted host approves or rejects through the gateway, for example from the approval dashboard running in the same host process.
- After the host decides, the client repeats the same call to collect the outcome: `completed`, `rejected`, `expired`, or `failed`. The outcome is delivered once, and collecting it never runs the tool again. A later identical call is a new request.
- The server observes decisions by wrapping `approve()`, `reject()`, `approve_signed()`, and `reject_signed()` on the gateway object it was given and on its root. Decide on that gateway object. If a request is resolved another way, the client is told `unavailable` and the tool is not run again.

The protocol was tested offline, including by starting `examples/mcp_stdio.py` as a subprocess. No specific coding tool or MCP client product was tested with it. Supported protocol versions are `2025-06-18`, `2025-03-26`, and `2024-11-05`; another requested version gets `2025-06-18`. Only stdio is supported, and JSON-RPC batches are refused.

## Packaging

The project builds with standard tools, for example `uv build` or `python -m build`. The version in `pyproject.toml` is `0.4.0a1`. Nothing has been published to PyPI.

## Using AgentBoss at work

If you run tool-using agents and want to try AgentBoss, the most useful feedback is where it blocked something it should have allowed, allowed something it should have blocked, or was hard to wire in. Please open an issue on the GitHub repository with a minimal example that uses synthetic data, and do not include secrets. Report security problems privately as described in [SECURITY.md](SECURITY.md).

Test evidence recorded by Grok Bot is in [EVIDENCE.md](EVIDENCE.md).

## Status

- **Live local smoke test passed** with Ollama 0.40.22 and Qwen3 1.7B on CPU using synthetic tool actions. Verified pause for approval, execution once after approval, and policy denial without execution. The cloud participant in that conversation test was simulated.
- Offline tests pass, including tests for named approvers, notification hooks, resource and freshness prerequisites, checkpoint storage and concurrent writers, the dashboard, the Chat Completions and callable adapters, and the Anthropic adapter and MCP server. GPT replies and HTTP calls were mocked. **The live OpenAI GPT API has not been tested, and neither has the live Anthropic API.**
- The project is a Python library with terminal demos and a local approval dashboard. Hosting, multi-user rooms, and adapters tested against live third-party providers are not included. It is not a sandbox.

## License

[MIT License](LICENSE) — Copyright (c) 2026 Saleh Aldwais.

## Audit search by time

The dashboard audit page includes **Since** and **Until** fields. Both bounds are inclusive and accept ISO 8601 dates or timestamps, for example `2026-01-02T01:00:00Z` or `2026-01-01T19:00:00-06:00`. A date alone means midnight at the beginning of that date. Values without a time zone are treated as UTC, including legacy audit timestamps. The same filters apply to JSON and CSV exports. Invalid or reversed ranges return HTTP 400; the audit log is still verified before searching.

## Latest verification

On December 30, 2026, `python3 -m unittest discover -s tests -v`: **202/202 tests passed**. See [verification results](validation/2026-12-30-development.md). Offline tests only. Live model-provider tests were skipped. This is not a security certification.
