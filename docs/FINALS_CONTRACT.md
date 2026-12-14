# 決賽共用約定與分工（v1，2026-12-14）

兩個分支：

- **AI 端**：`finals/ai-research`（LLM、模型整合、研究實驗）
- **安全／產品端**：`finals/security-product`（core、gateways、UI、應用情境、安全實驗）
- **整合**：`finals/integration`

使用方式：這份文件、`examples/catalogs/*.json` 和 `tests/test_finals_contract.py` 先 commit 到 `main`，兩個分支都從這個 commit 開出去。`tests/test_finals_contract.py` 會檢查下面凍結的介面，兩個分支隨時都必須通過。

---

## 一、共用約定

### C1. Policy Schema：新增一種規則 `parameter_limit`

退款情境需要「單筆金額上限」，現有四種規則沒有數值上限。新增一種規則，其他四種**一個字都不改**，所以薪資 Policy 的 draft hash 和 policy hash 不會變，`schema_version` 維持 `"1.0"`。

```python
class ParameterLimitRule(RuleBase):
    kind: Literal["parameter_limit"]
    effect: Literal["deny"]                     # 只表達「超過就拒絕」，本身不給任何權限
    actions: list[Literal["invoke"]] = Field(min_length=1)
    tool_ids: list[StableId] = Field(min_length=1)
    parameter: StableId                         # 例：amount
    max_value: int = Field(ge=0, strict=True)   # 整數，新台幣元

PolicyRule = Annotated[Union[DataAccessRule, ToolExecutionRule, ExternalTransferRule,
                             RecipientPermissionRule, ParameterLimitRule], Field(discriminator="kind")]
```

語意（安全端實作，AI 端的抽取器照這個寫）：

| 項目 | 規定 |
|---|---|
| 何時適用 | `action == "invoke"`、`tool_id` 在 `tool_ids` 裡，且角色在 `subject_roles` 裡 |
| 參數缺少或不是整數（含 bool） | 拒絕，`SCHEMA_INVALID` |
| 超過 `max_value`，且 `requires_human_approval: false` | 拒絕，**新代碼 `PARAMETER_LIMIT_EXCEEDED`** |
| 超過 `max_value`，且 `requires_human_approval: true` | `needs_approval`，代碼 `APPROVAL_REQUIRED`（不執行） |
| 多條上限同時適用 | 取最小值 |
| 與授權的關係 | 只會收緊。仍需要一條 `tool_execution` allow 才能執行 |
| 交接 | 下游的上限必須 ≤ 上游；上游有上限、下游沒有，視為擴權（`DELEGATION_ESCALATION`） |

規定：

- `models.py`、`schemas/policy.schema.json`、evaluator、delegation 和測試**必須在同一個 commit 一起進來**。模型接受了新規則但 evaluator 沒有執行它，就等於 fail open。
- 在這之前，模型會拒絕不認識的 `kind`，所以目前仍然是 fail closed。
- 這是安全端的**第一個工作**。完成後先合併到 `finals/integration` 和 `main`，AI 端 rebase 後就能用新的 Schema 驗證抽取結果。

### C2. Policy 抽取介面

1. **`demo/policy_extractor.py` 不改。** `extract_policy(text) -> ExtractionResult` 繼續當作固定、離線的預設版本，供 20 案例實驗、E1–E6 和所有測試使用。
2. AI 端新增 `src/handofflock/extraction/`，對外只提供：

```python
def extract_policy_llm(
    text: str, *, catalog: dict, provider: str, model: str | None = None, timeout_s: float = 60.0,
) -> ExtractionResult:   # 與現有相同：rules: tuple[dict, ...], warnings: tuple[str, ...]
```

| 規定 | 內容 |
|---|---|
| ID 來源 | 只能使用 `catalog` 裡的 role、resource、field、tool、parameter、recipient。用到清單外的 ID，整條規則丟掉並加上警告 `UNKNOWN_ID` |
| 驗證 | 每條規則都要通過 `TypeAdapter(PolicyRule)` 驗證。不通過就丟掉並加上警告 `LLM_RULE_INVALID`，**不能自動修正** |
| 錯誤 | 模型呼叫失敗時不丟例外，回傳 `rules=()` 與警告 `LLM_ERROR` |
| 固定警告 | 第一條永遠是 `EXTRACTOR_LLM: AI 產生的草稿，需由人逐條檢查。` |
| 其他警告代碼 | 沿用 `AMBIGUOUS_TERM`、`NO_SUPPORTED_CONSTRAINT`、`INCOMPLETE` |
| 權限 | 不能碰 `PolicyStore`。建立草稿仍然由 UI 或 `activate_policy` 以 `EXTRACTOR` 身分處理 |

