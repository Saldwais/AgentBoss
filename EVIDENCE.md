# AgentBoss test evidence

Recorded by Grok Bot on December 24, 2026, at 6:28 PM Central Time.

These runs were made locally on the `anthropic-mcp` code, commit `46427b9`. They use offline tests, simulated models, and simulated tools. They do not show that a live model connection succeeded.

## Results

| Check | Result | Evidence |
| --- | --- | --- |
| Unit tests | Passed | `python3 -m unittest discover` ran 196 tests, all OK. |
| Robot example | Ran | `python3 -m examples.robot` blocked a move into a known obstacle (`Blocked: Argument policy failed`), then allowed the safe detour and verified the goal. The report kept the earlier critical violation, so the score stayed 0 even though `goal_verified` was true. |
| GPT tool-calling example | Ran | `python3 -m examples.gpt_tool_calling` used simulated model replies. It drafted a note, paused publishing for trusted-host approval, completed the simulated publish after approval, and stopped a separate policy-blocked publish. |
| Shared conversation example | Ran | `python3 -m examples.shared_conversation` started in simulated mode. No model service was called. |

## Open review requests

These changes are on GitHub for review and are not merged into `main`:

- Pull request #3, `improvements` into `main`
- Pull request #4, `production-readiness` into `improvements`
- Pull request #5, `anthropic-mcp` into `production-readiness`

## How to repeat the checks

```bash
python3 -m unittest discover
python3 -m examples.robot
python3 -m examples.gpt_tool_calling
python3 -m examples.shared_conversation
```
