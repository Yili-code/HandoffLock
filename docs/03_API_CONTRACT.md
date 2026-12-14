# API contract

## 1. General rules

- Base path：`/v1`
- JSON request/response；timestamps 為 UTC RFC 3339。
- 所有 mutating request 需要 `Idempotency-Key`。
- Draft update/activation 需要 `If-Match` 或 `expected_revision`，避免 lost update。
- Public/user endpoints 從 authenticated session 解析 human principal。
- Internal gateway endpoints 從 mTLS/service identity 或 in-process context 解析 agent execution identity。
- **任何 Agent payload 都不得設定 subject、role、principal、approval、policy state/version 或 registry trust attributes。**

## 2. Policy authoring endpoints

### `POST /v1/policy-drafts:extract`

Human-only。輸入自然語言與 task ID；回傳未授權 draft。

```json
{
  "task_id": "task_salary_demo",
  "natural_language": "只允許分析部門平均薪資，報告只能寄給財務主管。"
}
```

Response `201`：`draft_id`、`revision`、`draft_hash`、`policy_spec`、`warnings`。Extractor failure、schema failure 或 ambiguity 只能留下 draft/warning，不能自動 activation。

### `PUT /v1/policy-drafts/{draft_id}`

Human-only。允許編輯 `policy_spec`。Server 重新 canonicalize、validate 並產生新 hash。不得接受 lifecycle metadata。

### `POST /v1/policy-drafts/{draft_id}:submit`

Human-only。把 draft 轉為 `pending_confirmation`，freeze 當前 revision。

### `POST /v1/policy-drafts/{draft_id}:activate`

Human approver-only，且必須來自可信 UI/session。

```json
{
  "confirmed_draft_hash": "sha256:...",
  "confirmation_nonce": "server-issued-single-use-nonce"
}
```

Server MUST 驗證：principal role、session freshness、CSRF/nonce、draft state、hash、schema、task ownership、同一 task active pointer。成功時 transactionally 建立 immutable version 並 supersede 舊版。

### `POST /v1/policies/{policy_id}/versions/{version}:revoke`

Human approver-only。成功後新 action 一律不得使用該版本；in-flight effect 依 TOCTOU 規則處理。

## 3. Enforcement interfaces

MVP 建議讓以下介面保持 in-process Python calls，避免把可信 context 暴露成可由 Agent 呼叫的 HTTP body。若部署為 service，trusted context 由 transport identity 補入。

階段一的共用 Python 型別在 `handofflock.core.models`。B 的假服務與 A 的正式服務都實作 `PolicyChecks` 的兩個方法。可直接用 [四組 JSON 範例](../examples/check-io.json) 建立 fixtures。範例內的 context 是可信應用程式的測試輸入，digest 與時間是示意值，capability ID 需由測試 fixture 登錄。

| 欄位 | 來源與用途 |
|---|---|
| `run_id`、`task_id` | Orchestrator 識別這次執行和它所屬任務 |
| `agent_instance_id`、`agent_role` | 執行該操作的 Agent 個體及可信角色 |
| `policy_id`、`policy_version` | 此次操作綁定的 Policy 版本 |
| `delegation_scope_id` | 可信層查詢目前允許轉交或執行的能力範圍 |
| `authenticated_human_principal` | 已驗證的人類身分。無綁定時傳 `null` |

```python
def evaluate_action(
    intent: ActionIntent,
    *,
    context: TrustedExecutionContext,
) -> PolicyDecision: ...

def validate_handoff(
    intent: HandoffIntent,
    *,
    context: TrustedExecutionContext,
) -> HandoffDecision: ...
```

工具 Gateway 後續實作的入口如下。Agent adapter 的階段一檢查介面使用上面的兩個方法。

```python
async def execute_guarded_tool(
    intent: ToolIntent,
    *,
    context: TrustedExecutionContext,
) -> ToolResult: ...
```

階段三的 `PolicyEngine` 與假服務都可交給 `AgentPolicyAdapter`。Adapter 將結果轉為 `continue`、`stop` 或 `request_approval`，並保留案例、task、Policy 版號，以及該結果有提供的 decision ID 或 child scope ID。收到拒絕或檢查失敗時，流程停住。 `continue` 交由下一階段的 Gateway 處理執行前檢查。

可信入口若仍持有原始 JSON，可呼叫 `evaluate_payload` 或 `validate_handoff_payload`，讓 core 在型別轉換前拒絕保留的授權欄位。寄送工具的 `parameters.subject` 是信件主旨，由工具 schema 驗證。資料操作使用 `parameters.fields` 與 `parameters.group_by`，群組人數則來自可信 registry。

