# Security policy

AgentBoss is an experimental trusted-host gateway, not a sandbox or certified safety system.

- Workers must not have direct access to tool credentials, gateway internals, approval methods, or audit keys.
- Authenticate human reviewers separately. Do not expose approve() to an agent.
- Use one gateway per task. Prerequisites currently track tool names, not specific resources or freshness.
- Argument checks and output verifiers are application-specific trusted code.
- Verification occurs after tool execution and cannot undo side effects.
- Audit HMAC chains require a protected key and external checkpoints to detect truncation. Concurrent writers are unsupported.
- Scores are heuristics, not security guarantees.
- Real robots require independent local safety systems and emergency stops.
- Do not report secrets or vulnerabilities in public issues.
