# 操作手冊：每天怎麼跑出一份 D-Plan

這份文件寫給**負責每天執行 agent 的人**：要準備什麼、指令怎麼下、每一步在做什麼和檢查什麼、出錯怎麼辦。各組件的細節見 `docs/components/`。

---

## 0. 一張圖看懂

```
  人準備的輸入                         agent 自動做的事（python -m dplan.pipeline）
 ┌─────────────────────┐
 │ DataPack（後台下載） │──┐   ① context    持股 + 收盤價 → PortfolioContext   [程式]
 │ sources.json（隊友） │  │   ② analysis   市場觀點 + 個股推論                [LLM]
 │ observations.json   │──┼─► ③ decision   交易決策 → 委託（官方公式）        [LLM + 程式檢查]
 └─────────────────────┘  │   ④ assemble   組成 D-Plan                        [程式]
                          │   ⑤ validate   最後檢查 → validation.txt          [程式]
                          │
                          └─► 通過（結束代碼 0）→ 人把 D-Plan 原封不動上傳到平台
```

- **人只負責兩件事：準備輸入、上傳結果。** 交易內容全部由 agent 決定，D-Plan 不能手動改任何一個字。
- **每一步都把結果寫到 `runs/<交易日>/`**，任何一步出錯，修正後可以從那一步重跑。

---

## 1. 第一次設定（只做一次）

| 項目 | 怎麼做 | 確認方式 |
|---|---|---|
| Python 環境 | `conda activate ai-cup`，再 `pip install -r requirements.txt` | `pytest` 全部通過 |
| 隊伍代號 | `config/settings.yaml` 的 `team_id` 改成主辦方配發的代號（目前是 `TEAM_TBD`） | 產出的檔名是 `D-Plan_<你的代號>_<日期>.json` |
| LLM 金鑰 | 設定環境變數 `GOOGLE_API_KEY`。**不要寫進任何檔案或 commit** | `python -m dplan.llm --ping` 成功 |
| 模型 | `config/settings.yaml` 的 `llm.model`；可用的模型用 `python -m dplan.llm --list-models` 查 | 同上 |

> 改了提示詞（`prompts/`）、模型或任何參數，都算改程式，**要先 commit 再正式跑**。`code_version` 會記錄 git 版本；有沒 commit 的改動時，pipeline 會警告。

---

## 2. 每天的時間軸

以「為 10/28（三）產生 D-Plan」為例：

| 時間 | 事件 | 誰 |
|---|---|---|
| 10/27 約 14:30 後 | 證交所、櫃買中心公布 10/27 收盤行情 | 自動抓取 |
| 10/27 約 19:00 | 主辦方結算完成，後台可下載 **DataPack** | 人下載 |
| 10/27 19:30 起 | **繳交時段開放** | |
| 隊友準備好後 | `sources.json`、`observations.json` 放進 `runs/2026-10-28/` | 隊友 / 人 |
| 準備好就跑 | `python -m dplan.pipeline --date 2026-10-28 --datapack ...` | 人執行 |
| 10/28 **08:55 前** | 上傳 D-Plan（**截止時間**，以主辦方系統為準） | 人上傳 |

- 第一個交易日是 **10/27**，因為 10/26 是光復節補假。10/27 用的是 10/23（五）的收盤價。
- 每天最多上傳 25 次，以最後一次有效上傳為準；因格式或驗證錯誤被拒收的不算次數。

---

## 3. 每天要準備的輸入

全部放在 `runs/<交易日>/` 底下（例如 `runs/2026-10-28/`），DataPack 可以放在任何地方。

### 3.1 DataPack（必要）

- **怎麼拿：** 後台 →「文件繳交」→「下載資料包」。規格見 `docs/rules/DataPack_規格書_v4.3.md`。
- **內容：** 前一交易日結算後的持股、現金、可交易淨值、前一天委託的結果、違規紀錄。
- **注意：** 如果 `missing` 含 `prev_settlement`，代表還沒結算完，要晚點重新下載。pipeline 會直接拒絕這種檔案。

### 3.2 `sources.json`（必要，隊友提供）

