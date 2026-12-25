# AgentBoss

**Trust the process, not just the result.**

**Free, open-source developer preview.** [Release notes](CHANGELOG.md)

AgentBoss is an experimental Python supervision gateway for tool-using AI agents. It checks proposed actions before invoking registered tools, supports trusted-host approval, verifies outputs with application-defined callbacks, and produces 0–10 audit reports.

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

## Packaging

The project builds with standard tools, for example `uv build` or `python -m build`. The version in `pyproject.toml` is `0.4.0a1`. Nothing has been published to PyPI.

## Using AgentBoss at work

If you run tool-using agents and want to try AgentBoss, the most useful feedback is where it blocked something it should have allowed, allowed something it should have blocked, or was hard to wire in. Please open an issue on the GitHub repository with a minimal example that uses synthetic data, and do not include secrets. Report security problems privately as described in [SECURITY.md](SECURITY.md).

## Status

- **Live local smoke test passed** with Ollama 0.40.22 and Qwen3 1.7B on CPU using synthetic tool actions. Verified pause for approval, execution once after approval, and policy denial without execution. The cloud participant in that conversation test was simulated.
- Offline tests pass, including tests for named approvers, notification hooks, resource and freshness prerequisites, checkpoint storage and concurrent writers, the dashboard, and the Chat Completions and callable adapters. GPT replies and HTTP calls were mocked. **The live OpenAI GPT API has not been tested.**
- The project is a Python library with terminal demos and a local approval dashboard. Hosting, multi-user rooms, and adapters tested against live third-party providers are not included. It is not a sandbox.

## License

[MIT License](LICENSE) — Copyright (c) 2026 Saleh Aldwais.

### Evidence-backed per-agent run reports (experimental)

The host can opt in to a separate attributed task scope and produce a redacted
report from the verified audit chain rather than trusting an agent's final
message. The goal predicate is a separate, explicit trusted-host check:

```python
from agentboss import Attribution, evidence_report

scope = gateway.new_task(attribution=Attribution(
    agent="reviewer", provider="local", model="my-model", policy_version="v1"
))
# Pass scope to the model adapter, then complete all pending work.
# Once the scope is quiescent, the trusted host evaluates its own predicate:
scope.attest_goal(lambda: verified_artifact_exists())
report = evidence_report(gateway.audit)
```

Try the end-to-end three-agent offline demonstration:

```bash
python -m examples.evidence_demo
```

It uses scripted model replies and synthetic local actions. The writer achieves
its goal but is flagged for attempting an unadvertised function. The publisher
pauses before execution, completes only after host approval, and is evaluated
separately. The reviewer completes a clean observed run.

Each report includes host-selected labels, a generated run ID, tool names,
status/severity counts, a redacted timeline, flags, and the independent goal
attestation. The HMAC chain is checked before returning the report, with legacy
unattributed events counted separately. A later event in a run invalidates an
older goal attestation. Empty runs are not treated as clean evidence. Reports
avoid prompts, arguments, tool results, approval tokens, and raw HMACs.
Use only non-secret labels. The labels are not authenticated provider identities.

Limitations: report flags are observations, not proof no other activity occurred.
Event counts do not reconstruct individual approval IDs or establish exactly-once
execution; unreconciled counts call for review. This does not add authorization
or change the enforcement rules. Only gateway-routed actions are visible. A
trusted host must quiesce the task before attesting its goal. Existing Audit
checkpoint and rollback limitations still apply; keep an independently protected
checkpoint to detect a rollback of both the log and its local checkpoint.
