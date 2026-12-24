# Release notes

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