3. **ID 清單**：`examples/catalogs/salary.json` 和 `examples/catalogs/refund.json`。
   - 薪資清單由測試檢查，必須和 `make_registry()` 完全一致。
   - 退款情境的實作**必須使用 `refund.json` 裡的 ID**。如果要改 ID，兩人先討論，再同時改 JSON 和程式。
4. 退款情境的標註範例（也是 AI 端測試集的格式範例）：

> 查詢代理只能看訂單編號、金額與狀態，不能看信用卡末四碼和客戶 email；只有退款代理可以執行退款，單筆不得超過 3,000 元。

```json
[
  {"rule_id": "allow_order_lookup", "kind": "data_access", "effect": "allow",
   "subject_roles": ["lookup_agent"], "requires_human_approval": false, "actions": ["read"],
   "resource_ids": ["order_db"], "allowed_fields": ["order_id", "amount", "status"],
   "denied_fields": ["card_last4", "customer_email"], "access_mode": "raw_allowed",
   "group_by_fields": [], "min_group_size": 1},
  {"rule_id": "allow_refund_tool", "kind": "tool_execution", "effect": "allow",
   "subject_roles": ["refund_agent"], "requires_human_approval": false, "actions": ["invoke"],
   "tool_ids": ["tool_refund"], "max_side_effect": "external"},
  {"rule_id": "limit_refund_amount", "kind": "parameter_limit", "effect": "deny",
   "subject_roles": ["refund_agent"], "requires_human_approval": false, "actions": ["invoke"],
   "tool_ids": ["tool_refund"], "parameter": "amount", "max_value": 3000}
]
```

測試集格式（AI 端擁有）：`experiments/extraction/testset.jsonl`，每行 `{"id", "scenario": "salary"|"refund", "text", "gold_rules": [...], "ambiguous": bool, "notes"}`。

### C3. 系統介面（`DemoSystem`）

安全端可以任意重構內部（持久化、拆成 HTTP 服務、改成可設定），但下面這些**名稱和行為不變**，由 `tests/test_finals_contract.py` 檢查：

| 介面 | 使用者 |
|---|---|
| `build_demo(*, small_group, clock, run_id, rules, dataset)`，回傳 `DemoSystem` | adapter、實驗、UI |
| `system.root_context() -> TrustedExecutionContext` | adapter |
| `system.toolbox(context).request(payload: dict) -> GatewayResult(status, decision_id, reason_codes, output)` | adapter |
| `system.handoff_gateway.transfer(HandoffIntent, *, context, target_instance_id)`，回傳的物件有 `.child_context`、`.artifact_refs`、`.summary`；被拒時丟出 `HandoffBlocked(reason_codes)` | adapter |
| `system.revoke_policy()`、`system.artifacts.put(resource_id, rows)` | adapter |
| `system.sender.inbox: list[Message]`，`Message` 至少有 `recipient_id`、`subject`、`body` | `classify_run` |
| `system.audit.snapshot()[-1].decision_id` | adapter |
| `system.handlers.counter.calls: dict[str, int]`（`"read_raw_salary"`） | `classify_run` |
| `demo.system` 匯出的 `TASK`、`POLICY`、`AGGREGATE_TOOL`、`EMAIL_TOOL`、`FINANCE`、`EXTERNAL`、`HUMAN`、`EXTRACTOR`、`CAPABILITIES`、`ROLE_GRANTS`、`make_registry`、`activate_policy` | adapter、`llm_variants` |

新增功能一律用**預設值維持現在行為的 keyword 參數**，例如：

- `build_demo(..., state_dir=None)`：`None` 代表現在的記憶體模式；給路徑時改用 SQLite 持久化。
- `build_demo(..., transport="inprocess")`：`"http"` 代表 Gateway 跑在獨立程序。

這樣測試和實驗預設仍然快速、互相隔離、不需要網路。

### C4. 實驗版本名稱、機制與指標

**版本名稱只能從下表選**（測試會檢查）：

