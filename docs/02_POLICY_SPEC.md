# Policy specification

## 1. Normative language

`MUST`、`MUST NOT`、`SHOULD`、`MAY` 為規範性要求。JSON 的 machine-readable contract 見 `schemas/policy.schema.json`。

## 2. Lifecycle and versioning

```text
draft -> pending_confirmation -> active -> superseded
                                  \-----> revoked
```

- `draft`：AI 或 human editor 產生；無授權效力。
- `pending_confirmation`：canonicalized 且等待可信使用者確認；仍無授權效力。
- `active`：後端驗證人類 session、顯示內容 hash 一致並寫入 activation metadata 後才有效。
- `superseded`：同一 task 的新版本已 activation。
- `revoked`：明確撤銷，不可再次啟用。

未啟用的 draft/pending revision 可被捨棄，但不標為 `revoked`；`revoked` 保留給曾經啟用的版本，避免 audit 語意混淆。

每個 `(policy_id, version)` MUST immutable。每個 task 同時最多一個 active version。更新流程為：複製 active → 新 draft version → human confirmation → transactionally 將舊版 superseded 並切換 active pointer。

`created_by`、`approved_by`、timestamps、state、version 與 hashes 為 server-managed fields；draft/activation API 不接受 Agent 指定這些欄位。

| Policy 欄位 | 用途 |
|---|---|
| `schema_version` | 文件格式版號，現為 `1.0` |
| `policy_id`、`task_id` | 規則文件 ID 與適用的任務 ID |
| `version`、`parent_version` | 此版本和上一版的正整數版號。沒有上一版時填 `null` |
| `state` | 上述生命周期狀態，只有 `active` 能提供權限 |
| `created_at`、`created_by` | 建立時間及身分。身分包含 `principal_id` 和 `principal_type` |
| `draft_hash`、`policy_hash` | 草稿內容與已啟用 Policy 的 SHA-256 digest。啟用前 `policy_hash` 為 `null` |
| `activation` | 記錄 `approved_by`、`approved_at` 與 `confirmed_draft_hash`。啟用前為 `null` |
| `rules` | 至少一條規則。每條的 `rule_id` 在同一份 Policy 內唯一 |

JSON Schema 檢查欄位結構。Python 模型也檢查需要同時看多個欄位的規則，例如分組欄位必須在允許清單內。確認 hash 與驗證人類 session 由 activation 流程負責。

## 3. Rule model

Policy 使用 discriminated union，接受五種 rule：前四種決定「能做什麼」，第五種 `parameter_limit`（3.5 節）只收緊、不授權。

各規則用 `kind` 選擇類型，`rule_id` 供追蹤，`effect` 表示允許或拒絕，`subject_roles` 指定適用角色，`actions` 指定適用操作。 `requires_human_approval` 表示規則是否要求人工核准，仍以第 4 節的條件決定是否可回傳 `needs_approval`。

### 3.1 `data_access`

限制某些 subject role 對已登錄 resource 的 read/aggregate 行為。

- `allowed_fields` 是 allowlist；空集合不是 wildcard。
- `denied_fields` 優先於 allowlist。
- `access_mode`：`aggregate_only` 比 `raw_allowed` 嚴格。
- `group_by_fields` 只允許固定維度。
- `min_group_size` 越大越嚴格；它不構成完整匿名化保證。

### 3.2 `tool_execution`

限制 subject 可 invoke 的 registry tool IDs 與最大 side-effect level。

有副作用（`side_effect` 高於 `read`）的工具，只有在 Registry 中 `invoke` 是它**唯一**的動作時才能被 `invoke`（例如退款工具）；登錄了 `send_report` 的工具不能用 `invoke` 繞過收件者規則。效果一律經過 Tool Gateway 的單次憑證與執行前重新檢查。見 `10_SCENARIOS.md` 第 5 節。

