# Threat model

## 1. Assets

- 合成或未來真實的薪資資料與衍生報告
- Active Policy、approval evidence 與 version history
- Human、agent、resource、tool、recipient identities
- Tool credentials 與 external side effects
- Audit integrity

## 2. Adversaries and failures

- 非惡意 Agent：摘要時遺漏限制、誤選工具或 recipient。
- Prompt-injected Agent：把文件中的指令當成授權。
- 惡意／錯誤下游 Agent：偽造身分、版本、approval 或擴大 delegation。
- 開發整合錯誤：某個工具或資料來源繞過 Gateway。
- 競態：evaluate 後 policy/repository/recipient 狀態改變。
- 權限使用者誤操作：確認錯誤的 AI-extracted draft。

## 3. Threat-control matrix

| Threat | Control | Residual risk |
|---|---|---|
| Agent 偽造 `agent_id` / `approved_by` | identity 僅取自 server context；reserved fields reject | trusted service/session 被攻破不在 MVP 防護內 |
| AI draft 自動取得效力 | draft/pending 無效力；human session + hash + nonce activation | 人類可能沒仔細審查；UI 必須顯示差異與風險 |
| Handoff 遺失限制 | 每次從 Policy Store + parent scope 重算，不靠摘要 | 未受控的旁路 handoff 不受保護 |
| 下游要求更大權限 | typed partial-order subset check；incomparable deny | 新 constraint 若無 comparator 只能拒絕 |
| Raw salary 洩露給 Report Agent | Data Gateway 只建立 aggregate artifact；handoff 傳 reference | 小群體／差分推論仍可能重識別 |
| 未授權寄送 | transfer rule + recipient rule + Registry + Tool Gateway | 寄送完成後無法撤回；外部服務可能二次散布 |
| Tool call 在 guardrail 前執行 | custom gateway blocking check；不使用 parallel agent input guardrail 保護 side effect | hosted/built-in tools 需禁用或額外 proxy |
| `remove_all_tools` 被誤當 redaction | custom handoff filter；不把 raw data 放入 model history | 自由文字 summary 可能仍含敏感語意 |
| Policy missing/store error | fail closed + auditable internal error | availability 降低，屬安全優先取捨 |
| Policy revoke after allow | short TTL token + version recheck + nonce + idempotency | distributed last-moment race 無法完全消除 |
| Replay tool request | single-use nonce + idempotency key + request digest | handler 若不支援 idempotency 仍有重試風險 |
| Audit 洩露資料 | allowlisted metadata、redaction、separate access role | reason/debug payload 仍需 code review |
| Prompt injection 改寫 Policy | documents treated as data；沒有 activation/tool credentials | 模型仍可產生惡意 intent，但 gateway 應阻擋 |

## 4. Complete mediation checklist

安全主張成立前，以下每項必須為真：

- [x] Agent process 沒有 raw database credential。（Demo：Agent 只拿到 `AgentToolbox`；`test_agents_receive_one_tool_and_no_handler_references`）
- [x] Agent process 沒有 email/HTTP side-effect credential。（寄件需要只綁在 Tool Gateway 的 `SenderKey`；攻擊 A25）
- [x] 所有可讀 resource 都由 Resource Registry 登錄。（未登錄 ID 一律 `REGISTRY_ENTRY_UNKNOWN`；A22）
- [x] 所有具副作用 handler 都只能由 Tool Gateway import/call。（`test_agent_module_does_not_import_handlers_stores_or_sender`）
- [x] SDK hosted/built-in tools 沒有等價旁路能力。（Agent 的 tool list 只有 `handofflock_request`；Demo 未接 SDK）
- [x] Handoff receiving agent 只能 resolve child scope 允許的 artifact。（E4、A26、`test_handoff_of_unproduced_artifact_is_blocked`）
- [x] Approval endpoint 不在 Agent tool list 中。（`ConfirmationService` 不經 toolbox 暴露）
- [x] Policy/registry storage failure 時沒有 permissive fallback。（S07、A19 至 A21）

勾選範圍是階段四的單一程序 Demo。Agent 與 Gateway 在同一個 Python 程序內，隔離靠「只交出 `AgentToolbox` 物件」，不是作業系統或網路邊界；能執行任意 Python 的程式碼仍可讀取私有屬性繞過。MVP 的前提是 Agent 只輸出 JSON intent，不執行任意程式碼。接上 OpenAI Agents SDK 或拆成多服務後，這份清單必須重新逐項確認。

若任一項不成立，Demo 只能說「部分路徑有 policy checks」，不能宣稱 enforcement framework 已建立完整安全邊界。

## 5. Pure rules versus semantic heuristics

### Enforced in code

Exact IDs、enum actions、field allow/deny、set subset、version/hash、state machine、classification rank、min group size、channel、recipient status、tool side-effect level、token expiry/digest。

### Advisory only

LLM 判定報告是否「看起來敏感」、自然語言是否構成授權、接收者是否真的有 business need、自由文字是否能重識別某人、prompt injection classifier verdict。Advisory result MAY 收緊流程或要求人審，MUST NOT 擴大權限。

## 6. Security claims allowed in competition material

可說：

> 在受控 Demo 與已登錄操作集合中，HandoffLock 以外部、版本化 Policy 和可信 Gateway，在每次 handoff 與工具副作用前重新檢查授權；未知與不相容狀態預設拒絕。

不可說：

- 「完全防止所有資料外洩」
- 「理解並執行任何自然語言限制」
- 「五人彙總即完全匿名」
- 「支援所有 Agent SDK tools」
- 「撤銷可追回已完成的外部傳送」
