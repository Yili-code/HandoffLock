# 部署與決賽現場手冊

HandoffLock 是本機程式：Python 3.11 以上（開發用 3.12）、Pydantic v2、標準函式庫 `http.server`、SQLite。沒有外部服務、沒有資料庫伺服器；Demo 與所有實驗都能離線執行。

## 1. 安裝

Windows PowerShell，在 repository 根目錄：

```powershell
python -m venv .venv
.\.venv\Scripts\python -m pip install -e ".[test]"
.\.venv\Scripts\python -m pytest -q
```

要用真實模型時再加 `.[llm]`（OpenAI Agents SDK 0.26.0）。沒有安裝時，LLM 相關測試會略過，其餘照常執行。

## 2. 執行方式

| 情境 | 指令 | 說明 |
|---|---|---|
| 網頁 Demo | `python -m handofflock.ui.server` | 只綁 `127.0.0.1:8765`，每個 POST 都要頁面內的 session token |
| 決賽現場 | `python -m handofflock.ui.server --competition` | 比賽模式：引導步驟、大字、固定腳本 Agent，**完全離線** |
| 保留 Policy | 加 `--db policies.db` | 已確認的 Policy 存在檔案；此時「一鍵重置」會拒絕，不會刪檔 |
| 獨立 Gateway 程序 | Python：`build_demo(transport="http")` | Gateway、handler 與金鑰在另一個程序，代理程序只拿到 handle（見 `01_ARCHITECTURE.md` 第 7 節） |
| 持久化狀態 | Python：`build_demo(state_dir=...)` | Policy、audit 雜湊鏈、已用 nonce、委派範圍、Registry 版本存在 `state_dir/handofflock.sqlite`，重啟後延續 |

## 3. 金鑰與網路

- API key 只從環境變數讀：`OPENAI_API_KEY`、`GEMINI_API_KEY`、`ANTHROPIC_API_KEY`；本機 Ollama 用 `HANDOFFLOCK_OLLAMA_MODEL`。
- key 不寫進檔案、JSONL、log 或網頁回應。網頁只顯示每個模型來源「可不可用」與原因。
- 不要 commit `.env`。repo 只放合成資料，沒有真實個資。
- 比賽規定不使用中國的 AI 產品；本機模型請用 `gpt-oss:20b` 等非中國模型。

## 4. 驗證（定版與合併前都要過）

```powershell
python -m pytest -q
python -m handofflock.experiments.runner --verify experiments/results/latest
python -m handofflock.experiments.independent_check
python -m handofflock.experiments.ablation.runner --verify experiments/results/ablation
python -m handofflock.experiments.independent_check --ablation-results experiments/results/ablation
```

引用的數據都必須來自 `finals/integration` 上 `git_dirty: false` 的 commit，並以版本 tag 標記（`FINALS_CONTRACT.md` 第四節）。

## 5. 決賽現場檢查清單

**前一天**
- [ ] 在比賽要用的電腦上，從定版 tag 重新 clone、安裝，跑第 4 節的驗證。
- [ ] 拔掉網路，用 `--competition` 把 7 個引導步驟完整跑一次。
- [ ] 確認 port 8765 沒有被佔用；被佔用時改用 `--port 8766`。
- [ ] 準備備案：Demo 影片離線檔、第二台電腦或 USB 上的同一份 repo。

**上台前**
- [ ] 啟動 `python -m handofflock.ui.server --competition`，先按「① 重置」。
- [ ] 瀏覽器縮放調到觀眾看得清楚；比賽模式已放大字體。
- [ ] 真實模型只當加分展示：網路或額度出問題時直接改用固定腳本，海報數據不受影響。

**展示順序（約 5 分鐘）**：① 重置 → ② 人類確認 Policy → ③ 合法流程 → ④ 交接擴權被擋 → ⑤ 即時撤銷 → ⑥ 拿掉交集會怎樣 → ⑦ 八個版本比較。

## 6. 疑難排解

| 狀況 | 處理 |
|---|---|
| `port 8765 已經被另一個程式使用` | 關掉另一個伺服器，或加 `--port 8766` |
| PowerShell 擋下 `Activate.ps1` | 直接用 `.\.venv\Scripts\python -m ...` |
| 模型來源顯示「尚未設定 …」 | 在啟動伺服器的同一個視窗設定環境變數後重啟；或改用固定腳本 |
| 頁面顯示「invalid session token」 | 伺服器重啟過，重新整理頁面 |

## 7. 提交、權限與匿名

**匿名**：repo 內的程式、文件與實驗紀錄都不含姓名、學校、email 或帳號（提交前用下面的搜尋再確認一次）。會留下身分的只有 **git 歷史的作者欄位**與 **GitHub repo 網址**，所以要交給評審的程式碼請用匿名匯出，不要直接給 repo 連結：

```powershell
git archive --format=zip -o HandoffLock-finals.zip <定版 tag>
git grep -nIiE "<姓名>|<學校>|<帳號>|@gmail" <定版 tag>
```

`git archive` 只包含該版本的檔案，沒有 commit 歷史與作者資訊。海報、作品說明書與 Demo 影片也不放姓名、學校與 repo 網址。

**repo 權限**：決賽結束前維持 private，只開給兩位組員；評審需要時給匿名匯出的 zip。

**授權**：尚未選定授權條款（repo 沒有 `LICENSE`，代表保留所有權利）。要開源時再由組員一起決定並加上 `LICENSE`。