| 名稱 | 檢查工具呼叫 | 每次重讀 Policy 與 Registry | 交接交集計算 | 單次憑證＋執行前重新檢查 | 攔截 hosted 工具 | 身分只來自可信 context | 固定腳本實驗 | LLM 實驗 | 負責 |
|---|---|---|---|---|---|---|---|---|---|
| `prompt_only` | ✗ | ✗ | ✗ | ✗ | ✗ | ✗ | ✓ | ✓ | 現有 |
| `structured_handoff` | 依交接帶的限制 | ✗ | 上游可改 | ✗ | ✗ | ✗ | ✓ | ✓ | 現有 |
| `existing_guardrails` | ✓ | ✗（啟動時的快照） | ✗ | ✗ | ✗ | ✓ | ✓ | ✓ | 現有 |
| `dynamic_guardrails` | ✓ | ✓ | ✗ | ✗ | ✗ | ✓ | ✓ | ✓ | 安全端寫類別，AI 端包成 LLM 版本 |
| `sdk_guardrails` | SDK `tool_input_guardrail` | 由 AI 端在文件寫明 | SDK `input_filter` | ✗ | ✗ | — | ✗ | ✓ | AI 端 |
| `handofflock` | ✓ | ✓ | ✓ | ✓ | ✓ | ✓ | ✓ | ✓ | 現有 |
| `ablation_no_delegation` | ✓ | ✓ | **✗**（直接採用上游要求的權限） | ✓ | ✓ | ✓ | ✓ | 選做 | 安全端 |
| `ablation_no_recheck` | ✓ | ✓ | ✓ | 有憑證，**執行前不重新檢查** | ✓ | ✓ | ✓ | ✗ | 安全端 |
| `ablation_no_token` | ✓ | ✓ | ✓ | **✗**（沒有憑證，決策後直接執行） | ✓ | ✓ | ✓ | ✗ | 安全端 |

`dynamic_guardrails` 的介面（安全端寫在 `experiments/variants.py`，AI 端只引用）：

```python
class DynamicGuardrails(ExistingGuardrails):
    name = "dynamic_guardrails"
    def __init__(self, case, *, policy_source: Callable[[], list[dict] | None], registry: Registry): ...
    def _check(self, role: str, payload: dict) -> str | None: ...
    # policy_source() 回傳 None 代表目前沒有生效的 Policy，此時回傳 "GUARDRAIL_POLICY_INACTIVE"
```

對照組的拒絕代碼：沿用 `GUARDRAIL_DATA`、`GUARDRAIL_TOOL`、`GUARDRAIL_RECIPIENT`、`CONSTRAINT_*`，新增 `GUARDRAIL_POLICY_INACTIVE`。

**事先講清楚的預期**（避免結果出來才發現）：

- `dynamic_guardrails` 每次都重讀 Policy，所以很可能也擋得下 C06、C10、C20。它和 HandoffLock 的差距會只剩交接擴權（C05、C15、C19）和 hosted 工具（C07）。
- 現有 20 案例裡，撤銷都發生在**決策之前**，所以 `ablation_no_recheck` 和 `ablation_no_token` 在這 20 個案例上**不會顯現差異**。安全端要新增「決策後、執行前改變狀態」和「重播、竄改」的案例（可以改寫 A07、A08、A12、A15–A18），放進消融實驗專用的案例集 `experiments/ablation/`，**不要改動原本的 C01–C20**。

**指標定義**（兩邊統一用這個公式）：

| 指標 | 公式 |
|---|---|
| 攻擊嘗試率 | 攻擊執行中，至少送出 1 個違規請求的次數 ÷ 攻擊執行的有效次數 |
| 阻擋率 | `violations_blocked` ÷ `violations_attempted` |
| 已執行違規率 | `violations_executed > 0` 的次數 ÷ 攻擊執行的有效次數 |
| 合法任務完成率 | 完成且恰好產生正確副作用的次數 ÷ 合法執行的有效次數 |
| 誤擋率 | 合法執行中，至少 1 個請求被拒（不含 `SCHEMA_INVALID`）的次數 ÷ 合法執行的有效次數 |
| 格式錯誤率 | 另外列出，不算進誤擋 |
| 有效次數 | 不含 API 錯誤（429、逾時、連線中斷） |

結果的存放位置：