官方格式的 sources 清單，也就是 D-Plan 裡 `sources` 那一段的格式。每一筆至少要有 `source_id`、`authority`、`url`、`content_as_of`。

### 3.3 `observations.json`（必要；ObservationModule 完成前先手寫）

從 sources 擷取出的事實，只寫事實、不寫判斷，數字放在 `values`：

```json
{
  "observations": [
    {
      "obs_id": "O1",
      "source_ref": ["S1"],
      "topic": "us_overnight",
      "statement": "費城半導體指數 -1.8%、那斯達克 100 -0.9%",
      "values": {"SOX_chg_pct": -1.8, "NDX_chg_pct": -0.9}
    }
  ],
  "llm_calls": []
}
```

- `source_ref` 必須是 `sources.json` 裡真的有的 `source_id`。
- **模型只會根據這裡的事實做判斷。** 沒有出現在 observations 的股票，不會被列為買進候選。第一天要建倉 20 檔以上，所以 observations 必須涵蓋足夠多檔個股。
- `topic` 只能用小寫英文、數字和底線。

---

## 4. 執行

```powershell
conda activate ai-cup
python -m dplan.pipeline --date 2026-10-28 --datapack D:\下載\datapack.json
```

| 指令 | 用途 |
|---|---|
| `--datapack <檔案>` | 比賽期間每天用 |
| `--initial` | 賽前試跑：當作全現金開局，不需要 DataPack |
| `--from-stage <階段>` | 從某一步重跑：`context` / `analysis` / `decision` / `assemble` |

**賽前試跑：** `python scripts/dry_run.py --day1 2026-09-15 --days 5` 會用真實行情、真實模型連跑指定的天數（預設從 10/15 起跑 2 天）：
- 第 1 天：全現金建倉。
- 每一天的委託都用**該交易日的真實成交均價**結算（含手續費、證交稅），再模擬一份 DataPack 給下一天接著跑。最後一天也照樣結算。
- 跑完會印出總結：每天的市場判斷、委託筆數、收盤後淨值、當日報酬、現金比、持股檔數，以及總報酬和同期 150 檔等權平均的比較、總 token 用量。中途某天失敗時，會停在那天，總結只列出已完成的天數。

sources 和 observations 由行情自動產生，結果寫在 `runs/dryrun/`。最後一天的成交均價要等那天收盤後才有，所以最後一天不能是今天以後的日子。

**試跑過去日期時會跳過還沒掛牌的股票：** `dry_run.py` 會傳 `allow_unlisted=True`。股票池裡那天還不在交易所資料裡的股票（例如 3718 中光電投控在 9 月前還是 5371），會當成沒有行情、不能買，並印出 `UserWarning`。正式執行 `python -m dplan.pipeline` 不會這樣做，遇到一律報錯。

**試跑過去日期的限制：** 主動 ETF 持股只拿得到最新一期，所以 Active Share 用的是試跑當下的最新持股，不是那一天的持股，數字僅供參考。

**結束代碼：** `0` 代表通過，可以上傳；`2` 代表沒通過或中途出錯，要看畫面訊息和 `validation.txt`。

正常的畫面大概長這樣：

```
[context]  NOTE ...（需要人注意的事，例如前一天委託被作廢）
[etf]      30 active ETFs, oldest as of 2026-10-27
[context]  NAV 999,795,141 | cash 13.53% | 22 holdings
[analysis] neutral / neutral / hold cash (0.03, 0.08) | 6 inferences
[decision] 3 decisions, 3 orders, 20 no_trade | 1 LLM call(s)
[assemble] runs\2026-10-28\D-Plan_TEAM_042_2026-10-28.json
[validate] OK: no findings
=> passed: a human may upload the D-Plan
```

---

## 5. 每一步在做什麼、檢查什麼

### ① context：今天手上有什麼 [程式]

