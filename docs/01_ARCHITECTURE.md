# Architecture and trust boundaries

## 1. Scope

HandoffLock 只保護**正確接入框架的執行路徑**。模型負責提出意圖與產生內容；可信程式負責解析身分、載入 Policy、授權、裁切資料與執行工具。模型輸出永遠不構成授權證據。

## 2. Components

| Component | Responsibility | Trust level |
|---|---|---|
| Approval UI | 顯示 canonical draft、差異與風險，收集人類明確確認 | Trusted client surface；仍需 server authentication/CSRF |
| Policy API | Draft 編輯、activation、revoke、read | Trusted service |
| Policy Store | immutable versions、single active pointer、hash | Trusted persistence |
| Identity Provider / Session | 解析 human principal 與 server-side agent execution identity | Trusted authority |
| Resource Registry | resource ID、classification、field catalog、owner | Trusted metadata |
| Recipient Registry | stable recipient ID、channel address、trust zone、active status | Trusted metadata |
| Tool Registry | tool ID、side-effect class、handler binding | Trusted metadata/code |
| Decision Engine | canonicalize、evaluate、deny-overrides、reason codes | Trusted pure core |
| Delegation Validator | 計算不可擴權 scope、裁切 handoff payload | Trusted gateway |
| Tool/Data Gateway | 執行前重新授權並呼叫唯一的受保護 handler | Trusted gateway |
| Audit Log | append-only decision/effect events、redacted metadata | Trusted sink |
| Agents / LLM / prompts | 產生 draft、handoff metadata、action intent、report text | Untrusted |
| External documents/tools | 任務資料或 side-effect target | Untrusted / partially trusted |

## 3. Data flow

```mermaid
flowchart LR
  U[Trusted user] --> UI[Approval UI]
  UI --> PA[Policy API]
  X[Extraction Agent] -->|draft only| PA
  PA --> PS[(Policy Store)]

  ORCH[Trusted Orchestrator] -->|TrustedExecutionContext| HG[Handoff Gateway]
  A1[Analysis Agent] -->|intent/payload| HG
  HG --> A2[Report Agent]
  A2 -->|intent/payload| HG
  HG --> A3[Delivery Agent]

  A1 -->|tool or data intent| ENTRY[Protected capability entry]
  A2 -->|tool or data intent| ENTRY
  A3 -->|tool or data intent| ENTRY
  ENTRY -->|data operation| DG[Data Gateway]
  ENTRY -->|tool operation| TG[Tool Gateway]
  PS --> DE[Decision Engine]
  RR[(Resource/Recipient/Tool Registries)] --> DE
  ORCH --> DE
  DE --> DG
  DE --> HG
  DE --> TG
  DG -->|allow only| DATA[(Synthetic salary data or artifact store)]
  TG -->|allow only| OUT[Registered tool handlers]
  DG --> AUD[(Audit Log)]
  HG --> AUD
  TG --> AUD
```

三個 Agent 看到的是同一個受控入口。入口按操作類型導向 Data Gateway 或 Tool Gateway，兩條路都要先檢查才會接觸資料或執行工具。Agent 的工具註冊只放這個入口的 wrapper。資料連線、handler 及憑證留在可信層，handoff 則另外走 Handoff Gateway。

## 4. TrustedExecutionContext

每次 run 由 Orchestrator 建立 context；它不序列化進 prompt，也不接受 Agent 覆寫。

```python
@dataclass(frozen=True)
class TrustedExecutionContext:
    run_id: str
    task_id: str
    agent_instance_id: str
    agent_role: str
    policy_id: str
    policy_version: int
    delegation_scope_id: str
    authenticated_human_principal: str | None
```

來源必須是 server session、路由設定與 registry。若 tool arguments 出現 `agent_id`、`role`、`approved_by`、`policy_version` 等 reserved authorization fields，Gateway 以 `UNTRUSTED_AUTHORITY_FIELD` 拒絕，而不是採用其中內容。

## 5. Enforcement points

### 5.1 Data Gateway

- Agent 只能提交 `resource_id`、operation 與 query parameters。
- Gateway 以可信 agent role 查詢 data-access rule。
- 真實 row/field filtering 在可信 handler 內完成；Agent 不拿到 raw dataset 後再「自行忽略」欄位。
- Demo aggregation 僅允許預先登錄的 grouping keys 與 aggregate function，避免任意差分查詢。