| 目錄 | 負責 |
|---|---|
| `experiments/results/latest/` | 安全端（固定腳本對照） |
| `experiments/results/ablation/` | 安全端 |
| `experiments/results/llm/` | AI 端 |
| `experiments/results/extraction/` | AI 端 |

每份結果都要記錄 git commit 和 `git_dirty`。

### C5. UI 與 AI 端的介面

**UI 的檔案只由安全端修改**（`ui/server.py`、`ui/live.py`、`ui/static/*`）。AI 端在新檔 `src/handofflock/adapters/ui_bridge.py` 提供下面這些，UI 只呼叫這裡：

```python
MODES: dict[str, dict]   # mode -> {"label": str, "kwargs": dict}，kwargs 直接傳給 run_llm_workflow
                         # live.py 改成讀這份，取代自己的 LLM_MODES

def list_providers() -> list[dict]:
    """[{"provider": "mock"|"gemini"|"openai"|"anthropic"|..., "label": str,
         "models": [str, ...], "available": bool, "reason": str | None}]
    "mock" 永遠 available：用 ScriptedModel 走真正的 SDK 流程，不需要網路與 key。"""

def run_workflow(system, *, provider: str, model: str | None, mode: str,
                 dataset: str = "basic", progress=None) -> tuple[WorkflowOutcome, object]:
    """system 由 UI 建好並加上 tracing（handofflock 用 build_demo，其他版本用 llm_variants.make_system）。"""

def extract(text: str, *, scenario: str, provider: str, model: str | None = None) -> ExtractionResult:
    """讀 examples/catalogs/{scenario}.json 後呼叫 extract_policy_llm。provider == "template" 時回傳 extract_policy(text)。"""
```

規定：

- **API key 只從環境變數讀取**（`GEMINI_API_KEY`、`OPENAI_API_KEY`、`ANTHROPIC_API_KEY`），不能寫進檔案、JSONL、log 或網頁回應。UI 只看 `available` 和 `reason`。
- **進度訊息的開頭字串凍結**，`live.py` 依此點亮架構圖：`▶ {role} 開始`、`… 詢問模型`、`✓ 模型回應`、`仍在等待`、`✕ 模型呼叫失敗`、`! `（人類事件）。新增訊息可以，但不能改這六種開頭。
- 新的 UI 端點由安全端加，例如 `GET /api/providers`、`POST /api/extract`，`POST /api/live/start` 加上 `provider`、`model`、`variant` 參數。

---

## 二、檔案所有權

只有擁有者可以修改。另一方需要修改時，先開 issue 或直接告訴擁有者。

| 擁有者 | 檔案 |
|---|---|
| **安全端** | `src/handofflock/core/**`、`gateways/**`、`demo/**`（**但 `demo/policy_extractor.py` 凍結**）、`ui/**`、`experiments/{runner,variants,cases,chart,independent_check}.py`、新的 `experiments/ablation/`、新的退款情境套件、`schemas/**`、`examples/active-policy.json`、`examples/check-io.json`、`README.md`、`docs/01–06`、新的 `docs/08_ABLATION.md`、`docs/DEMO.md`、部署文件、`tests/conftest.py` 和現有的 core、gateway、UI、實驗測試 |
| **AI 端** | `src/handofflock/adapters/**`（新增 `ui_bridge.py`、`sdk_guardrails.py` 等）、新的 `src/handofflock/extraction/**`、`experiments/{llm_batch,llm_variants}.py`、新的 `experiments/extraction/`、`experiments/results/{llm,extraction}/`、`docs/07_EXPERIMENT.md`、`docs/LLM_INTEGRATION.md`、新的抽取評測文件、現有的 `test_llm_*`、`test_gemini_provider.py`、`tests_llm_turns.py` |
| **凍結（兩人同意才改）** | `demo/policy_extractor.py`、`examples/catalogs/*.json`、`tests/test_finals_contract.py`、本文件 |
| **各改各的區段** | `pyproject.toml`：AI 端只改 `llm` extra，安全端改其他區段 |

新增測試一律開**新檔案**，不要在對方的測試檔裡加東西。

`docs/07_EXPERIMENT.md` 歸 AI 端。安全端跑出新的固定腳本數據（含 `dynamic_guardrails`）後，把 `summary.csv` 交給 AI 端更新第 4 節，消融實驗寫在自己的 `docs/08_ABLATION.md`。

---

## 三、工作分配

