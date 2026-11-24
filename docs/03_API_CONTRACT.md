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

async def execute_guarded_tool(
    intent: ToolIntent,
    *,
    context: TrustedExecutionContext,
) -> ToolResult: ...
```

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

## 4. Handoff contract

`HandoffIntent` 只包含 target role、requested capability IDs、artifact references 與 model-generated summary。`from_agent`、task、policy 與 parent scope 由 context 取得。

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

對真實外部 email/network call，policy 可能在最後一次檢查後、遠端接受前被撤銷；軟體無法把已送出的封包追回。Production 應採 transactional outbox、idempotency key、可取消 queue 並明確定義 revocation cutoff。MVP 使用 simulated sender，不聲稱消除所有 distributed TOCTOU。

## 6. Stable reason codes

| Code | HTTP mapping | Meaning |
|---|---:|---|
| `POLICY_NOT_ACTIVE` | 403 | 無 active policy 或版本已撤銷 |
| `POLICY_VERSION_STALE` | 409 | request/context 綁定舊版本 |
| `SCHEMA_INVALID` | 422 | intent 或 policy schema 不合法 |
| `UNTRUSTED_AUTHORITY_FIELD` | 400 | Agent payload 夾帶授權欄位 |
| `SUBJECT_NOT_ALLOWED` | 403 | trusted role 無匹配 grant |
| `RESOURCE_NOT_ALLOWED` | 403 | resource 或 fields 不允許 |
| `TOOL_NOT_ALLOWED` | 403 | tool/side effect 不允許 |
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
