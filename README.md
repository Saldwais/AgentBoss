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

## Status

- **Live local smoke test passed** with Ollama 0.40.22 and Qwen3 1.7B on CPU using synthetic tool actions. Verified pause for approval, execution once after approval, and policy denial without execution. The cloud participant in that conversation test was simulated.
- **88 offline tests passed** (35 from the preview plus tests for the changes above). GPT replies and HTTP calls were mocked. **The live OpenAI GPT API has not been tested.**
- The preview is a Python library with a single-user terminal demo. Other cloud-provider integrations, a dashboard, hosting, multi-user rooms, and authenticated approval are not included.

## License

[MIT License](LICENSE) — Copyright (c) 2026 Saleh Aldwais.