| 做什麼 | 檢查什麼（不通過就停） |
|---|---|
| 讀 DataPack：持股、現金、`nav_tradable` | 隊伍代號、交易日要對；`as_of_date` 必須是前一個交易日；必須已經結算完 |
| 抓前一交易日 150 檔的收盤價，存到 `data/market/<日期>.json`；重跑時讀快取，價格不會變 | 那天必須是交易日；行情已經公布；150 檔都在交易所資料裡 |
| 從 MoneyDJ 更新 30 檔主動 ETF 的持股（Active Share 用）。只拿得到最新一期，沒有歷史資料 | 下載失敗只警告，沿用舊資料 |
| 寫出 `portfolio_context.json`，並備份 `datapack.json` | 持有的股票都要有收盤價 |

**只提醒、不擋**的事項（畫面上的 `NOTE`）：
- 前一天的委託被整批作廢。
- 有個股沒有成交。
- 累計違規天數（3 天就失去資格）。
- DataPack 和交易所的收盤價不一致。

### ② analysis：今天市場怎麼看 [LLM，兩次呼叫]

| 呼叫 | 產出 | 程式檢查 |
|---|---|---|
| 第 1 次 | **market_view**：regime、stance、posture（淨曝險意圖 + 委託後現金區間） | 引用的 obs_id 存在；現金區間在 2%–25% 內、下限 ≤ 上限；現金超過 25% 時（例如第一天）意圖必須是 increase |
| 第 2 次 | **inferences**：個股推論。第 1 次的 posture 會原文放進提示詞，作為必須遵守的承諾 | 引用的 obs_id 存在；股票在 150 檔內；**每一檔持股都至少被一條推論涵蓋** |

- 模型會同時看到我們的 ETF 策略（`config/etf_strategy.yaml`），以及前 3 天的 D-Plan 摘要，避免反覆翻多翻空。
- 答案不合格時，會把問題附回提示詞重問，每次呼叫最多重問 2 次；還不合格就停止。

### ③ decision：今天做哪些交易 [LLM + 程式]

模型只回答「哪一檔、BUY/ADD/TRIM/SELL_ALL、目標權重、根據哪條推論」，**股數一律由程式用官方公式算**：

```
目標股數 = floor(目標權重 × 前日淨值 ÷ 前日收盤價 ÷ 1000) × 1000
委託股數 = 目標股數 − 目前持股
```

接著由 ConstraintChecker 模擬成交（**含手續費和證交稅**），用**比官方嚴格的內部標準**檢查：

| 檢查 | 官方上限 | 我們的內部標準 |
|---|---|---|
| 持股檔數 | 20–30 | 20–30 |
| 單檔權重 | 10%（2330 是 25%） | 9.5%（2330 是 24.5%） |
| 現金比 | 0–25% | 2–25% |
| 委託後現金落在自己宣告的區間 | ✔ | ✔ |
| 淨買賣方向符合 posture（hold 時差額 ≤ 2% NAV） | ✔ | ✔ |
| Active Share ≥ 15%（和每檔主動 ETF 分別比，前 10 / 前 15 大都算，取最低） | ✔ | 低於 25% 提醒 |
| 賣出不超過持股、只買 150 檔內的股票 | ✔ | ✔ |
| 每檔昨日持股都要出現在 decisions 或 no_trade（擇一） | ✔ | ✔ |
| `funding_for`（為了買別檔而賣）的資金缺口確實存在 | ✔ | ✔ |
| 每筆決策引用的推論確實在講這檔股票 | | ✔ |
| 決策換算後要有委託（股數不變就該放進 no_trade） | | ✔ |
| 因漲價超重**滿 3 天**必須減碼（官方寬限 5 天） | | ✔ |

不合格就把違規清單交回模型重寫，**最多重試 3 次**。

### ④ assemble：組成 D-Plan [程式]

- 只留下真的被引用的事實和推論，引用鏈是 order → decision → inference → observation → source。
- sources 只保留官方欄位，內部欄位一律拿掉。
- 所有 ID 重新編成 S1、O1、I1、D1… 的連續編號，引用一起改寫。
- 填好 `agent_metadata`：模型、token 用量、執行時間、`code_version`。

### ⑤ validate：上傳前最後一關 [程式]

用**官方標準**（不加緩衝、不算手續費，和主辦方收件時的估算方式一樣）再檢查一次：