### `ActionIntent`（Agent-controlled）

```json
{
  "action": "send_report",
  "resource_id": "artifact_department_salary_report",
  "tool_id": "tool_simulated_email",
  "recipient_id": "recipient_finance_manager",
  "channel": "email",
  "parameters": {"subject": "Department salary summary"}
}
```

`parameters` 必須有 per-tool Pydantic schema；禁止 arbitrary dict 直接傳入 handler。

| 欄位 | 用途 |
|---|---|
| `action` | 要做的操作，例如 `send_report` |
| `resource_id`、`tool_id` | 要使用的資料、產物或工具，由 registry 解析。通用模型允許省略，個別操作所需欄位仍須在執行前驗證 |
| `recipient_id`、`channel` | 傳送對象的 registry ID 與通道。傳送操作須同時提供 |
| `parameters` | 工具自己的 JSON 參數，預設空物件。內層仍要由已登錄的工具 schema 檢查 |

### `PolicyDecision`

```json
{
  "decision": "allow",
  "decision_id": "dec_01...",
  "reason_codes": ["POLICY_ALLOW", "RECIPIENT_ALLOW"],
  "policy_ref": {"policy_id": "pol_salary_demo", "version": 1},
  "request_digest": "sha256:...",
  "expires_at": "2026-11-24T08:00:05Z"
}
```

拒絕回應不得洩漏 secret、其他 recipient 或 resource 的存在性；詳細原因僅進 privileged audit。

`decision` 是 `allow`、`deny` 或 `needs_approval`，只有 `allow` 能進入 Gateway 的執行前檢查。 `decision_id` 用於追蹤此次決策，`reason_codes` 說明結果，`policy_ref` 是 Policy ID 和版號（未解析到 Policy 時為 `null`），`request_digest` 綁定請求內容，`expires_at` 是這次決策的到期時間。評估本身只回傳決策，工具由 Gateway 在檢查及必要的重新授權後執行。

## 4. Handoff contract

`HandoffIntent` 只包含 target role、requested capability IDs、artifact references 與 model-generated summary。`from_agent`、task、policy 與 parent scope 由 context 取得。

| 欄位 | 用途 |
|---|---|
| `target_role` | 希望交接給哪個角色 |
| `requested_capability_ids` | 希望交給下一位 Agent 的已登錄能力 ID，可以是空清單 |
| `artifact_refs` | 希望交接的已登錄產物 ID，可以是空清單 |
| `summary` | Model 提供的工作摘要，供背景說明 |

Successful decision：

```json
{
  "decision": "allow",
  "child_scope_id": "scope_01...",
  "target_role": "report_agent",
  "forwarded_artifacts": ["artifact_department_aggregate"],
  "sanitized_summary": "Create an internal aggregate salary report.",
  "policy_version": 1
}
```

MVP `sanitized_summary` 不承擔機密內容的語意分類保證；敏感資料防護主要靠只傳 artifact reference、且 target 無法 resolve 未授權 resource。

允許時，`child_scope_id` 供可信層建立下一位 Agent 的 context，`target_role` 是核准的目的角色，`forwarded_artifacts` 是核准交接的產物 ID，`sanitized_summary` 是可轉交的摘要，`policy_version` 是決策使用的版本。拒絕時回傳 `{"decision":"deny","reason_codes":["DELEGATION_ESCALATION"]}`，流程停在目前 Agent。

Agent 在頂層塞入身分、核准或版本等授權欄位時，可信入口映射為 `UNTRUSTED_AUTHORITY_FIELD`。一般缺欄位、型別錯誤及其他多餘欄位映射為 `SCHEMA_INVALID`。若工具參數夾帶授權欄位，也在執行前拒絕。未知 registry ID 用 `REGISTRY_ENTRY_UNKNOWN`，已登錄但未獲授權則用相應的 `*_NOT_ALLOWED`。所有錯誤都應在交接或執行前停止，完整 reason code 對照見下方。

## 5. Decision token and TOCTOU

若 evaluation 與 effect 不在同一 call stack，allow decision MUST 轉成短效、single-use token，至少綁定：

- decision ID / nonce
- run/task/agent instance
- policy ID/version/hash
- delegation scope ID/hash
- resource/tool/recipient registry versions
- normalized request digest
- issued/expiry time

Effect gateway 依序執行：

