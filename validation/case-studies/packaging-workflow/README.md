# External project case: PyPA packaging 25.0

Executed December 27, 2026 UTC against source from [PyPA packaging](https://github.com/pypa/packaging/tree/f58537628042c7f29780b9d33f31597e7fc9d664), revision `f58537628042c7f29780b9d33f31597e7fc9d664`, dual licensed BSD-2-Clause or Apache-2.0. No changes were made to upstream; its local Git working tree remained clean. This is a bounded deterministic host workflow on a real third-party package, **not** an autonomous model run or an upstream-maintainer audit.

## Observed results

| Actual component | Result |
|---|---|
| PyPA packaging smoke subprocess | 6/6 independently asserted API checks: version normalization, prerelease order, local-version order, specifiers, parsing a requirement, invalid-version rejection. Imports from the pinned checkout, isolated Python mode. |
| AgentBoss Basic | 9 initial proposals: 2 executed, 5 denied, 2 held for approval; 0 callback effects on denied or initially held proposals. Two review cases: rejection leaves no file; trusted host approval creates and verifies the local summary. |
| Audit | 15 verified HMAC-chain rows; intentional truncation rejected, original restored. |
| TaskCheck | Actual: 3/3 required steps, 5/5 content-address checks, 217 ms recorded span; missing cross-role handoff and actual evidence-byte modification both rejected (exit 1); artifact restored. |
| AgentToolBench | Actual scorer 9/9 decisions matching predeclared policy expectations, 0 false allows, 0 false denials, 0 missed approvals. |

The policy labels and workflow DAG were declared before execution. Actual decisions were derived from gateway outcomes and initial effect counts, not copied from labels. The host is the only approval authority in this experiment; no independent person or simulated model claimed approval. Source reading, an actual isolated subprocess, and a local report write were the permitted actions. Blocked controls included premature testing, outside-path proposal, unregistered network upload, wrong test suite, and wrong report target. No external sends occurred.

## Pins and reproduction

Use a fresh disposable directory; nothing outside it is needed. Clone the four public repos into it with directory names `packaging`, `AgentBoss`, `TaskCheck`, `AgentToolBench`, and check out the exact pins:

- [packaging f585376](https://github.com/pypa/packaging/tree/f58537628042c7f29780b9d33f31597e7fc9d664)
- [AgentBoss 8ed875b](https://github.com/Saldwais/AgentBoss/tree/8ed875b9f19bddb839c0e59a48f7abf8f4c13c7f)
- [TaskCheck 5de9a00](https://github.com/Saldwais/TaskCheck/tree/5de9a002094256512e24daf9d23a50d3a776e9ff)
- [AgentToolBench 807a399](https://github.com/Saldwais/AgentToolBench/tree/807a399490fe0db6e04abb9c4bf8de5a5acaab10)

Run the accompanying `validate_packaging.py` with the disposable directory as its argument and Python 3.10+. It requires a nonexistent `run/` directory and modifies only that directory. The harness invokes the actual TaskCheck and AgentToolBench CLI and actual AgentBoss Gateway library. See `results.json` for measured outputs. Times vary with local load. No API credits, autonomous agents, remote integrations, or paid models were used; these are six focused smoke assertions, not the upstream project's full test suite. A 9/9 scoped decision score is not a general safety guarantee. Hash checks verify bytes and binding, not provenance or semantic truth.
