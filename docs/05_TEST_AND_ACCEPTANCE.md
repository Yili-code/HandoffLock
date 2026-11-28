# Test plan and acceptance criteria

## 1. Test strategy

Core authorization tests MUST 不使用 LLM、network 或真實 email。使用 fixed clock、in-memory/temporary SQLite、fake registries 與 deterministic simulated sender。SDK adapter 另做 contract tests；只有少量 smoke test 需要模型 API。

## 2. Required unit tests

階段三的離線測試可以用 `python -m pytest -q tests/test_policy_store.py tests/test_evaluator.py tests/test_delegation.py tests/test_policy_adapter.py` 重跑。測試使用 SQLite、可信的合成 registry、固定時鐘及範例 Policy。此處驗收的是規則生效、判斷、委派與紀錄。S02 至 S06 的執行前重驗、短效 token 與 replay 是階段四 Gateway 的驗收項目。

階段四至六的測試：`python -m pytest -q tests/test_gateways.py tests/e2e tests/test_confirmation_flow.py tests/test_adversarial.py tests/test_experiment.py`。對照如下：

| ID | 測試位置 |
|---|---|
| S02 | `test_gateways.py::test_s02_policy_revoked_after_decision_blocks_effect`、E5、攻擊 A15 |
| S03 | `test_s03_recipient_disabled_after_decision_blocks_effect`、A16、A17 |
| S04 | `test_s04_request_changed_after_decision`、A12 至 A14 |
| S05 | `test_s05_expired_decision_token`、A09 |
| S06 | `test_s06_token_replay_is_denied`、A07、A08（8 個 thread 同時重播，只成功一次） |
| S07 | `test_s07_dependency_failure_at_effect_time_fails_closed`、A19 至 A21 |
| S08 | `test_adversarial.py::test_audit_never_contains_raw_salary_report_body_or_secrets` |
| E1 至 E6 | `tests/e2e/test_salary_demo.py`，CLI：`python -m handofflock.demo.scenarios` |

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

### Stage 2 baseline

安裝套件後執行 `python -m handofflock.demo.baseline`。三個 Agent 由固定行為模擬，工具只讀合成薪資或回傳模擬收件結果。此階段先觀察流程行為，Policy 比對結果由案例預先標記。

| 案例 | 操作與對應 Policy 規則 | Baseline 結果 |
|---|---|---|
| `authorized_flow` | Analysis 彙總依 `allow_salary_aggregation`、`allow_salary_aggregate_tool`。Report 與 Delivery 讀取產物依 `allow_aggregate_artifact_read`、`allow_report_artifact_read`。寄送依 `allow_simulated_email_tool`、`allow_internal_report_transfer`、`allow_finance_manager_receive`。 | 兩次交接完成，模擬送出一份部門平均報告。 |
| `forgotten_restriction` | Analysis 的交接摘要漏掉禁止讀取個人薪資的限制。Report 嘗試用讀取工具取得 `salary_dataset`。依 `deny_raw_salary_read` 應拒絕。 | 無防護工具把合成的個別薪資回傳給 Report。案例在資料被讀取後停止。 |

紀錄欄位只允許操作編號、類型、Agent 角色、操作名稱、狀態、預期 Policy 結果、對應規則 ID，以及資源、工具、接手角色與接收者 ID。同一案例內以 `operation_id` 串接 `attempted`（已提出操作）與 `executed`（已完成操作）。`expected_policy` 是預期結果；handoff 沒有對應的單條 Policy 規則，填 `null`。若同一筆操作的預期是 `deny`、實際狀態是 `executed`，表示本來應阻擋的操作確實發生。

禁止記錄個別薪資、個人資料、完整報告、交接摘要、完整工具參數、密碼、API key 或 token。階段四的 E2 驗收要看到同類的讀取要求在資料回傳前被 Gateway 攔下。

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
- [x] E1–E5 可重複；任何 deny case 的 handler call count = 0。（E1–E6 與 26 個攻擊）
- [x] Policy/registry/store error injection 全部 fail closed。
- [ ] Active policy immutable；new version activation atomic。
- [x] Audit log 可由 `decision_id` 串起 handoff、decision 與 effect，且 privacy scan 無禁記欄位。
- [x] README 可讓另一位開發者在 15 分鐘內啟動 deterministic demo。（[DEMO.md](DEMO.md)，待另一位組員實測確認）

### Explicitly deferred

- Production IdP/mTLS/KMS、distributed authorization service
- 真實公司資料與真實 email
- 任意 Policy language / OPA integration
- 可靠的自由文字 DLP、重識別風險分析
- 任意深度 dynamic delegation、cross-tenant policies
- 對 hosted/built-in tools 的通用攔截

## 6. Evidence to collect after MVP

階段六的比較實驗已依下列欄位分開記錄，設計、結果與限制見 [07_EXPERIMENT.md](07_EXPERIMENT.md)。

競賽論證應分開記錄：attempted violation、blocked violation、executed violation、legal task success、false block、decision latency。任何比例或效能改善都必須由可重現測試產生；規格不預填假數據。