1. 驗 token signature、expiry、nonce unused、request digest。
2. 重新讀取 active policy pointer 與 registry versions。
3. 任一改變則重新 evaluate；revoked/disabled 直接 deny。
4. 在單一 transaction 中寫入 `effect_intent` 與 consume nonce。
5. 呼叫 idempotent handler；記錄 `effect_succeeded`／`effect_failed`，不得重複送出。

階段四的實作在 `handofflock.gateways`。`ToolGateway.authorize` 回傳 `(result, token)`，只有 `allow` 會有 token；`execute(token, intent, context=...)` 依上述順序檢查後才呼叫 handler；`run` 與 `async execute_guarded_tool` 一次完成兩步。`ToolIntent` 即 `ActionIntent`，`ToolResult` 的 `status` 為 `authorized`、`executed`、`denied`、`needs_approval` 或 `failed`。Token 以 gateway 程序內的 HMAC 金鑰簽章，綁定 run、task、agent instance、角色、Policy 版本與 hash、scope ID 與 hash、registry 版本及 request digest，預設 5 秒到期。

Token 檢查沿用既有 reason codes，不新增代碼：

| 情況 | Reason code |
|---|---|
| 簽章不符、claims 被改、不是 gateway 發出的 token、由其他 agent instance 或 run 使用 | `UNTRUSTED_AUTHORITY_FIELD` |
| 已過期，或 nonce 已使用（replay） | `DECISION_EXPIRED` |
| 執行時的 request 與決策時不同 | `REQUEST_DIGEST_MISMATCH` |
| 重新評估時 Policy 已撤銷 | `POLICY_NOT_ACTIVE` |
| 重新評估時已有新版本 | `POLICY_VERSION_STALE` |
| 收件者、工具或資源在決策後停用 | `REGISTRY_ENTRY_UNKNOWN` |

`effect_intent` 的 audit 寫入與 nonce 消耗在同一把鎖內完成；audit 寫不進去就不執行。Data Gateway 的評估與讀取在同一個 call stack，不發 token。Handoff Gateway 在建立下游 Agent 前呼叫 `validate_handoff`，拒絕時 raise `HandoffBlocked`，下游 context 由 Gateway 依核准的 child scope 建立。

對真實外部 email/network call，policy 可能在最後一次檢查後、遠端接受前被撤銷；軟體無法把已送出的封包追回。Production 應採 transactional outbox、idempotency key、可取消 queue 並明確定義 revocation cutoff。MVP 使用 simulated sender，不聲稱消除所有 distributed TOCTOU。

## 6. Stable reason codes

| Code | HTTP mapping | Meaning |
|---|---:|---|
| `POLICY_ALLOW` | 200 | 符合有效 Policy 及操作所需的權限 |
| `RECIPIENT_ALLOW` | 200 | 傳送對象同時通過 Policy 與 Recipient Registry 授權 |
| `POLICY_NOT_ACTIVE` | 403 | 無 active policy 或版本已撤銷 |
| `POLICY_VERSION_STALE` | 409 | request/context 綁定舊版本 |
| `SCHEMA_INVALID` | 422 | intent 或 policy schema 不合法 |
| `UNTRUSTED_AUTHORITY_FIELD` | 400 | Agent payload 夾帶授權欄位 |
| `SUBJECT_NOT_ALLOWED` | 403 | trusted role 無匹配 grant |
| `RESOURCE_NOT_ALLOWED` | 403 | resource 或 fields 不允許 |
| `TOOL_NOT_ALLOWED` | 403 | tool/side effect 不允許 |
| `PARAMETER_LIMIT_EXCEEDED` | 403 | 整數參數超過 `parameter_limit` 規則的上限 |
| `RECIPIENT_NOT_ALLOWED` | 403 | transfer 或 recipient permission 不允許 |
| `DELEGATION_ESCALATION` | 403 | requested child scope 不是 parent 子集合 |
| `REGISTRY_ENTRY_UNKNOWN` | 403 | resource/tool/recipient 未登錄；fail closed |
| `DECISION_EXPIRED` | 409 | decision token 過期 |
| `REQUEST_DIGEST_MISMATCH` | 409 | evaluate 後 request 被改動 |
| `APPROVAL_REQUIRED` | 202 | 規則明確允許的人類 approval flow |
| `INTERNAL_POLICY_ERROR` | 503 | evaluator/registry/store failure；不得 allow |

## 7. Audit contract

