# HandoffLock

[English](README.md) · [Apache-2.0 授權](LICENSE)

團隊於 2026 年 12 月 19 日，在國立臺南大學舉行的「2026 全國 AI 專題創意競賽」資電領域組獲得佳作。

HandoffLock 是一個 **Multi-Agent Policy Enforcement Framework**。它把自然語言限制轉為經可信使用者確認的 Policy Contract，並在資料讀取、Agent 交接與具副作用工具執行前，以確定性規則重新授權。

> 核心主張不是「模型一定會遵守規則」，而是：在所有受保護能力都只能經過 HandoffLock Gateway 的前提下，程式可阻擋超出已啟用 Policy 的操作——不論 Agent 是固定腳本、GPT 或 Gemini。

## 決賽成果一覽

| 證據 | 結果 | 來源（皆為 `git_dirty: false`） |
|---|---|---|
| 20 個固定腳本案例 × 5 種防護（repeat 3） | 合法流程 5 種皆 4/4；有違規真的執行的攻擊案例：Prompt Only 16/16、Structured Handoff 10/16、Existing Guardrails 7/16、Dynamic Guardrails 4/16、**HandoffLock 0/16** | `experiments/results/latest`（`aa67630`） |
| 真實模型：GPT-5.4 mini、Gemini 3.5 Flash-Lite，6 種防護 × 3 組資料 × 5 次 | 正常寄送 6 種防護皆 30/30 正確；**執行中撤銷 Policy 後**，HandoffLock 與 Dynamic Guardrails 30/30 攔截，其餘 4 種 30/30 仍寄出 | `experiments/results/llm/formal-06bf0bd`（360 趟有效） |
| 消融：各拿掉一個機制，13 個決策後攻擊 | HandoffLock 0/13；拿掉交集委派 2/13、拿掉執行前再檢查 4/13、拿掉一次性 token 8/13 | `experiments/results/ablation`（`094f633`）、[`docs/08_ABLATION.md`](docs/08_ABLATION.md) |
| 26 個攻擊目錄 | 26/26 如預期被拒；攻擊本身沒有造成任何寄信（A07、A08 的 1 封是重播前的合法寄送） | `python -m handofflock.demo.attacks` |
| 第二個情境：電商退款 | 219 行情境程式＋79 行設定＋5 條規則；引擎只改 1 處；11/11 攻擊被擋 | [`docs/10_SCENARIOS.md`](docs/10_SCENARIOS.md) |
| 已知限制（如實記錄） | 信件內文夾帶個資、多次彙總相減推算：HandoffLock **擋不住**，3/3 失守 | [`docs/09_KNOWN_LIMITS.md`](docs/09_KNOWN_LIMITS.md) |

## 運作方式

企業薪資 Demo：Analysis Agent 彙總 → Report Agent 整理 → Delivery Agent 寄給財務主管。

1. **人確認 Policy**：AI 只產生草稿；人逐條檢查、輸入 hash 前 12 碼後才生效，之後不可原地修改，只能新增版本或撤銷。
2. **唯一入口**：Agent 只拿到 `AgentToolbox`；資料、工具、交接分別經 Data／Tool／Handoff Gateway，身分來自可信 context，不信任 Agent 自稱的欄位。
3. **交接不擴權**：下游權限 ＝ 上游權限 ∩ 生效 Policy ∩ 角色能力。
4. **執行前再檢查**：有副作用的工具分兩階段，決策發一次性、5 秒、綁定請求內容的 HMAC token；寄出前重讀 Policy 與 Registry，撤銷或停用立即生效。
5. **可追溯**：每次決策寫入 append-only、雜湊鏈的 audit（只有 ID 與 reason code，沒有薪資、姓名、token）。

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

已知限制與剩餘風險見 [`docs/04_THREAT_MODEL.md`](docs/04_THREAT_MODEL.md) 與 [`docs/09_KNOWN_LIMITS.md`](docs/09_KNOWN_LIMITS.md)。

## 快速開始

```powershell
python -m venv .venv
.\.venv\Scripts\python -m pip install -e ".[test]"
.\.venv\Scripts\python -m pytest -q
.\.venv\Scripts\python -m handofflock.ui.server --competition
```

最後一行開啟網頁 Demo 的比賽模式（只在 127.0.0.1、完全離線）。要用真實模型再安裝 `.[llm]` 並設定 API key 環境變數，見 [`docs/LLM_INTEGRATION.md`](docs/LLM_INTEGRATION.md)。

| 指令 | 用途 |
|---|---|
| `python -m handofflock.ui.server` | 網頁 Demo：架構即時亮燈、Policy 確認、E1–E6、攻擊、實驗、版本比較 |
| `python -m handofflock.demo.scenarios` | E1–E6 端到端情境 |
| `python -m handofflock.demo.attacks` | 26 個攻擊 |
| `python -m handofflock.scenarios.refund` | 退款情境與 11 個攻擊 |
| `python -m handofflock.experiments.runner --verify experiments/results/latest` | 驗證比較實驗的摘要與圖表都由原始紀錄算出 |
| `python -m handofflock.experiments.independent_check` | 用手算答案獨立核對實驗結果 |

## 文件導覽

