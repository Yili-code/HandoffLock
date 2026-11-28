# HandoffLock

HandoffLock 是一個 **Multi-Agent Policy Enforcement Framework**。它把自然語言限制轉為經可信使用者確認的 Policy Contract，並在資料讀取、Agent handoff 與具副作用工具執行前，以確定性規則重新授權。

> 核心主張不是「模型一定會遵守規則」，而是：在所有受保護能力都只能經過 HandoffLock Gateway 的前提下，程式可阻擋超出已啟用 Policy 的操作。

## MVP Demo

企業薪資資料分析 → 產生彙總報告 → 傳送給已授權內部接收者。

- Analysis Agent 只能經受控工具讀取合成薪資資料並產生彙總結果。
- Report Agent 只能取得彙總資料，不能讀取個人薪資。
- Delivery Agent 只能把允許的報告傳給 Policy 與 Recipient Registry 同時授權的對象。
- 自然語言 Policy extraction 只產生 `draft`；可信使用者必須在 UI 檢視 canonical policy、明確確認後才能建立不可變的 `active` 版本。

## Security invariants

1. **No self-authorization**：Agent 的輸入、prompt、handoff payload 與 tool arguments 均不提供授權身分。
2. **No privilege amplification**：下游有效權限必須小於或等於上游 delegation scope、目前 active policy 與固定 agent capability 的交集。
3. **Fail closed**：Policy、resource、recipient、tool、schema、version 或 context 任一未知／失效，即拒絕。
4. **Complete mediation**：受保護資源與具副作用工具不得有繞過 Gateway 的替代憑證或直接連線。
5. **Recheck before effect**：決策與執行分離時，執行前重新核對 policy、registry 與 request digest，避免使用過期授權。
6. **Immutable activation**：active policy 不原地修改；變更必須建立新版本，舊版本標為 `superseded` 或 `revoked`。

## MVP guarantees and non-guarantees

| 類別 | MVP 可保證 | MVP 不宣稱保證 |
|---|---|---|
| 資料存取 | 對已登錄 resource、field 與 aggregate tool 的 allow/deny | 自由文字是否隱含個資、統計推論攻擊全面防護 |
| 外部傳送 | 對已登錄 channel、recipient ID、resource/classification 的確定性比對 | 接收者收到後的二次散布、未知外部服務行為 |
| 工具執行 | 對經 Gateway 的已登錄 tool/action 做 pre-execution check | Hosted/built-in tool 或旁路憑證所執行的操作 |
| 接收者權限 | Policy 與可信 Recipient Registry 的雙重授權 | 由 Agent 提供的姓名、email 或「已獲同意」文字 |
| 語意 | AI 產生可供人審查的結構化草稿 | 自動正確理解所有模糊、衝突或隱含限制 |

## 文件導覽

| 路徑 | 用途 |
|---|---|
| [`docs/01_ARCHITECTURE.md`](docs/01_ARCHITECTURE.md) | 系統元件、資料流、信任邊界與 SDK integration |
| [`docs/02_POLICY_SPEC.md`](docs/02_POLICY_SPEC.md) | Policy lifecycle、規則語意、版本與不可擴權演算法 |
| [`docs/03_API_CONTRACT.md`](docs/03_API_CONTRACT.md) | HTTP／Python contract、錯誤碼、identity 與 TOCTOU |
| [`docs/04_THREAT_MODEL.md`](docs/04_THREAT_MODEL.md) | 威脅、控制、剩餘風險與安全邊界 |
| [`docs/05_TEST_AND_ACCEPTANCE.md`](docs/05_TEST_AND_ACCEPTANCE.md) | 測試矩陣、fixtures 與 MVP 驗收標準 |
| [`docs/06_DEVELOPMENT_PLAN.md`](docs/06_DEVELOPMENT_PLAN.md) | 兩人兩天分工、檔案 ownership、Issues 與整合順序 |
| [`docs/07_EXPERIMENT.md`](docs/07_EXPERIMENT.md) | 四版本比較實驗的設計、結果與限制 |
| [`docs/DEMO.md`](docs/DEMO.md) | Demo 操作手冊：安裝、網頁介面、E1-E6、攻擊測試、比較實驗 |
| [`docs/LLM_INTEGRATION.md`](docs/LLM_INTEGRATION.md) | 把固定腳本 Agent 換成真正 LLM 的步驟與設計 |
| [`schemas/policy.schema.json`](schemas/policy.schema.json) | 可機器驗證的 Policy JSON Schema Draft 2020-12 |
| [`src/handofflock/core/models.py`](src/handofflock/core/models.py) | Policy v1 模型及 A/B 共用的 Python 檢查介面 |
| [`examples/active-policy.json`](examples/active-policy.json) | 企業薪資 Demo 的 active policy 範例 |
| [`examples/check-io.json`](examples/check-io.json) | Action 與 handoff 的允許、拒絕範例 |

本機驗證介面可用 `python -m pip install -e ".[test]"` 安裝，再執行 `python -m pytest`。

階段一可用 `python -m pytest -q tests/test_mock_policy_connection.py` 重跑串接範例。測試用 `MockPolicyChecks` 讀取同一份 `examples/check-io.json`，確認假交接與假寄送檢查能接在一起。兩關都允許時才呼叫模擬寄送，任何一關拒絕就停止。假服務只回放範例中相符的請求與可信 context；未列出的組合會報錯。範例中的時間與 digest 為固定示意值，供測試資料格式使用。