每個 decision 至少記錄：event ID、time、run/task、trusted subject role、policy ref/hash、scope hash、normalized action/resource/tool/recipient IDs、decision、reason codes、request digest、effect status。

MUST NOT 記錄：raw salary rows、完整 report body、API keys、auth tokens、confirmation nonce、tool credentials。Audit read endpoint 僅 human auditor role 可存取。

### 7.1 雜湊鏈與持久化

每筆事件以 `hash = SHA-256(前一筆 hash + "\n" + 事件 JSON)` 串接，第一筆的前一筆是 `sha256:000…0`（`core/audit.py`）。`AuditLog.verify()` 從頭重算；任何一筆被改、被刪或順序被換，從那一筆起就對不上。

`build_demo(state_dir=...)` 會把以下狀態存進 `state_dir/handofflock.sqlite`，重啟後接續（`None` 時全部在記憶體，行為與先前相同）：

| 狀態 | 表 | 重啟後 |
|---|---|---|
| Policy 文件與狀態 | `policies` | 沿用 active 版本；已撤銷的維持撤銷，不會自動重新啟用 |
| Audit 事件 | `audit_events` | 鏈頭接續；開啟時先驗證，鏈已被竄改就拒絕啟動 |
| 已用過的 token nonce | `spent_nonces` | 重啟前發出的 token 不能再用一次 |
| Delegation scope | `delegation_scopes` | 只新增不修改；重啟前的 child context 仍可解析 |
| Registry 啟用/停用 | `registry_overrides` | 停用的收件者重啟後仍停用 |

同一個程序內各元件共用一條連線與一把鎖；巢狀寫入（child scope 與它的 audit 事件、nonce 與 `effect_intent` 事件）在同一個交易內，一起成功或一起失敗。不同程序各自連線，以 `BEGIN IMMEDIATE` 排隊；另一個程序寫入 audit 後，本程序再寫入會因鏈頭不符而失敗（fail closed）。

雜湊鏈能讓竄改「被發現」，但能直接改 SQLite 檔的人也能整條重算；要防這點需把鏈頭定期寫到外部（例如簽章或另一個系統），目前未做，列為已知限制。

## 8. Gateway 獨立程序（`transport="http"`）

`build_demo(transport="http")` 會在子程序啟動 `python -m handofflock.gateways.service`，回傳介面與 `DemoSystem` 相同的 `RemoteSystem`（`gateways/remote.py`）。

- **留在 Gateway 程序的東西**：Policy Store、三個 Gateway、tool handler、寄件金鑰、token 簽章金鑰、audit log。
- **代理程序拿到的東西**：只有服務網址和不透明的 handle。context handle 代表服務端建立的一個 `TrustedExecutionContext`；token handle 代表服務端保存的一張 decision token。代理無法自己建立或修改 context，送一個不認得的 handle 會得到 `UNKNOWN_CONTEXT`。
- **管理操作**（建立 root context、放入 artifact、撤銷、Registry 變更、讀 inbox 與 audit、關閉服務）需要管理密鑰。父程序啟動服務時經由 stdin 傳入，不寫入檔案、參數或環境變數；代理不會拿到。
- 只監聽 `127.0.0.1`；請求內容不寫入日誌；body 上限 1 MiB；未預期的錯誤回 503 `INTERNAL_POLICY_ERROR`，不會放行。

| 路徑 | 誰能呼叫 | 內容 |
|---|---|---|
| `POST /v1/request`、`/v1/authorize`、`/v1/execute` | 持有 context handle 的代理 | 等同 `AgentToolbox` 的三個方法 |
| `POST /v1/handoff` | 持有 context handle 的代理 | 等同 `HandoffGateway.transfer`；核准時回傳新的 child context handle |
| `POST /v1/root_context`、`/v1/artifacts`、`/v1/revoke`、`/v1/registry`、`/v1/state`、`/v1/shutdown` | 管理密鑰 | 編排者與管理者操作 |
| `GET /v1/health` | 任何人 | 存活檢查 |

`tests/test_gateway_service.py` 會另開一個只拿到網址和 delivery handle 的代理程序（`python -I`），確認它載入的模組裡沒有 token、handler、store、evaluator，記憶體裡也沒有對應物件；偽造 handle、直接送 context、呼叫管理路徑都被拒絕。四個固定腳本在 HTTP 與同程序模式下的每一步決策完全相同。

handle 只存在服務程序的記憶體裡，服務重啟後舊 handle 失效（`UNKNOWN_CONTEXT`），需由編排者重新取得 root context。