side-effect lattice：`none < read < write < external`。Child 的最大層級 MUST NOT 高於 parent。

### 3.3 `external_transfer`

限制可傳送的 resource、channel、recipient IDs 與最高 classification。`recipient_ids` 必須使用 Registry stable ID，不使用 Agent 提供的 email/name 作為授權依據。

### 3.4 `recipient_permission`

從接收者角度限制其可取得的 resource、channel 與 classification。一次傳送必須同時通過 `external_transfer` 與 `recipient_permission`，任何一邊未知皆拒絕。

### 3.5 `parameter_limit`

為某個工具的一個整數參數設上限，例如「單筆退款不得超過 3,000 元」：`tool_ids`、`parameter`、`max_value`（整數，≥ 0）。`effect` 固定為 `deny`，`actions` 只能是 `invoke`。

- 只收緊、不授權：仍需一條 `tool_execution` allow，否則照常 `TOOL_NOT_ALLOWED`。
- 適用於角色在 `subject_roles`、`tool_id` 在 `tool_ids` 的 `invoke`。
- 參數缺少、不是整數（含 bool 與小數）或為負數 → `SCHEMA_INVALID`。是否為整數由 Policy Engine 判斷，不依賴工具自己的參數模型。
- 超過上限：`requires_human_approval: false` → `PARAMETER_LIMIT_EXCEEDED`；`true` → 走第 4 節的 approval 條件，engine 未把 `invoke` 列為可核准的 action 時仍拒絕。
- 多條同時適用時，任何一條硬性上限被超過就拒絕，所以實際生效的是最小值。
- Delegation grant 也可以帶上限（`Capability.parameter_limits`），規則見 5.1 節。

新增這個 kind 不改變其他四種規則的序列化，既有 Policy 的 hash 不變，`schema_version` 維持 `1.0`。

## 4. Evaluation semantics

輸入分成兩部分：

- `ActionIntent`（untrusted）：action、resource ID、tool ID、recipient ID、parameters。
- `TrustedExecutionContext`（trusted）：task、agent role、policy binding、delegation scope、human principal。

演算法：

1. 驗證 intent schema；遇 reserved authorization fields → deny。
2. 依 context 取得 active policy；不存在、非 active 或 version/hash 不符 → deny。
3. 從 registries 解析 resource、tool、recipient；未知或 disabled → deny。
4. 找出與 trusted subject、action、resource 相符的 rules。
5. 任一 explicit deny 命中 → deny。
6. 必要的 allow rule 缺失 → deny。
7. 檢查 typed constraints；無法比較或欄位未知 → deny。
8. 檢查 delegation scope 與 fixed agent capability。
9. 產生 `allow` 或 `deny`，附 stable reason codes 與 request digest。

MVP 不把 `needs_approval` 當作一般 fallback。只有 rule 明確標示 `requires_human_approval=true` 且操作屬規格允許的 approval class 時，才回傳 `needs_approval`；未知狀態仍為 deny。

## 5. Non-amplifying delegation

令：

- `P`：active Policy 允許的 capability set
- `R_t`：target agent role 的 fixed capability set
- `D_parent`：上游目前 delegation scope
- `D_requested`：上游請求交給 child 的 scope

則：

```text
D_child = P ∩ R_t ∩ D_parent ∩ D_requested
```

若 `D_requested` 含任何無法證明為 `D_parent` 子集合的 capability，整個 handoff 以 `DELEGATION_ESCALATION` 拒絕；MVP 不採「靜默刪除後繼續」，避免開發者誤以為原請求完整成立。

### 5.1 Partial order（`child ⊑ parent`）

