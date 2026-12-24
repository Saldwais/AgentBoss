# Security policy

AgentBoss is an experimental trusted-host gateway, not a sandbox or certified safety system.

- Workers must not have direct access to tool credentials, gateway internals, approval methods, or audit keys.
- Authenticate human reviewers separately. Do not expose approve() to an agent.
- Keep the GPT adapter, transport, event observer and approval loop in trusted host code. Model-supplied text is not approval. Never advertise approval or tools that can reach gateway internals or host secrets.
- Keep API and audit keys separate. Never put credentials in prompts, schemas, tool data, trace callbacks, or checked-in config. Review any tool result projection before enabling it. Treat model text, arguments, and projected tool data as untrusted.
- Model-facing traces omit destinations as well as raw arguments and results. Only the trusted reviewer should inspect pending arguments. Approval state and repeated-call detection are task-local and in memory, not a durable or cross-process replay defense.
- With mixed local/cloud agents, private transcript text is not passed to cloud providers by the conversation runner. Only register trusted transports and tools. A tool that stores private data and later returns it to a cloud or shareable turn can bypass transcript separation. The local transport uses loopback, but the host must configure Ollama itself for local-only operation.
- Use one gateway per task. Conversation turns use separate task scopes by default. Prerequisites currently track tool names, not specific resources or freshness.
- Argument checks and output verifiers are application-specific trusted code.
- Verification occurs after tool execution and cannot undo side effects.
- Audit HMAC chains require a protected key. New logs keep a signed checkpoint that detects removal of trailing rows, but deleting the log and checkpoint together, or rolling both back to an older matching pair, still needs an external checkpoint copy to detect. Keep the checkpoint where the log writer cannot change it when possible. Concurrent writers are unsupported.
- Scores are heuristics, not security guarantees.
- Real robots require independent local safety systems and emergency stops.
- Do not report secrets or vulnerabilities in public issues.
