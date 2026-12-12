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

The adapter accepts a `respond(**request)` callable returning a Responses API JSON object. It accepts only one function call per response, rejects repeat call IDs within the task, and bounds the number of model requests. A new call ID is not proof of a new business operation, so use tool-specific idempotency where necessary. Only a completion status goes back to the model by default. Add a host-written `GPTTool(..., model_output=...)` projection only for data safe to disclose. Argument schemas support required scalar `string`, `integer`, `number`, and `boolean` fields. Application-specific constraints belong in `Policy.checks`.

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

## Status

- **Live local smoke test passed** with Ollama 0.40.22 and Qwen3 1.7B on CPU using synthetic tool actions. Verified pause for approval, execution once after approval, and policy denial without execution. The cloud participant in that conversation test was simulated.
- **35 offline tests passed.** GPT replies and HTTP calls were mocked. **The live OpenAI GPT API has not been tested.**
- The preview is a Python library with a single-user terminal demo. Other cloud-provider integrations, a dashboard, hosting, multi-user rooms, and authenticated approval are not included.

## License

[MIT License](LICENSE) — Copyright (c) 2026 Saleh Aldwais.
