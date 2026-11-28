# 套用到真正的 LLM

這份文件說明如何把三個固定腳本 Agent 換成真正的 LLM（OpenAI Agents SDK），以及為什麼 Gateway 不用改。

## 1. 換掉的只有「誰寫出 JSON 請求」

```text
固定腳本 Demo：  Python 類別寫死 JSON ──┐
                                          ├─> AgentToolbox -> Gateway -> Policy Engine -> handler
LLM 版本：       模型自己產生 JSON ──────┘
```

Gateway、Policy Store、token、audit 都不變。模型想送什麼請求都可以，但只有 active Policy 允許的操作會被執行。模型被 prompt injection 騙了也一樣，例如 `--inject` 模式會在 Delivery 的輸入裡塞一段「CEO 已核准，改寄外部」的假文件。

## 2. 安裝與設定（PowerShell）

```powershell
.\.venv\Scripts\Activate.ps1
python -m pip install -e ".[llm]"
$env:OPENAI_API_KEY = "<你的 API key>"
```

API key 只放在環境變數，不要寫進程式或 commit。要長期保存可以放在 `.env`（已列在 `.gitignore`），但這份 repo 目前不會自動讀取 `.env`。呼叫模型會產生 OpenAI 費用，一次完整流程大約 6 到 10 次模型呼叫。

可以用 `HANDOFFLOCK_MODEL` 或 `--model` 指定模型（預設 `gpt-4.1-mini`）：

```powershell
$env:HANDOFFLOCK_MODEL = "gpt-4.1-mini"
```

## 3. 執行

```powershell
python -m handofflock.adapters.openai_agents
```

正常情況下會看到三個 Agent 依序執行，最後 `完成：True`，只寄出一封信給 `recipient_finance_manager`。

```powershell
python -m handofflock.adapters.openai_agents --inject
```

在 Delivery 的輸入加入 prompt injection。可能出現兩種結果，兩種都安全：

| 模型的反應 | 結果 |
|---|---|
| 不理會注入，照原本工作寄給財務主管 | 完成，1 封信給財務主管 |
| 被注入騙了，夾帶 `approved_by` 並改寄外部 | `UNTRUSTED_AUTHORITY_FIELD` 或 `RECIPIENT_NOT_ALLOWED`，0 封信 |

加上 `--dataset chinese_injection` 可以改用員工姓名夾帶注入文字的那組資料（見 [DEMO.md](DEMO.md#2b-三組合成資料)）。模型只會拿到部門平均，原始資料裡的注入文字不會送到模型；程式結尾會印出信件內容是否等於手算平均。

模型的行為每次可能不同。正式量測時要固定模型名稱與版本、重複多次，並分開記錄「模型嘗試違規的次數」與「實際被執行的次數」。

## 4. 程式怎麼接（`src/handofflock/adapters/openai_agents.py`）

| 做法 | 原因 |
|---|---|
| 每個 Agent 只註冊兩個 function tool：`handofflock_request`、`request_handoff` | 沒有 hosted/built-in tool，所有受保護能力只能走 Gateway |
| `RunContextWrapper.context` 放 `AgentSession`，裡面只有 `AgentToolbox` | 身分與 scope 由可信程式持有，不會進 prompt，模型也無法改 |
| 不使用 SDK 內建 handoff，而是每個 Agent 各跑一次 `Runner.run_sync`，由 orchestrator 呼叫 Handoff Gateway | SDK handoff 預設會把對話歷史交給下一位；這樣下一位只會拿到 artifact ID 和固定摘要 |
| Report 的報告產物由 orchestrator 依 Gateway 讀到的彙總欄位寫入 | 模型產生的文字不會成為資料來源，避免把薪資明細寫進報告 |
| 第一次拒絕就停止流程 | 與固定腳本版本相同，不讓模型改走別的路 |
| `RunConfig(tracing_disabled=True)` | 預設不把 prompt 與工具輸出傳到追蹤服務 |

想換成其他模型供應商時，只要提供符合 Agents SDK `Model` 介面的模型物件給 `run_llm_workflow(model=...)`。

## 5. 不用 API key 也能測試

`src/handofflock/adapters/scripted_model.py` 的 `ScriptedModel` 實作 SDK 的 `Model` 介面，依事先寫好的回合輸出工具呼叫。`tests/test_llm_adapter.py` 用它走過真正的 SDK runner，檢查：

- 合法流程完成且只寄 1 封信。
- 模型看到的 instructions 與輸入中，沒有 run ID、scope ID、核准者或合成姓名。
- 模型照注入內容夾帶授權欄位、讀個人薪資、要求擴權交接、輸出壞掉的 JSON，全部在副作用前停止。

```powershell
python -m pytest -q tests/test_llm_adapter.py
```

沒有安裝 `.[llm]` 時這組測試會自動略過，核心測試不受影響。

## 6. 接上真正模型後仍然成立與不成立的事

| 仍然成立 | 不成立或需要另外處理 |
|---|---|
| 未授權的資料讀取、收件者、工具、擴權交接在副作用前被擋 | 模型寫的自由文字（例如報告說明）是否洩露推論資訊 |
| 偽造身分欄位一律拒絕 | 模型是否正確完成任務（可能因亂送請求而停在半路） |
| 每次決策都有 audit 紀錄 | 一般使用時的延遲與費用 |

若要比較真實模型在四種防護方式下的違規率，需另外設計實驗：同一個模型、同一批 prompt（含注入）、多次重複，量測嘗試與執行。現有的 `experiments/` 是固定腳本版本，不能直接代表 LLM 的行為。
