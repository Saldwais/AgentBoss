# AgentBoss

**Trust the process, not just the result.**

AgentBoss is an experimental Python supervision gateway for tool-using AI agents. It checks proposed actions before invoking registered tools, supports trusted-host approval, verifies outputs with application-defined callbacks, and produces 0–10 audit reports.

## Quick start

Requires Python 3.10 or newer.

```bash
git clone https://github.com/Saldwais/AgentBoss.git
cd AgentBoss
python -m pip install -e .
python -m unittest discover -v
python examples/robot.py
python -m examples.gpt_tool_calling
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

## Status

This repository contains the gateway, a GPT Responses adapter, scripted examples, offline tests, and CI. The GPT tests use scripted responses and mocked HTTP. They verify the host controls and protocol handling, not behavior of a live model. Claude integration, dashboard, cloud hosting, an authenticated approval UI, production isolation, and live-model validation are not included.

## License

[MIT License](LICENSE) — Copyright (c) 2026 Saleh Aldwais.
