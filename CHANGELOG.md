# Release notes

## 0.3.0-alpha.1 — Developer preview

AgentBoss is a free, MIT-licensed Python gateway for supervising tool-using agents. A successful task does not erase an earlier policy violation. The robot simulation in the quick start demonstrates that distinction.

- Route model-proposed tool calls through host-defined rules. Green records a successful tool call, amber pauses for trusted-host approval, and red records a block or failure.
- Run a local Ollama agent and an optional GPT agent in the same terminal conversation. Local turns are private by default. Only explicitly shareable local turns contribute their text to cloud context.
- Review the host's decisions in an HMAC-chained audit log without exposing raw tool arguments or results in the log.

**Verified:** 35 offline tests passed. A live smoke test on CPU with Ollama 0.40.22 and Qwen3 1.7B verified approval, single execution after approval, and blocking before execution. Its cloud participant was simulated. The live OpenAI GPT API has not been tested.

**Scope:** This developer preview is not a hosted service, multi-user chat product, sandbox, or production security boundary. Optional GPT usage requires the operator's own API credentials.
