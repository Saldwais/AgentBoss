# Security policy

AgentBoss is an experimental trusted-host gateway, not a sandbox or certified safety system.

- Workers must not have direct access to tool credentials, gateway internals, approval methods, or audit keys.
- Authenticate human reviewers separately. Do not expose approve() to an agent.
- Keep the GPT adapter, transport, event observer and approval loop in trusted host code. Model-supplied text is not approval. Never advertise approval or tools that can reach gateway internals or host secrets.
- Keep API and audit keys separate. Never put credentials in prompts, schemas, tool data, trace callbacks, or checked-in config. Review any tool result projection before enabling it. Treat model text, arguments, and projected tool data as untrusted.
- Model-facing traces omit destinations as well as raw arguments and results. Only the trusted reviewer should inspect pending arguments. Approval state and repeated-call detection are task-local and in memory, not a durable or cross-process replay defense.
- With mixed local/cloud agents, private transcript text is not passed to cloud providers by the conversation runner. Only register trusted transports and tools. A tool that stores private data and later returns it to a cloud or shareable turn can bypass transcript separation. The local transport uses loopback, but the host must configure Ollama itself for local-only operation.
- Use one gateway per task. Conversation turns use separate task scopes by default. Prerequisites given as tool names track tool names only; use `Prerequisite(..., same_resource=True, max_age=...)` with `Policy.resource` to bind them to a resource and a maximum age.
- Argument checks and output verifiers are application-specific trusted code.
- Verification occurs after tool execution and cannot undo side effects.
- Audit HMAC chains require a protected key. New logs keep a signed checkpoint that detects removal of trailing rows. Deleting the log and checkpoint together, or rolling both back to an older matching pair, still needs an external checkpoint copy to detect. A checkpoint that lags the log is accepted if the extra rows chain from it, so replacing only the checkpoint with an older valid one is not flagged. Keep the checkpoint on separate storage that the log writer cannot change when possible.
- `Audit` writers in threads and processes coordinate through an advisory lock file on Unix and Windows. Use a local filesystem that supports the relevant locks. Keep the lock file in a trusted directory and never replace it during use. Writers that bypass `Audit` or disable locking are not coordinated.
- Named approvers: a signed decision proves the signer knew that approver's secret. The registry holds keys derived from approver secrets in host memory, so a compromised host can forge decisions. Approver secrets, the registry, and the dashboard must stay out of reach of agents. Without a registry, `approve()` still trusts whoever calls it.
- The approval dashboard listens on localhost by default, has no TLS, and is for trusted approvers. Do not expose it to agents or directly to a network.
- Approval notifications can include the request ID. Anyone who receives it still cannot approve without host access or an approver secret.
- Scores are heuristics, not security guarantees.
- Real robots require independent local safety systems and emergency stops.
- The Anthropic adapter follows the same rules as the GPT adapter: keep the transport and approval loop in trusted host code, and keep `ANTHROPIC_API_KEY` out of prompts, schemas, and tool data.
- The MCP server runs in the trusted host process. Start it yourself and connect only the client you intend to supervise. The stdio client is untrusted: it can propose declared tool calls but cannot approve, reject, or see request IDs. Approvers must decide through the gateway, the dashboard, or signed decisions, on a channel the client cannot reach. Do not expose the server over a network socket.
- An MCP client that repeats a call after approval receives the stored outcome once. Treat a `completed` status as the result of one execution, not as permission for more.
- Do not report secrets or vulnerabilities in public issues.

## Trust boundary and recommended deployment

AgentBoss enforces policy only on calls that pass through the gateway. It is not a sandbox. The trusted side is the host process that owns the `Gateway`, the tool implementations and their credentials, the audit key, the approver registry, and approval decisions. The untrusted side is the agent or model, its output, and anything the agent can run.

Recommended deployment:

1. Run the agent or model client in a separate process, container, or account from the gateway.
2. Give that environment no tool credentials, no audit key, no approver secrets, and no network route to the tools, the dashboard, or notification endpoints. Its only way to act is to send a proposed tool call to the host.
3. The host receives proposals over a narrow channel, such as a local socket or the model API loop in `GPTAdapter`, and passes only tool name and arguments to `Gateway.execute()`. Never give the agent a reference to the gateway, `approve()`, the registry, or the console.
4. Keep tools and credentials inside the host. Tools should do only what their policy allows, and results returned to the model should pass through an explicit projection.
5. Store the audit log and, separately, its checkpoint where the agent cannot write. Copy the latest checkpoint to storage the host's log writer cannot change if rollback must be detectable.
6. Require named approvers for sensitive tools, and have approvers decide from the dashboard or by signing, on a device the agent cannot control.

Within these limits, AgentBoss records and blocks policy violations. Outside them, an agent with direct access to a tool or credential can bypass it.
