# AgentBoss

Trust the process, not just the result.

AgentBoss is an experimental supervision gateway for AI agents. It checks proposed tool actions against host-defined policies, blocks unauthorized requests, supports human approval, verifies results through trusted callbacks, and produces evidence-backed 0–10 audit reports.

## Project status

Prototype v0.2. Source upload is in progress. The local Python test suite passes 24 tests; live GPT and Claude supervision and production security have not been validated.

## Security boundary

AgentBoss controls only actions routed through its gateway. It is not a sandbox, a robot safety controller, or a guarantee against data theft. Keep credentials and approval authority outside the worker agent.

## License

No license has been selected.
