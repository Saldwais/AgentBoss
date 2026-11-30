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

## Status

This repository contains a streamlined gateway implementation, seven unit tests, a scripted robot example, and CI configuration. It is not an exact copy of the earlier local v0.2 ZIP. GPT/Claude adapters, dashboard, cloud hosting, authenticated approval UI, production isolation, and live-model validation are not included.

## License

[MIT License](LICENSE) — Copyright (c) 2026 Saleh Aldwais.
