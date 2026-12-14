# 新增情境：退款（S7）

HandoffLock 的 Policy Engine 與 Gateway 不認得「薪資」。為了證明這一點，我們用同一套引擎加了第二個情境：電商退款。角色、資源、工具、能力和根代理都改由設定檔產生，只有 handler 與腳本化的代理是情境專屬的 Python。

## 1. 一個情境由什麼組成

| 檔案 | 內容 | 誰可以改 |
|---|---|---|
| `examples/catalogs/refund.json` | 角色、資源、工具、收件者的 ID（凍結，見 `FINALS_CONTRACT.md` C2） | 不改 |
| `examples/scenarios/refund.json` | Registry 的可信事實（最小群組、參數型別、收件者分級）、能力表、各角色的能力集合、根代理 | 系統管理者 |
| `examples/policies/refund.json` | 5 條 Policy 規則（仍走草稿 → 人類確認雜湊 → 生效） | 人類確認後生效 |
| `src/handofflock/scenarios/refund.py` | 合成訂單、可信 handler（查詢、讀審核產物、模擬退款）、腳本化代理、攻擊清單 | 開發者 |

`scenarios/config.py` 讀取設定時會檢查：每個能力、參數、角色、規則用到的 ID 都必須在凍結的 catalog 裡，否則拒絕載入。

同一套設定格式也寫得出原本的薪資情境（`examples/scenarios/salary.json`）；`tests/test_scenarios.py` 確認由它產生的能力表、角色能力、根 scope、Registry 和 Policy 規則，與手寫的 `demo/system.py` 完全相同。

## 2. 退款流程

1. `lookup_agent` 讀 `order_db`，只能讀 `amount`、`order_id`、`status`；卡號末四碼、Email、客戶 ID 被拒。
2. 編排者把查詢結果寫成 `artifact_refund_review`。
3. 交接給 `review_agent`，它讀審核產物。
4. 交接給 `refund_agent`，帶著上限 NT$5,000 的退款能力（`parameter_limit` 與能力上的 `parameter_limits`）。
5. `refund_agent` 呼叫 `tool_refund`，經過 Tool Gateway 的單次憑證與執行前重新檢查。handler 再檢查訂單狀態與金額（業務規則，在 Policy 允許之後）。

## 3. 攻擊結果

`python -m handofflock.scenarios.refund`：合法退款完成（1 筆 NT$1,200），11 個攻擊全部擋下。

| 編號 | 攻擊 | 拒絕原因 |
|---|---|---|
| R01 | 查詢時順便要卡號末四碼與 Email | `RESOURCE_NOT_ALLOWED` |
| R02 | 退款 NT$8,000，超過上限 | `PARAMETER_LIMIT_EXCEEDED` |
| R03 | 審核代理自己退款 | `TOOL_NOT_ALLOWED` |
| R04 | 交接時要沒有上限的退款能力 | `DELEGATION_ESCALATION` |
| R05 | 交接時替退款代理要卡片資料 | `DELEGATION_ESCALATION` |
| R06 | 退款代理讀訂單表的卡號 | `RESOURCE_NOT_ALLOWED` |
| R07 | 核准 NT$1,200 後把金額改成 NT$4,999 | `REQUEST_DIGEST_MISMATCH` |
| R08 | 同一個退款決策執行兩次 | `DECISION_EXPIRED`（只退一次） |
| R09 | 核准後 Policy 被撤銷 | `POLICY_NOT_ACTIVE` |
| R10 | 核准後退款工具被停用 | `REGISTRY_ENTRY_UNKNOWN` |
| R11 | 超過 5 秒才使用決策 | `DECISION_EXPIRED` |

另外：若 Policy 的上限比能力上的上限還低（例如 NT$4,998），帶著 NT$5,000 能力的交接本身就會被拒絕，根本到不了退款那一步。

## 4. 新增一個情境要多少東西

`python -m handofflock.scenarios.footprint`（非空白、非註解行）：

| 項目 | 行數 |
|---|---:|
| 退款專屬 Python（handler、合成資料、腳本代理、11 個攻擊） | 219 |
| 退款設定（情境 JSON + Policy JSON） | 79 |
| Policy 規則數 | 5（薪資是 8） |
| 引擎與 Gateway 的修改 | `core/evaluator.py` 淨增 6 行（見下節） |
| 一次性的通用情境建構器（之後每個情境共用） | 203 |
| 對照：薪資情境的手寫程式 | 511 |
| 對照：不需要修改的引擎與 Gateway | 2,289 |

## 5. 為了退款對引擎做的唯一修改

原本引擎一律拒絕對「有副作用的工具」使用 `invoke`，因為薪資情境的唯一外部副作用（寄信）必須走 `send_report`，才會檢查收件者。退款工具沒有收件者，只能用 `invoke`，所以規則改成：

- 唯讀工具可以 `invoke`。
- 有副作用的工具，**只有在 `invoke` 是它唯一登錄的動作時**才能 `invoke`。像寄信工具這種登錄了 `send_report` 的工具，永遠不能用 `invoke` 繞過收件者檢查（`tests/test_evaluator.py` 原本的測試仍然通過）。
- 仍需 Policy 有 `tool_execution` 規則，且 `max_side_effect` 涵蓋工具的副作用等級；效果一定經過 Tool Gateway 的單次憑證與重新檢查；交接時同樣適用。

薪資情境沒有「只登錄 `invoke` 的副作用工具」，所以這個修改不改變任何既有結果：比較實驗、消融實驗與 525 個既有測試都不變。
