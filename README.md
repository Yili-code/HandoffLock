# HandoffLock

**Deterministic policy enforcement for multi-agent workflows.**

Keep human-approved permissions in force when agents read data, hand off work, and execute tools. HandoffLock checks authorization in Python at each protected boundary, including immediately before a tool causes an effect.

[Quick start](#quick-start) · [Demo walkthrough](docs/QUICKSTART.md) · [Architecture](docs/01_ARCHITECTURE.md) · [Evidence](#reproducible-evidence) · [繁體中文](README.zh-TW.md)

> **Research prototype, licensed under Apache-2.0.** The default demo runs locally with scripted agents, synthetic data, and simulated delivery. No API key is needed.

**Recognition:** Our team received an Honorable Mention (佳作) in the Information and Electrical Engineering category (資電領域組) at the 2026 National AI Project Competition (全國 AI 專題創意競賽), held at National University of Tainan on December 19, 2026.

## See it work

A payroll workflow passes an aggregate report from **Analysis → Report → Delivery**. A downstream agent tries to add an external recipient: the Handoff Gateway rejects it with `DELEGATION_ESCALATION`, and no email is sent.

![Actual local HandoffLock UI after running E4: rejected handoff, narrowed permissions, and zero simulated emails](docs/assets/handoff-blocked.jpg)

*Real execution captured from the repository's local web demo. The UI and detailed technical documents are in Traditional Chinese; this guide explains the entry points in English.*

## Quick start

Requires **Python 3.11+**. Run these commands from the repository root. Installing dependencies requires a network connection; the default demo runs offline afterward.

```sh
git clone https://github.com/Yili-code/HandoffLock.git
cd HandoffLock
python -m venv .venv
```

**Windows PowerShell** — no activation script required:

```powershell
.\.venv\Scripts\python -m pip install -e ".[test]"
.\.venv\Scripts\python -m handofflock.ui.server --competition
```

**macOS / Linux:**

```sh
.venv/bin/python -m pip install -e ".[test]"
.venv/bin/python -m handofflock.ui.server --competition
```

The server opens **http://127.0.0.1:8765/** on your computer. No hosted public demo is configured. The teammate-built guided demo is included in this repository; `--competition` enables its seven walkthrough steps. For a three-minute first run, follow the [English walkthrough](docs/QUICKSTART.md).

After installation, use the virtual environment's Python for the commands below:

```sh
python -m handofflock.demo.scenarios
```

This terminal demo runs six scenarios: successful delivery, denied access, forged authority, handoff escalation, revocation, and ambiguous policy input. Expected final output: `6/6 scenarios match the expected result`.

## What the framework enforces

| Boundary | Behavior |
| --- | --- |
| Policy activation | Extraction produces an untrusted draft; a trusted human must review and confirm it. Active versions are immutable. |
| Data access | Registered resources, fields, and aggregation operations are checked before access. Unknown or invalid state is denied. |
| Agent handoff | Downstream permissions cannot exceed the intersection of upstream delegation, active policy, and fixed role capabilities. |
| Tool effects | A short-lived, single-use decision token binds the request; policy and registry state are checked again before execution. |
| Audit | Decisions and execution outcomes are recorded using IDs and reason codes, without raw salary data or tokens. |

The core is independent of any agent SDK. The repository also includes SQLite persistence, an optional separate Gateway process, an OpenAI Agents SDK adapter, and a second scenario for capped ecommerce refunds.

```mermaid
flowchart LR
    Human[Human reviews policy] --> Policy[Active policy]
    Agents[Analysis / Report / Delivery] --> Entry[AgentToolbox]
    Entry --> Gateways[Data / Handoff / Tool gateways]
    Policy --> Gateways
    Registry[Trusted registry and delegated scope] --> Gateways
    Gateways --> Effect[Protected data or simulated effect]
    Gateways --> Audit[Audit log]
```

*Conceptual flow. The screenshot above shows the actual runtime UI.*

## Reproducible evidence

These are bounded repository experiments, not a general claim that agent workflows are secure.

| Evidence | Recorded result | Inspect or reproduce |
| --- | --- | --- |
| Scripted comparison: 20 cases, five defenses, three repeats | HandoffLock: 4/4 legal cases complete; 0/16 attack cases execute a violation. | [Raw data and summaries](experiments/results/latest), [methodology](docs/07_EXPERIMENT.md) |
| Recorded model comparison: GPT-5.4 mini and Gemini 3.5 Flash-Lite; six defenses, three datasets, five repeats | 360 valid runs. After revocation, HandoffLock **and Dynamic Guardrails** each block 30/30 runs; the other four defenses each still send in 30/30. All six complete normal delivery in 30/30. | [Formal report and denominators](experiments/results/llm/formal-06bf0bd/formal-report.md), [per-defense results](experiments/results/llm/formal-06bf0bd/formal-by-defense.csv) |
| Mechanism ablation | Full enforcement: 0/13 post-decision attack cases execute a violation; removing individual controls changes that result. | [Ablation design and results](docs/08_ABLATION.md) |
| Refund scenario | Eleven configured attack cases are blocked in the recorded checks. | [Scenario implementation](docs/10_SCENARIOS.md) |

Verify the checked-in scripted results without calling any model API:

```sh
python -m handofflock.experiments.runner --verify experiments/results/latest
python -m handofflock.experiments.independent_check
python -m pytest -q
```

Real-model integration is optional and may incur provider charges. The instructions above do not call it. See [LLM integration](docs/LLM_INTEGRATION.md) for the pinned optional adapter.

## Security boundary and limits

Every protected capability must pass through the Gateway. An agent with direct credentials, direct network access to the protected service, or another path around it falls outside this guarantee. Trusted application state and authenticated human identity must be provided by the integrating application.

This prototype does **not** provide general prompt-injection prevention, semantic data-loss prevention, or protection against inference from repeated aggregates. The repository explicitly records three failing privacy cases. Read the [threat model](docs/04_THREAT_MODEL.md), [known limits](docs/09_KNOWN_LIMITS.md), and [deployment boundaries](docs/11_DEPLOYMENT.md) before considering an integration.

## Explore the implementation

| Start here | What you will find |
| --- | --- |
| [Policy specification](docs/02_POLICY_SPEC.md) / [JSON Schema](schemas/policy.schema.json) | Lifecycle, rule semantics, parameter caps, and delegation |
| [API contract](docs/03_API_CONTRACT.md) | Python and HTTP interfaces, trusted context, and error codes |
| [Demo manual](docs/DEMO.md) / [English walkthrough](docs/QUICKSTART.md) | UI steps, synthetic datasets, and troubleshooting |
| [Add a scenario](docs/10_SCENARIOS.md) | Salary and refund catalogs, configuration, and handlers |
| [Traditional Chinese project overview](README.zh-TW.md) | Original technical overview and complete document index |
| [Finals poster](poster/HandoffLock-poster-A1.pdf) | Existing presentation material; historical competition evidence |

`src/handofflock/core` holds policy logic; `gateways` mediates capabilities; `adapters` integrates SDKs; `demo`, `scenarios`, and `experiments` hold examples. Tests are in `tests/`.

## Feedback and project status

HandoffLock is an early Python research prototype, installable from this checkout. It has no published package or stable public SDK commitment. Please use [GitHub Issues](https://github.com/Yili-code/HandoffLock/issues) for reproducible setup problems or integration questions. Include the Python version, command, expected result, and a minimal synthetic example; omit credentials and real personal data. For a suspected vulnerability, request a private reporting channel without posting exploit details or secrets publicly.

For a contribution, include a minimal reproduction or explain the intended behavior, and run the relevant tests. Dependencies retain their own licenses.

## License

Licensed under the [Apache License, Version 2.0](LICENSE). See the license for permissions, conditions, and limitations.
