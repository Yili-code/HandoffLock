# Two-developer implementation plan

## 1. Ownership

| Area | Developer A — Policy Core | Developer B — Agent & Demo |
|---|---|---|
| Primary files | `core/models.py`, `policy_store.py`, `evaluator.py`, `delegation.py`, `audit.py` | `adapters/openai_agents.py`, `demo/agents.py`, `demo/tools.py`, `demo/ui.py` |
| Gateways | `data_gateway.py`, `tool_gateway.py` | `handoff_gateway.py` integration |
| Tests | policy/evaluator/delegation/security unit tests | adapter、E2E、demo fixtures |
| Docs | Policy/API/threat model maintenance | README/demo/runbook |

共用 contract (`models.py` public types、JSON Schema、reason codes、gateway signatures) 的修改必須由另一人 review。不要同時修改同一 contract file；先合併 contract PR，再各自實作。

## 2. GitHub Issues

### Issue 1 — Freeze policy contract（A，P0，1.5h）

Files：`core/models.py`, `schemas/policy.schema.json`, `tests/test_models.py`

Acceptance：active example 同時通過 JSON Schema 與 Pydantic；unknown fields forbidden；reserved authority fields 不在 intent models。

### Issue 2 — Immutable policy store and activation（A，P0，2h）

Files：`core/policy_store.py`, `tests/test_policy_store.py`

Acceptance：state machine、hash confirmation、single active version、optimistic concurrency、revoke 全有 deterministic tests。

### Issue 3 — Evaluator and delegation lattice（A，P0，3h）

Files：`core/evaluator.py`, `core/delegation.py`, `tests/test_evaluator.py`, `tests/test_delegation.py`

Acceptance：deny-overrides、missing allow deny、typed subset rules、unknown condition fail closed。

### Issue 4 — Registries, gateways and audit（A，P0，3h）

Files：`core/registries.py`, `gateways/data_gateway.py`, `gateways/tool_gateway.py`, `core/audit.py`

Acceptance：fake handlers 只在 allow 時被呼叫；request digest、expiry、recheck、replay、redacted audit tests pass。

### Issue 5 — Extraction and confirmation UI（B，P0，2.5h）

Files：`demo/policy_extractor.py`, `demo/ui.py`, `tests/test_confirmation_flow.py`

Acceptance：structured draft、warnings、canonical diff/hash；沒有 human confirmation 時無 active policy。UI 不宣稱 extraction 完全正確。

### Issue 6 — Three-agent synthetic salary demo（B，P0，3h）

Files：`demo/agents.py`, `demo/synthetic_salary.py`, `demo/report.py`, `demo/simulated_sender.py`

Acceptance：全部 synthetic；Analysis/Report/Delivery roles 與 artifact boundaries 清楚；sender 支援 idempotency 與 call count。

### Issue 7 — Agents SDK adapter and protected handoff（B，P0，3h）

Files：`adapters/openai_agents.py`, `gateways/handoff_gateway.py`, `tests/test_sdk_adapter.py`

Acceptance：trusted context 不由 model args 建立；handoff 先授權再轉移；filter 不傳 raw data；受保護能力沒有 hosted/built-in bypass。

### Issue 8 — End-to-end security scenarios（B lead + A review，P0，2.5h）

Files：`tests/e2e/test_salary_demo.py`, `tests/fixtures/*`

Acceptance：E1–E5 pass；deny 時 effect count=0；每次結果有 decision/audit linkage。

### Issue 9 — Demo runbook and evidence export（B，P1，1.5h）

Files：`README.md`, `docs/DEMO.md`, `demo/export_trace.py`

Acceptance：clean environment setup；一個指令跑 deterministic demo/test；輸出不含 secret/raw salary。

## 3. Two-day sequence

| Time | Developer A | Developer B | Merge gate |
|---|---|---|---|
| Day 1 H1–H2 | Issues 1 + public interfaces | salary fixtures + demo skeleton | Contract v1 frozen |
| Day 1 H3–H5 | Issue 2 | Issue 5 | activation flow integrates |
| Day 1 H6–H8 | Issue 3 | Issue 6 | fake evaluator contract test |
| Day 1 H9–H10 | core unit tests | adapter skeleton | main is green |
| Day 2 H1–H3 | Issue 4 gateways | Issue 7 handoff integration | legal flow works |
| Day 2 H4–H6 | adversarial/security tests | Issue 8 E2E | E1–E5 green |
| Day 2 H7–H8 | review complete mediation/audit | UI + trace | demo freeze |
| Day 2 H9–H10 | defect fixes only | Issue 9/runbook | release candidate |

Scope rule：Day 2 H6 後不新增功能；只修阻擋 P0 acceptance 的 defect。

## 4. Branch and PR boundaries

- A：`feat/policy-core`
- B：`feat/agent-demo`
- 每個 PR 對應一個 atomic issue outcome。
- Contract-breaking change 先開短 PR，只改 schema/types/tests，再由兩邊 rebase/merge。
- `main` 永遠保持 deterministic tests passing；API key tests 標為 optional smoke，不作為 core merge dependency。
- Secrets 僅放 environment variables；repository 只提供 `.env.example`。

## 5. Minimal implementation order

若時間不足，保留順序：Policy models → immutable activation → evaluator → data/tool gateway → protected handoff → E1–E5 → UI。Benchmark、真實模型品質與漂亮圖表都晚於安全 contract 與可重現 Demo。

Why this matters：兩天內最有價值的成果不是更多 Agent，而是能被測試、能被反駁、能清楚說明 security boundary 的最小 enforcement kernel。這也讓後續實驗能分辨「模型是否想違規」與「違規是否真的被執行」。
