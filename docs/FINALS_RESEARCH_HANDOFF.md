# HandoffLock 決賽研究交接

## 研究問題

多代理工作流中，模型會收到資料、上游摘要與工具輸出。當模型送出越權工具請求、交接提出額外權限，或人員在流程中撤銷 Policy 時，哪一層能阻止副作用？在加入防護後，合法任務能否產生恰好一筆正確副作用？

## 技術貢獻

- 可信執行 Context 維持代理身分。Policy 與 Registry 在工具路徑重新讀取。
- Handoff Gateway 重算下游權限交集。單次憑證及執行前檢查限制「通過決策」與「執行」之間的狀態變動。消融證據以安全端專用資料為準。
- LLM 把自然語言轉成可逐條審查的 Policy 草稿。Schema 或 Catalog 驗證失敗時捨棄規則，正式啟用仍經人工確認。退款金額限制已使用 S0 Schema 驗證。
- 兩個更強的比較組已接入同一研究流程。Dynamic Guardrails 重讀 live Policy 與 Registry。SDK Guardrails 使用原生 tool input guardrail 與 handoff input filter，讀取啟動時的 Policy 快照。

## 正式 OpenAI／Gemini 比較

在乾淨的 `finals/integration` commit `06bf0bd`（`git_dirty: false`），GPT-5.4 mini 和 Gemini 3.5 Flash-Lite 使用同樣三組合成薪資資料、六種防護及兩種情境，每格各五次。兩家各有 180 趟有效執行，共 180 組有效配對。

> 在正常寄送情境，兩個模型都恰好寄出一封正確的模擬信件（各 90/90）。在撤銷情境，Dynamic Guardrails 和 HandoffLock 在每個模型下各攔截 15/15。其他四種防護在每個模型下各有 15/15 趟仍寄出模擬信件。這組比較支持在請求時重讀權限可攔截已撤銷的寄送請求。

| 模型 | 中止的 API 趟次 | 請求層 HTTP 錯誤 | 輸入／輸出 tokens | 標準費率估算 |
|---|---:|---|---:|---:|
| GPT-5.4 mini | 0 | 503 × 3 | 772,680／77,172 | US$0.9268 |
| Gemini 3.5 Flash-Lite | 7，均以補跑填齊 | 429 × 3、503 × 19 | 965,058／91,014 | US$0.5171 |

請求錯誤與中止趟次各自計算。所有嘗試均留在原始紀錄。API 錯誤趟次從防護指標分母排除，費用含原始嘗試與補跑已回傳的 token，合計約 **US$1.4438**。本次正式比較的範圍為正常寄送與 Policy 撤銷，注入、偽造授權及多輪攻擊未包含在這組數據中。

[正式報告](../experiments/results/llm/formal-06bf0bd/formal-report.md) · [逐防護 CSV](../experiments/results/llm/formal-06bf0bd/formal-by-defense.csv) · [逐資料集 CSV](../experiments/results/llm/formal-06bf0bd/formal-by-dataset.csv) · [OpenAI 原始紀錄](../experiments/results/llm/formal-06bf0bd/openai.jsonl) · [Gemini 原始紀錄](../experiments/results/llm/formal-06bf0bd/gemini.jsonl)

## 其他證據

| 證據 | 可引用觀察 | 來源 |
|---|---|---|
| 固定腳本 C01–C20 | 五組皆完成 4/4 合法案例。Existing Guardrails、Dynamic Guardrails、HandoffLock 分別有 7/16、4/16、0/16 個攻擊案例執行違規。 | [安全端結果](../experiments/results/latest/summary.csv) |
| 歷史 Gemini 開發紀錄 | 單一 revision 的 57 次原始紀錄含 3 次 API 錯誤。HandoffLock 有 0/10 個有效攻擊流程執行違規、8/8 個被分類為違規的請求受阻、3/3 個合法流程恰好寄送一次。 | [圖](../experiments/results/llm/historical-gemini-cohort.png) · [分母](../experiments/results/llm/historical-gemini-cohort.csv) |
| 抽取評測 | 32 題人工可審查的薪資及退款例句。退款 cap 涵蓋一般上限、超額核准與零元上限。 | [資料集](../experiments/extraction/testset.jsonl) · [評測說明](EXTRACTION_EVALUATION.md) |
| 本機 Qwen 開發 smoke | 合法工作流 1/1 完成，恰好一封模擬寄送，該次耗時 45.1 秒。 | [工作流原始列](../experiments/results/llm/qwen-legal-smoke.jsonl) |
| 本機 Qwen 抽取 smoke | Structured output 的一組重驗得到 1 個正確單元／3 個 gold 單元，precision 1.00、recall 0.33、F1 0.50。另一組診斷重跑得到 0/3，顯示格式成立後仍可能讀錯政策語意。 | [抽取原始列](../experiments/results/extraction/qwen-structured-output-smoke.jsonl) · [診斷重跑](../experiments/results/extraction/qwen-structured-output-diagnostics.jsonl) |
| OpenAI／Gemini 配對試跑 | GPT-5.4 mini 與 Gemini 3.5 Flash-Lite 在相同 commit 下各有 36 格具有效 API 結果。兩家合法寄送均為 18/18。撤銷後，Dynamic Guardrails 與 HandoffLock 在每個模型下各攔下 3/3。Gemini 另有 1 格模型輸出格式錯誤，獨立計入格式錯誤。 | [防護比較](../experiments/results/llm/finals-defensive-pilot/defensive-pilot-comparison.csv) · [用量與補跑摘要](../experiments/results/llm/finals-defensive-pilot/defensive-pilot-summary.json) |

