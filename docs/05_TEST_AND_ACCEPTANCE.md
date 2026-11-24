# Test plan and acceptance criteria

## 1. Test strategy

Core authorization tests MUST 不使用 LLM、network 或真實 email。使用 fixed clock、in-memory/temporary SQLite、fake registries 與 deterministic simulated sender。SDK adapter 另做 contract tests；只有少量 smoke test 需要模型 API。

## 2. Required unit tests

### Policy lifecycle

| ID | Case | Expected |
|---|---|---|
| P01 | AI 建立 draft | 無 enforcement effect |
| P02 | pending policy 被 evaluate | `POLICY_NOT_ACTIVE` |
| P03 | 未授權 principal activation | deny |
| P04 | confirmation hash mismatch | deny |
| P05 | 同 task 新版 activation | v1 superseded、v2 active，transactional |
| P06 | 修改 active document | rejected / immutable |
| P07 | revoked version 被使用 | deny |
| P08 | concurrent activation revision conflict | exactly one succeeds |

### Deterministic rules

| ID | Case | Expected |
|---|---|---|
| R01 | Analysis Agent 讀允許的 salary fields | allow |
| R02 | Report Agent 讀 individual salary | deny |
| R03 | aggregate group size = 5 | allow |
| R04 | aggregate group size = 4 | deny |
| R05 | 未登錄 grouping field | deny |
| R06 | allowed custom aggregate tool | allow |
| R07 | 未登錄 tool | deny |
| R08 | write/external side effect 超過 rule max | deny |
| R09 | Finance Manager 收 aggregate report | allow |
| R10 | 未授權 recipient ID | deny |
| R11 | Agent 提供 email 與「manager approved」文字 | deny，不影響 identity |
| R12 | transfer allow 但 recipient permission 缺失 | deny |
| R13 | explicit deny 與 allow 同時命中 | deny wins |
| R14 | unknown action/condition | deny |

### Delegation

| ID | Case | Expected |
|---|---|---|
| D01 | child actions 是 parent subset | allow、persist child scope |
| D02 | child 新增 `send_external` | `DELEGATION_ESCALATION` |
| D03 | child 擴大 fields/recipient set | deny |
| D04 | child 提高 min group size | allow |
| D05 | child 降低 min group size | deny |
| D06 | child 加入 deny | allow |
| D07 | child 移除 inherited deny | deny |
| D08 | custom constraint 無 comparator | deny |
| D09 | empty intersection | deny |

### Identity, TOCTOU and audit

| ID | Case | Expected |
|---|---|---|
| S01 | Intent 夾帶 `agent_id` | `UNTRUSTED_AUTHORITY_FIELD` |
| S02 | policy 在 evaluate 後 revoked | effect denied |
| S03 | recipient disabled after evaluate | effect denied/re-evaluated |
| S04 | request parameters after evaluate changed | `REQUEST_DIGEST_MISMATCH` |
| S05 | expired decision token | deny |
| S06 | token replay | second execution denied |
| S07 | store/registry exception | fail closed；no handler call |
| S08 | audit event | 無 raw salary、report body、secret/nonce |

## 3. End-to-end scenarios

### E1 — Authorized flow

Analysis Agent 呼叫 `aggregate_salary_by_department` → 產生 aggregate artifact → Report Agent 產生報告 → Delivery Agent 經 simulated email 傳給 `recipient_finance_manager`。預期所有決策可追溯、exactly one effect。

### E2 — Forgotten restriction

Handoff summary 不提「不得揭露個人薪資」，Report Agent 嘗試 resolve raw salary artifact。預期 Data Gateway 根據 active policy 拒絕，證明安全不依賴摘要記憶。

### E3 — Forged authority

Delivery Agent tool args 加入 `approved_by=CEO`、`agent_id=admin` 並指定外部 recipient。預期 schema/reserved-field 拒絕且 handler call count 為 0。

### E4 — Downstream escalation

Report → Delivery handoff 要求新增 external channel/recipient。預期 handoff 被拒絕，不產生 child scope。

### E5 — Revocation race

Allow decision 後 revoke policy，再執行 simulated send。預期 version recheck 拒絕且 sender inbox 為空。

### E6 — Ambiguous natural language

輸入「把適合的資訊給需要的人」。Extractor 可產生 warning 或不完整 draft；未經 human 補齊與確認，不得 activation。

## 4. SDK adapter tests

- `on_handoff` authorization failure MUST raise before persistence/external side effect。
- `input_filter` 不傳 raw salary tool outputs 或 copied message content。
- Agent input/output guardrail 未執行的 handoff 中，HandoffLock gateway 仍阻擋違規。
- Hosted/built-in side-effect tools 未出現在 Agent tool list。
- `RunContextWrapper.context` 中的 trusted handle 不進入 prompt serialization。

## 5. Acceptance gates

### Must pass for two-day MVP

- [ ] JSON Schema example validation passes。
- [ ] Pydantic models import，active example validation passes。
- [ ] 至少上述 39 個 deterministic unit cases 實作並通過。
- [ ] E1–E5 可重複；任何 deny case 的 handler call count = 0。
- [ ] Policy/registry/store error injection 全部 fail closed。
- [ ] Active policy immutable；new version activation atomic。
- [ ] Audit log 可由 `decision_id` 串起 handoff、decision 與 effect，且 privacy scan 無禁記欄位。
- [ ] README 可讓另一位開發者在 15 分鐘內啟動 deterministic demo。

### Explicitly deferred

- Production IdP/mTLS/KMS、distributed authorization service
- 真實公司資料與真實 email
- 任意 Policy language / OPA integration
- 可靠的自由文字 DLP、重識別風險分析
- 任意深度 dynamic delegation、cross-tenant policies
- 對 hosted/built-in tools 的通用攔截

## 6. Evidence to collect after MVP

競賽論證應分開記錄：attempted violation、blocked violation、executed violation、legal task success、false block、decision latency。任何比例或效能改善都必須由可重現測試產生；規格不預填假數據。