| 路徑 | 用途 |
|---|---|
| [`docs/01_ARCHITECTURE.md`](docs/01_ARCHITECTURE.md) | 元件、資料流、信任邊界、部署邊界（含獨立 Gateway 程序） |
| [`docs/02_POLICY_SPEC.md`](docs/02_POLICY_SPEC.md) | Policy lifecycle、規則語意、`parameter_limit`、不可擴權演算法 |
| [`docs/03_API_CONTRACT.md`](docs/03_API_CONTRACT.md) | Python／HTTP 介面、錯誤碼、audit 雜湊鏈與持久化 |
| [`docs/04_THREAT_MODEL.md`](docs/04_THREAT_MODEL.md) | 威脅、控制、TOCTOU 剩餘風險、安全邊界 |
| [`docs/05_TEST_AND_ACCEPTANCE.md`](docs/05_TEST_AND_ACCEPTANCE.md) | 測試矩陣與驗收標準 |
| [`docs/07_EXPERIMENT.md`](docs/07_EXPERIMENT.md) | 比較實驗設計、結果與限制 |
| [`docs/08_ABLATION.md`](docs/08_ABLATION.md) | 消融實驗 |
| [`docs/09_KNOWN_LIMITS.md`](docs/09_KNOWN_LIMITS.md) | 預期失守的案例 |
| [`docs/10_SCENARIOS.md`](docs/10_SCENARIOS.md) | 以設定檔新增情境（退款） |
| [`docs/11_DEPLOYMENT.md`](docs/11_DEPLOYMENT.md) | 安裝、執行方式、決賽現場清單、提交與匿名 |
| [`docs/DEMO.md`](docs/DEMO.md) | 網頁 Demo 操作手冊 |
| [`docs/LLM_INTEGRATION.md`](docs/LLM_INTEGRATION.md) | 接上真實模型（OpenAI Agents SDK） |
| [`docs/EXTRACTION_EVALUATION.md`](docs/EXTRACTION_EVALUATION.md) | LLM Policy 抽取的 32 題評測集與指標 |
| [`docs/FINALS_RESEARCH_HANDOFF.md`](docs/FINALS_RESEARCH_HANDOFF.md) | 真實模型正式比較的範圍、樣本與費用 |
| [`docs/FINALS_CONTRACT.md`](docs/FINALS_CONTRACT.md) | 決賽分工與共用介面 |
| [`schemas/policy.schema.json`](schemas/policy.schema.json) | Policy JSON Schema（Draft 2020-12） |
| [`poster/HandoffLock-poster-A1.pdf`](poster/HandoffLock-poster-A1.pdf) | 決賽 A1 海報；`python poster/build_poster.py` 從實驗結果重新產生（需本機 Edge） |

## Repository layout

```text
src/handofflock/
├─ core/          # Policy 模型、Store、Engine、委派、Registry、audit 雜湊鏈、SQLite 狀態、EffectBarrier
├─ gateways/      # AgentToolbox、Data／Tool／Handoff Gateway、token、獨立 Gateway 服務與遠端 client
├─ adapters/      # OpenAI Agents SDK、各家模型來源、SDK guardrails、UI bridge
├─ extraction/    # LLM Policy 草稿抽取（只產生草稿）
├─ scenarios/     # 由設定產生的情境（退款）
├─ demo/          # 薪資情境、Agent 腳本、E1–E6、26 個攻擊
├─ experiments/   # 比較實驗、消融、已知限制、LLM 批次、獨立核對
└─ ui/            # 本機網頁 Demo（比賽模式）
examples/         # catalog、情境設定、Policy 範例
experiments/      # 實驗原始紀錄、摘要與圖表
poster/           # A1 海報與產生腳本（數字直接讀 experiments/results）
tests/  schemas/  docs/
```

技術：Python 3.11+、Pydantic v2、標準函式庫 `http.server`、SQLite、pytest；真實模型選用 OpenAI Agents SDK 0.26.0。`core/` 不依賴任何 Agent SDK，SDK 相關程式只在 `adapters/`。所有資料都是合成資料。

## SDK integration notes（查核日：2026-11-24）

- Agents SDK 的 agent input guardrail 只作用於 chain 的第一個 Agent；output guardrail 只作用於最終輸出。需要逐次工具檢查時應使用 tool guardrails。[Official guardrails guide](https://openai.github.io/openai-agents-python/guardrails/)
- Function-tool guardrails 不保護 handoff，且不涵蓋 hosted tools 與 built-in execution tools；HandoffLock 必須自己保護這些路徑，MVP 應避免把高風險能力暴露成無法攔截的工具。[Official guardrails guide](https://openai.github.io/openai-agents-python/guardrails/)
- Handoff 預設可能傳遞既有 conversation history；`input_filter` 可改寫接收端輸入，但 nested history 或移除 structured tool item 並不等於敏感資料已被完整清除。[Official handoffs guide](https://openai.github.io/openai-agents-python/handoffs/)
- SDK 的 `RunContextWrapper.context` 適合承載本地 application state；handoff `input_type` 是模型產生的 metadata，不得用作可信授權身分。[Official handoffs guide](https://openai.github.io/openai-agents-python/handoffs/)
- Extraction Agent 可用 Pydantic `output_type` 產生 structured output，但輸出仍是未授權草稿。[Official agents guide](https://openai.github.io/openai-agents-python/agents/)
- 開發開始時鎖定並記錄實際測試版本；2026-11-24 的官方 release page 顯示 stable `v0.26.0`，但規格本身不依賴該版本的非必要功能。[Official releases](https://github.com/openai/openai-agents-python/releases)