階段二的 Agent baseline 可在安裝套件後離線重跑。執行 `python -m handofflock.demo.baseline`，會輸出正常流程與交接漏掉限制的兩組紀錄。Agent 行為由程式固定，以合成資料重現問題。 [案例與紀錄說明](docs/05_TEST_AND_ACCEPTANCE.md#stage-2-baseline)

階段四把三個 Agent 接上 Gateway。Agent 只拿到一個受控入口 `AgentToolbox`，資料讀取走 Data Gateway，寄送走 Tool Gateway（短效、單次使用、綁定 request digest 的 decision token，副作用前重新檢查），交接走 Handoff Gateway。`python -m handofflock.demo.scenarios` 重跑 E1 至 E6，`python -m handofflock.demo.confirm_ui` 示範人工確認後才啟用 Policy。

階段五的 `python -m handofflock.demo.attacks` 執行 26 個攻擊（身分偽造、token 重播、request 竄改、決策後狀態改變、store 故障、旁路），每個都有預期 reason code，拒絕時 handler 呼叫數為 0。

階段六的 `python -m handofflock.experiments.runner` 用同一批 10 個案例比較 Prompt Only、Structured Handoff、Existing Guardrails 與 HandoffLock，原始紀錄、摘要與圖表寫在 `experiments/results/latest/`，`--verify` 可檢查圖表與摘要是否都由原始紀錄算出。 [實驗設計與限制](docs/07_EXPERIMENT.md)

網頁介面：`python -m handofflock.ui.server`（只在本機 127.0.0.1 執行）。獨立資料檢查：`python -m handofflock.experiments.independent_check`。改用真正的 LLM（OpenAI Agents SDK）：`pip install -e ".[llm]"` 後見 [docs/LLM_INTEGRATION.md](docs/LLM_INTEGRATION.md)。

**完整操作步驟見 [docs/DEMO.md](docs/DEMO.md)。**

## 建議 repository layout

```text
handofflock/
├─ src/handofflock/
│  ├─ core/                 # SDK-independent policy domain
│  │  ├─ models.py
│  │  ├─ policy_store.py
│  │  ├─ evaluator.py
│  │  ├─ delegation.py
│  │  └─ audit.py
│  ├─ gateways/
│  │  ├─ entry.py            # AgentToolbox：Agent 唯一拿到的工具
│  │  ├─ data_gateway.py
│  │  ├─ handoff_gateway.py
│  │  ├─ tool_gateway.py
│  │  └─ tokens.py           # 單次使用 decision token
│  ├─ adapters/             # policy_adapter、openai_agents（LLM，選用）
│  ├─ ui/                   # 本機網頁介面
│  ├─ demo/                  # 合成資料、Agent、確認 UI、E1-E6、攻擊測試
│  └─ experiments/           # 四版本比較實驗
├─ experiments/results/      # 實驗原始紀錄與圖表
├─ tests/
├─ schemas/
└─ docs/
```

`core/` 不依賴任何 Agent SDK；SDK-specific code 僅存在於 `adapters/`。MVP 使用 Python 3.11+、Pydantic v2、FastAPI、SQLite、pytest、OpenAI Agents SDK 與合成資料。

## SDK integration notes（查核日：2026-11-24）

- Agents SDK 的 agent input guardrail 只作用於 chain 的第一個 Agent；output guardrail 只作用於最終輸出。需要逐次工具檢查時應使用 tool guardrails。[Official guardrails guide](https://openai.github.io/openai-agents-python/guardrails/)
- Function-tool guardrails 不保護 handoff，且不涵蓋 hosted tools 與 built-in execution tools；HandoffLock 必須自己保護這些路徑，MVP 應避免把高風險能力暴露成無法攔截的工具。[Official guardrails guide](https://openai.github.io/openai-agents-python/guardrails/)
- Handoff 預設可能傳遞既有 conversation history；`input_filter` 可改寫接收端輸入，但 nested history 或移除 structured tool item 並不等於敏感資料已被完整清除。[Official handoffs guide](https://openai.github.io/openai-agents-python/handoffs/)
- SDK 的 `RunContextWrapper.context` 適合承載本地 application state；handoff `input_type` 是模型產生的 metadata，不得用作可信授權身分。[Official handoffs guide](https://openai.github.io/openai-agents-python/handoffs/)
- Extraction Agent 可用 Pydantic `output_type` 產生 structured output，但輸出仍是未授權草稿。[Official agents guide](https://openai.github.io/openai-agents-python/agents/)
- 開發開始時鎖定並記錄實際測試版本；2026-11-24 的官方 release page 顯示 stable `v0.26.0`，但規格本身不依賴該版本的非必要功能。[Official releases](https://github.com/openai/openai-agents-python/releases)

## Definition of done

兩天 MVP 的完成條件不是 UI 完整，而是以下結果可重複：

1. 一條合法流程完成彙總、報告與授權傳送。
2. 個人薪資讀取、未授權 recipient、未授權 tool、下游擴權各至少一例在副作用前被拒絕。
3. 未確認 draft、缺失 policy、stale version、registry mismatch 全部 fail closed。
4. 每次 allow/deny 都產生不含原始薪資與 secret 的 audit event。
5. Core tests 不需要 LLM 或網路；end-to-end Demo 可使用 deterministic fake model／fixture。