| 層 | 檢查 |
|---|---|
| 官方 JSON Schema | 欄位、型別、格式 |
| 文件規則 | ID 連續且不重複、引用都存在、`content_as_of` 不晚於完成時間、檔名正確 |
| 決策規則 | 委託和決策的方向一致、同一檔不重複 |
| 組合規則 | 上面 ③ 的各項（官方上限） |
| 委託公式 | 每筆股數重新獨立計算，必須和官方公式一致 |

結果寫在 `validation.txt`。**REJECT（會被拒收）和 WARN（會被記警告）都不放行**，只有 INFO 可以通過。

---

## 6. 產出的檔案（`runs/<交易日>/`）

| 檔案 | 內容 |
|---|---|
| `datapack.json` | 當天用的 DataPack 原檔 |
| `portfolio_context.json` | 持股、現金、淨值、收盤價 |
| `run.json` | 這次執行的開始時間 |
| `market_analysis.json` | 市場觀點、推論、LLM 呼叫紀錄、被退回的答案 |
| `decisions.json` | 決策、委託、模擬結果、LLM 呼叫紀錄、被退回的答案 |
| `D-Plan_<隊伍>_<日期>.json` | **要上傳的檔案** |
| `validation.txt` | Validator 的結果 |
| `analysis_rejected.json` / `decision_rejected.json` | 只在某一步最後放棄時出現：每次被退回的答案和原因 |

這些檔案都要保留：入圍後的審查需要證明決策是 agent 自己做的，而且和當時的程式版本一致。

---

## 7. 出錯怎麼辦

| 狀況 | 處理 |
|---|---|
| `error: ... not settled yet` | DataPack 還沒結算，晚點重新下載 |
| `TWSE has no data ...` | 收盤行情還沒公布，或那天不是交易日 |
| `download failed after 3 attempts` | 交易所連線一直失敗（已自動重試 3 次）。過幾分鐘再重跑 |
| `missing ...observations.json` | 輸入檔沒放好 |
| `answer rejected after N attempt(s)` | 模型多次答不出合格答案。原因看 `*_rejected.json`；修正輸入或程式後，用 `--from-stage analysis` 或 `decision` 重跑 |
| LLM 呼叫失敗（網路、額度） | 直接重跑同一個指令，可以加 `--from-stage` 跳過已完成的步驟 |
| `=> NOT passed` | 看 `validation.txt`，找出原因、修正後重跑。**不可以手改 D-Plan** |
| 截止前怎麼都跑不出來 | 最後手段：`python -m dplan.fallback --date <T> --context runs/<T>/portfolio_context.json --sources runs/<T>/sources.json`，產生「全部不動、不下單」的 D-Plan。第一個交易日（全現金）不能用 |

**可以重跑和不可以重跑的情況：**
- ✅ **可以：** 因為技術問題重跑，例如程式錯誤、API 失敗、輸入資料有誤。
- ❌ **不可以：** 跑好幾次、挑一份比較喜歡的交易結果。這等於人工介入交易決策。

---

## 8. 上傳前檢查清單

- [ ] 結束代碼是 0，畫面顯示 `passed`
- [ ] 檔名的隊伍代號正確（不是 `TEAM_TBD`）
- [ ] 畫面沒有出現 `uncommitted changes` 警告
- [ ] 看過畫面上的 `NOTE`（委託作廢、違規天數等）
- [ ] 上傳的是 `runs/<交易日>/` 裡**原封不動**的 D-Plan

---

## 9. 還沒完成、要注意的地方

- **ObservationModule 還沒做：** observations 暫時手寫，要等確認 sources 的原文內容從哪裡來。手寫時要特別注意數字和來源一致。
- **Active Share 的底線（15% 或 20%）和前 10／15 大還沒定案：** 目前前 10、前 15 都算，取比較嚴格的結果；底線用比賽辦法的 15%。照熱門 AI 股集中建倉，結果可能低於 15%，會被擋下。
- **10/21 系統開放測試：** 屆時要下載真的 DataPack 核對格式，並試上傳一次，確認拒收和警示的判定標準。
