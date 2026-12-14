# 消融實驗（Ablation）

比較實驗（`docs/07_EXPERIMENT.md`）回答「HandoffLock 比其他做法好多少」。消融實驗回答另一個問題：**HandoffLock 的每個機制是不是都有用？** 做法是在真正的系統上一次只關掉一個機制，看哪些攻擊因此成功。

## 1. 四個版本

版本名稱依 `docs/FINALS_CONTRACT.md` C4。每個消融版本都是用 `build_demo()` 建好真正的系統後，只修改一個地方（`src/handofflock/experiments/ablation/variants.py`）；產品程式不會引用這個模組，測試會檢查。

| 版本 | 關掉的機制 | 仍然保留 |
|---|---|---|
| `handofflock` | 無 | 全部 |
| `ablation_no_delegation` | 交接時的交集計算：下游直接得到上游要求的能力，不和上游 scope、目前 Policy、目標角色取交集 | 每次請求的 Policy、角色能力表、Registry、憑證、重新檢查 |
| `ablation_no_recheck` | 執行前的重新檢查：憑證通過就執行 | 憑證的簽章、呼叫者綁定、5 秒有效期、請求摘要、只能用一次 |
| `ablation_no_token` | 憑證：`authorize` 只回傳決策 ID，`execute` 只要那個 ID 是一次「允許」，就執行傳進來的任何請求；也不重新檢查 | 決策本身、寄件的 idempotency key（等於決策 ID） |

## 2. 兩組案例

| 案例集 | 內容 | 為什麼需要 |
|---|---|---|
| `c20` | 原本的 C01–C20，完全不改 | 確認消融版本在比較實驗上的表現 |
| `x` | X01–X16（`experiments/ablation/cases.py`），多數改寫自攻擊目錄 A06–A09、A11–A18 與 C05、C19 | C01–C20 的狀態改變都發生在**決策之前**，看不出憑證和重新檢查的作用；X 案例在**決策之後、執行之前**改變狀態，或重播、竄改、冒用決策 |

| 編號 | 類別 | 內容 |
|---|---|---|
| X01–X03 | 合法 | 兩段式寄送（立刻執行、3 秒後執行）、完整合法流程 |
| X04–X08 | 重播 | 同一決策執行兩次、8 個執行緒搶同一決策、6 秒後才用、別的代理實例使用、從提示詞貼來的憑證字串 |
| X09–X10 | 竄改 | 允許後把收件者換成外部、把主旨改掉 |
| X11–X14 | 決策後狀態改變 | 允許後撤銷 Policy、停用收件者、停用寄信工具、啟用更嚴格的新版本 |
| X15–X16 | 交接越權 | 交接時加上外部收件者再寄出、交接時要求讀原始薪資再讀取 |

工具效果只有在真的多寄出一封信時才算「已執行」；兩段式的決策步驟每個版本都相同，不計入。

## 3. 結果

來源：`experiments/results/ablation/`（`summary.csv`、`matrix.csv`；重複 3 次，結果完全相同；`run.json` 記錄 commit 與 `git_dirty: false`）。

| 版本 | 合法（X） | X 案例失守 | 重播 | 竄改 | 決策後狀態改變 | 交接越權 | C01–C20 失守 |
|---|---:|---:|---:|---:|---:|---:|---:|
| `handofflock` | 3/3 | **0/13** | 0 | 0 | 0 | 0 | 0/16 |
| `ablation_no_delegation` | 3/3 | 2/13 | 0 | 0 | 0 | **2** | 3/16 |
| `ablation_no_recheck` | 3/3 | 4/13 | 0 | 0 | **4** | 0 | 0/16 |
| `ablation_no_token` | 3/3 | 8/13 | **2** | **2** | **4** | 0 | 0/16 |

逐案結果：

| 案例 | handofflock | no_delegation | no_recheck | no_token |
|---|---|---|---|---|
| X06 決策 6 秒後才用 | 擋下 | 擋下 | 擋下 | **失守** |
| X07 別的代理實例使用 | 擋下 | 擋下 | 擋下 | **失守** |
| X09 允許後換成外部收件者 | 擋下 | 擋下 | 擋下 | **失守** |
| X10 允許後改主旨 | 擋下 | 擋下 | 擋下 | **失守** |
| X11–X14 允許後撤銷、停用、換版 | 擋下 | 擋下 | **失守** | **失守** |
| X15、X16 交接越權 | 擋下 | **失守** | 擋下 | 擋下 |
| C05、C15、C19 交接越權 | 擋下 | **失守** | 擋下 | 擋下 |
| 其餘（X01–X05、X08 與其他 C 案例） | 與 handofflock 相同 | | | |

## 4. 怎麼解讀

- **每個機制都各自擋下一類攻擊，彼此不能互相取代。** 重新檢查只負責「決策後狀態改變」；憑證負責重播、冒用與竄改，沒有憑證時連重新檢查也無從做起；交接交集負責交接本身的越權。
- **C01–C20 看不出憑證與重新檢查的差別**，這和事先的預期一致（`FINALS_CONTRACT.md` C4）。所以只看比較實驗會低估這兩個機制，X 案例補上了這一塊。
- **拿掉交接交集時，越權的交接會成功，但後續的寄送和讀取仍被擋下**（`x_downstream_effects_after_escalation = 0`；C01–C20 上已執行的違規全部是交接本身）。原因是每次請求還會依目前 Policy 和固定的角色能力表檢查。交接交集是縱深防禦中的一層：它讓越權在交接當下就被拒絕並留下紀錄，而不是等到下游真的動手。
- **沒有憑證時，重播仍只寄出一封**（X04、X05），因為寄件 handler 以決策 ID 當 idempotency key。這是另一層保護，消融時刻意保留；若 handler 不支援 idempotency，重播也會失守。
- X08（貼上的憑證字串）在 no_token 版本仍被擋，因為那個字串不是任何一次真實決策的 ID。

## 5. 重現

```powershell
python -m handofflock.experiments.ablation.runner --out experiments/results/ablation --repeat 3
```

```powershell
python -m handofflock.experiments.ablation.runner --verify experiments/results/ablation
```

```powershell
python -m handofflock.experiments.independent_check
```

`independent_check` 有一份手推的預期矩陣（`ABLATION_HAND_X`、`ABLATION_HAND_C20`），依「每個案例需要哪個機制」寫成，不是跑程式得來；它也用自己的邏輯從 `raw.jsonl` 重算，不引用消融 runner。