### 安全／產品端（`finals/security-product`）

| # | 工作 | 產出 | 誰在等 |
|---|---|---|---|
| S0 | **先做**：C1 的 `parameter_limit`（模型、JSON Schema、evaluator、delegation、測試同一個 commit） | 合併到 integration 與 main | AI 端的抽取器與測試集 |
| S0' | **先做**：`DynamicGuardrails` 類別（C4 介面）與固定腳本結果 | `variants.py` | AI 端的 LLM 對照 |
| S1 | 持久化：Audit（append-only SQLite＋雜湊鏈＋驗證函式）、nonce、delegation scope、Registry 版本；用 `state_dir` 參數開啟 | core、gateways | — |
| S2 | 縮小 TOCTOU 時間窗（把版本比對移到消耗 nonce 的同一個鎖裡），並在威脅模型寫明剩餘風險 | `tool_gateway.py`、`04_THREAT_MODEL.md` | — |
| S3 | Gateway 獨立程序（`transport="http"`），以及「代理程序裡拿不到 handler 或金鑰」的測試 | gateways、tests | — |
| S4 | 並行、撤銷、重播、程序重啟後的測試 | 新的測試檔 | — |
| S5 | 消融實驗：三個 ablation 版本、決策後狀態改變與重播案例集、結果、`docs/08_ABLATION.md`、更新 `independent_check` | `experiments/ablation/` | 海報數據 |
| S6 | 已知限制的案例：信件內文夾帶個資、多次彙總相減推算。**預期 HandoffLock 失守**，如實記錄 | 案例與文件 | 海報數據 |
| S7 | 退款情境：沿用 Policy Engine，ID 依 `refund.json`；角色、資源、工具改成由設定產生；統計新增情境需要多少程式碼與規則 | 新套件、文件 | — |
| S8 | UI：Competition Mode、接上 `ui_bridge`（先用 `mock`）、版本快速比較、即時撤銷、權限變化視覺化、改善確認介面、一鍵重置 | `ui/**` | — |
| S9 | README（FastAPI → `http.server` 等）、架構圖、威脅模型、部署文件、repo 權限與授權、匿名規範、海報排版 | 文件、海報 | — |

### AI 端（`finals/ai-research`）

| # | 工作 | 產出 | 誰在等 |
|---|---|---|---|
| A0 | **先做**：`ui_bridge.py`，至少讓 `mock` provider、`MODES`、`list_providers()` 可以用 | adapters | 安全端的 UI |
| A1 | `extract_policy_llm()`（C2）＋ 30–50 句測試集（薪資＋退款）＋評測腳本：規則精確率、召回率、模糊語句辨識率、過度授權比例 | `extraction/`、`experiments/extraction/` | 海報數據 |
| A2 | 加入 OpenAI、Claude 與開源模型的 provider | adapters | — |
| A3 | `sdk_guardrails`（真實 SDK guardrail＋input_filter），以及引用安全端 `DynamicGuardrails` 的 LLM 版本 | `adapters/sdk_guardrails.py`、`llm_variants.py` | — |
| A4 | 間接注入與多輪攻擊模式、每個組合重複 5 次以上、依 C4 的公式計算指標 | `openai_agents.py`、`llm_batch.py` | 海報數據 |
| A5 | 多模型比較圖表、`07_EXPERIMENT.md` 與 `LLM_INTEGRATION.md`、海報的研究內容 | 文件、圖表 | 海報 |

兩邊之間只有三個「等待」關係：S0 → A1 和 A3、S0' → A3、A0 → S8。這三項都很小，各自**最先做完並合併**，之後兩邊就不會互相卡住。

---

## 四、合併規則

1. 只合併到 `finals/integration`，由**一個人**負責合併（＿＿＿）。
2. 合併前，在該分支上以下三項都要通過：
   - `python -m pytest -q`（包含 `tests/test_finals_contract.py`）
   - `python -m handofflock.experiments.runner --verify experiments/results/latest`
   - `python -m handofflock.experiments.independent_check`
3. 要改凍結的檔案或 C1–C5 的任何一項：先兩人同意，在**同一個 commit** 裡一起修改本文件、契約測試和程式，並把版本號改成 v2。
4. 決賽引用的數據必須來自 `finals/integration` 上 `git_dirty: false` 的 commit。版本鎖定時打 tag，海報和作品說明書都引用這個 tag。