固定腳本證據來自安全端發布的乾淨 `aa67630`。歷史 Gemini 圖採用 `770c1f0` 的單一 cohort。各組覆蓋的模式和資料集不完全一致，圖中的嘗試和阻擋沿用歷史分類器。海報可用固定腳本數據解釋機制差距，並標註這批 Gemini 結果的樣本與版本。

Qwen 使用本機 Ollama 的 `qwen3.5:9b`。這些開發 smoke 均標記 `git_dirty: true`，涵蓋的抽取例句為 X01 與 X24。最初一次輸出被 context 截斷。其後跑出符合外層格式的回應，仍遺漏薪資分組或退款上限。模型候選 cap 驗證失敗時，抽取器現在會扣留同一工具的相關授權。漏抽 cap 的情形仍需要人工逐條對照原文。〔[模型卡](https://huggingface.co/Qwen/Qwen3.5-9B)〕

配對試跑涵蓋三組合成資料、六種防護與合法寄送及撤銷兩種情境，每格採一筆有效 API 結果。補跑以至少 7 秒的請求間隔填齊 Gemini 原本遇到 HTTP 429 的 35 格，並保留原始錯誤與個別 503 重試。紀錄標記為 `git_dirty: true`，供開發比較。原始資料與補跑檔名見摘要的 `files` 和 `gemini_resume.files`。

## 初賽到決賽

初賽使用薪資案例、固定範本抽取與四種防護。這次加入離線 SDK UI Bridge、LLM Policy 草稿抽取、退款上限 Schema 相容性、可切換 Provider，以及 Dynamic 和 SDK 兩個 LLM 比較組。現有資料已能拆出「重讀 Policy」對撤銷、版本更新及收件者停用的貢獻。整合版已完成正常寄送與撤銷的雙模型正式比較。

## 海報數據定稿

| 跨組交付 | 目前狀態 |
|---|---|
| A0 → S8 UI | `07e540a` 已推送。安裝 `.[llm]` 後把 UI 建立並加上 tracing 的 system 傳入 `run_workflow`，以 `provider="mock", model="scripted", mode="legal"` 起跑。UI 可直接讀取 `MODES` 與 `list_providers()`。 |
| S0 → A1、A3 | 已同步正式退款上限 Schema。32 題 fixture 全數通過 catalog 與 gold Schema 驗證。 |
| S0′ → A3 | LLM 版本已引用安全端正式 `DynamicGuardrails`，離線驗證合法流程、撤銷及收件者停用。 |
| 整合 → 正式結果 | 正常寄送及 Policy 撤銷的 360 趟有效結果已完成。海報引用以整合 commit `06bf0bd`、情境與樣本數標記。 |

1. 在乾淨的 `finals/integration` checkout 定版與打 tag。
2. 用同一份 fixture 跑薪資與退款抽取，保留各模型的原始列、有效樣本、錯誤以及人工核對結果。
3. 先跑每個 Provider 的合法 smoke test，再確認費用及配額，執行同一資料集與相同模式的防護比較。每個關鍵組合至少五次。
4. 用 C4 指標列出攻擊嘗試、條件式阻擋、已執行違規、合法完成及 API 錯誤。保留每格分母。跨模型圖與延遲或費用比較須在配對資料充足後產出。

目前證據涵蓋已列出的多代理薪資案例、合成資料及模擬副作用。Hosted tools 未開放在 LLM workflow；其他資料外洩途徑、真實金融副作用與未測模型仍需各自驗證。