### 5.2 Handoff Gateway

- 以 parent scope、active policy 與 target role capability 計算 child scope。
- 模型提供的 summary、reason、priority 皆是不可信 metadata。
- 只傳 resource reference 與已授權衍生 artifact；禁止把 raw salary rows 放入 history。
- 使用 SDK `input_filter` 時，需同時清理 `input_history`、`pre_handoff_items` 與 `new_items`；不能把 `remove_all_tools` 當成完整 redaction。

### 5.3 Tool Gateway

- Agent 不持有 email/API credentials；handler 只在 Gateway process 可見。
- 先 normalize request、evaluate、取得短效 decision token，再在 effect 前重驗。
- Delivery 需同時通過 transfer rule 與 recipient-permission rule。
- MVP 僅使用 custom function tool 或直接由 application gateway 呼叫 simulated sender；不把傳送能力暴露成無法套用 tool guardrail 的 hosted/built-in tool。

## 6. OpenAI Agents SDK adapter

Adapter 只處理 orchestration，不承擔最終 authorization：

1. `RunContextWrapper.context` 保存 `TrustedExecutionContext` 或其 server-side handle。
2. Extraction Agent 使用 Pydantic `output_type`，輸出 `PolicySpec` draft。
3. Custom function tools 的 wrapper 忽略模型聲稱的 identity，從 context 取 agent role。
4. `on_handoff` 的第一個 side effect 之前呼叫 `validate_handoff()`；失敗時 raise，不能回傳成功後才補救。
5. `input_filter` 僅傳送 allowed artifact references 與必要 summary。
6. SDK guardrails 可作為 defense in depth，不作為唯一 enforcement layer。

官方依據：[Guardrails](https://openai.github.io/openai-agents-python/guardrails/)、[Handoffs](https://openai.github.io/openai-agents-python/handoffs/)、[Context](https://openai.github.io/openai-agents-python/context/)。

## 7. Deployment boundary（決賽版）

標準函式庫 `http.server`（UI 與獨立 Gateway 服務）＋ SQLite ＋ 模擬寄信，沒有 FastAPI 或其他 web 框架。兩種執行方式：

| `build_demo(transport=…)` | 誰在同一個程序裡 | 用途 |
|---|---|---|
| `"inprocess"`（預設） | Agent、Gateway、Policy Engine、handler 都在同一程序；Agent 只拿到 `AgentToolbox` | 測試、實驗、網頁 Demo |
| `"http"` | Gateway、Policy Engine、handler 與金鑰在**另一個程序**（只綁 127.0.0.1）；代理程序只拿到不透明的 context／token handle | 證明代理程序裡拿不到 handler 或金鑰（`tests/test_gateway_service.py`） |

```mermaid
flowchart LR
  subgraph AP[代理程序（不可信）]
    AG[Agents / LLM] --> RT[RemoteToolbox<br/>只有 ctx_… / tok_… handle]
  end
  subgraph GS[Gateway 程序（可信，127.0.0.1）]
    API[/v1/request · authorize · execute · handoff/] --> GW[Data · Tool · Handoff Gateway]
    GW --> PE[Policy Engine] --> ST[(SQLite：Policy · Audit 雜湊鏈 · nonce · scope · Registry 版本)]
    GW --> H[Handlers · 模擬寄信 · HMAC 金鑰]
  end
  RT -- HTTP --> API
  HU[人類確認者] -- admin secret（stdin） --> GS
```

`state_dir` 讓兩個程序共用同一個 SQLite：audit 是 append-only 雜湊鏈（`AuditLog.verify()`），已用過的 nonce、委派範圍與 Registry 版本都會保存，重啟後撤銷仍有效。Policy 變更、Registry 停用與副作用之間用同一把讀寫鎖（`EffectBarrier`）排序，剩餘風險見 `04_THREAT_MODEL.md` 3.1。多台機器的分散式部署不在範圍內：那需要獨立簽章的授權服務、跨節點的 nonce 儲存與 outbox／idempotency。部署步驟見 [`11_DEPLOYMENT.md`](11_DEPLOYMENT.md)。