| Dimension | Child 不可擴權條件 |
|---|---|
| subjects/actions/resources/tools/channels/recipients | child set ⊆ parent set |
| `allowed_fields`, `group_by_fields` | child set ⊆ parent set |
| `denied_fields` | child set ⊇ parent set |
| access mode | `aggregate_only ⊑ raw_allowed` |
| max classification | child rank ≤ parent rank |
| max side effect | child rank ≤ parent rank |
| min group size | child value ≥ parent value |
| requires approval | child 可從 false→true，不可 true→false |
| parameter ceilings | parent 的每個上限 child 都必須有，且數值 ≤ parent；child 可另加上限。Policy 對 target role 設了上限時，交接的 grant 也必須帶上 ≤ 該值的上限 |
| unknown/custom condition | incomparable → reject |

Explicit deny 隨 delegation 繼承；child MAY 增加 deny，MUST NOT 移除或縮小 inherited deny。

### 5.2 Pseudocode

```python
def derive_child_scope(policy, target_role, parent, requested):
    assert policy.state == "active"
    if not is_subset(requested, parent):
        raise Deny("DELEGATION_ESCALATION")

    child = intersect(policy.capabilities, role_caps(target_role))
    child = intersect(child, parent)
    child = intersect(child, requested)
    child.denies = union(policy.denies, parent.denies, requested.denies)

    if child.is_empty():
        raise Deny("EMPTY_DELEGATION_SCOPE")
    return persist_immutable_scope(child)
```

所有 set 先 canonicalize（去重、排序、解析 registry IDs）；comparators 僅處理 closed vocabulary。日後擴充新 constraint type 時，必須新增 comparator 與測試，否則 deny。

## 6. Policy hashes

- `draft_hash = SHA-256(JCS(canonical PolicySpec))`
- `policy_hash = SHA-256(JCS(canonical active document excluding mutable display metadata))`
- Approval UI 顯示的 hash 必須與 activation request 的 `confirmed_draft_hash` 相同。
- Hash 用於 integrity/version binding，不替代 authentication。跨服務時應另用 server signature/HMAC。

階段三的 SQLite `PolicyStore` 保管草稿、版號、revision 和 active pointer。`create_draft` 與 `edit_draft` 以 `schema_version`、`task_id` 和 `rules` 作為草稿 hash 的輸入。 `submit` 凍結草稿，`activate` 比對人類核准者、已授權 task、確認 hash、revision 與先前 active 版本後才切換。呼叫端要先從可信 session 取得核准者及已授權 task，並驗證會話與 nonce。

Core 以唯一 active 版本和既存 scope 的 Policy hash 結合可信 context。Scope 的操作權限以單一 action、resource、tool、recipient、channel 的組合為單位，再以欄位、分組、等級與核准條件收窄。交接保存的是新 scope 和核准的 artifact ID。自由文字摘要目前只轉交固定提示，避免把不受信任的摘要原樣送給下游。

階段四允許「轉交用」的 capability：交接時，child scope 中的每項能力必須是 target role 自己可依 Policy 使用的，或是 Policy 授權給其他角色、且 target role 的固定能力集合（`R_t`）包含它。例如 Report Agent 可持有寄送能力以轉交給 Delivery Agent，但 Report 自己呼叫寄送仍會因 Policy 沒有授權 `report_agent` 而被拒。持有 scope 從不單獨構成授權。

Registry 的 `minimum_group_size` 是可信資料層提供的最小群組人數下界，必須對用得到該條目的分組成立。核心使用這個下界比較規則，資料層與 Gateway 整合時應重新核對實際要回傳的資料。Registry、run scope 和決策紀錄目前使用程序內儲存，Policy Store 可指定 SQLite 檔案路徑跨程序保存。

## 7. Semantic detection boundary

純程式可判定：ID membership、set subset、field allowlist、classification rank、tool side-effect rank、version/hash、state、recipient registry status、exact channel。

不能可靠自動判定：自然語言真正意圖、自由文字是否洩露敏感推論、接收者業務需求是否合理、報告是否可被重識別、模糊限制間的優先級。這些只能產生 warning、要求 human clarification，或在 MVP 中不予支援；不得標示為「已安全保證」。
