# 操作手冊：每天怎麼跑出一份 D-Plan

這份文件寫給**負責每天執行 agent 的人**：要準備什麼、指令怎麼下、每一步在做什麼和檢查什麼、出錯怎麼辦。各組件的細節見 `docs/components/`。

---

## 0. 一張圖看懂

```
  人準備的輸入                         agent 自動做的事（python -m dplan.pipeline）
 ┌──────────────────────┐
 │ DataPack（後台下載）  │──┐   ① context    持股 + 收盤價 → PortfolioContext            [程式]
 │ TEJ 匯出檔（data/tej）│  │   ② news       從新聞 API 下載上次決策以來的新聞事實       [程式]
 └──────────────────────┘  ├─► ③ quant      BUY → HOLD → TRIM → SELL → SWAP → 規則檢查  [程式]
                           │   ④ review     LLM 逐檔選擇 → 程式重跑計畫、再檢查         [LLM + 程式]
                           │   ⑤ reasoning  事實、推論、市場觀點、決策 → 委託            [程式]
                           │   ⑥ assemble   組成 D-Plan                                 [程式]
                           │   ⑦ validate   最後檢查 → validation.txt                   [程式]
                           │
                           └─► 通過（結束代碼 0）→ 人把 D-Plan 原封不動上傳到平台
```

- **量化模型產出計畫，LLM 在程式允許的選項內逐檔調整**（不買、少買、多買、延後賣出、小幅加減碼…），程式再用這些選擇重跑計畫、檢查所有規則。D-Plan 不能手動改任何一個字。
- **人只負責兩件事：準備輸入、上傳結果。**
- **每一步都把結果寫到 `runs/<交易日>/`**，任何一步出錯，修正後可以從那一步重跑。
- 不經 LLM 的版本是 `--engine quant`，只在 review **技術失敗**時照 §7 的規則使用。

---

## 1. 第一次設定（只做一次）

| 項目 | 怎麼做 | 確認方式 |
|---|---|---|
| Python 環境 | `conda activate ai-cup`，再 `pip install -r requirements.txt` | `pytest` 全部通過 |
| 隊伍代號 | `config/settings.yaml` 的 `team_id` 是主辦方配發的代號 | 產出的檔名是 `D-Plan_<你的代號>_<日期>.json` |
| TEJ 資料 | 四份匯出檔放進 `data/tej/`（見 §3.2） | `python scripts/dry_run.py --days 1 --engine quant` 跑得出來 |
| LLM 金鑰 | 依 `llm.provider` 設定環境變數：Azure OpenAI 是 `AZURE_OPENAI_API_KEY`，Gemini 是 `GOOGLE_API_KEY`。**不要寫進任何檔案或 commit** | `python -m dplan.llm --ping` 成功 |

> 改了任何參數（`config/quant/*.json`、`config/settings.yaml`）、提示詞（`prompts/`）或程式，都算改版，**要先 commit 再正式跑**。`code_version` 會記錄 git 版本；有沒 commit 的改動時，pipeline 會警告。
>
> **比賽期間不要改 `config/quant/`。** 各模組的狀態檔記錄了設定的雜湊值，設定一改，前一天的狀態就會被拒收（避免新舊門檻混用）。

---

## 2. 每天的時間軸

以「為 10/28（三）產生 D-Plan」為例：

| 時間 | 事件 | 誰 |
|---|---|---|
| 10/27 約 14:30 後 | 證交所、櫃買中心公布 10/27 收盤行情 | 自動抓取 |
| 10/27 TEJ 更新後 | 匯出四份 TEJ 資料（到 10/27 為止的完整歷史），四個 zip 放進 `data/tej/`，執行 `python -m tejprep` | 人 |
| 10/27 約 19:00 | 主辦方結算完成，後台可下載 **DataPack** | 人下載 |
| 10/27 19:30 起 | **繳交時段開放** | |
| 10/27 22:00 後 | 新聞 API 發布 10/27 的新聞批次（10/26 22:00 到 10/27 22:00 的新聞），通常幾分鐘內完成 | 自動抓取 |
| **22:30 後**、準備好就跑 | `python -m dplan.pipeline --date 2026-10-28 --datapack ...` | 人執行 |
| 10/28 **08:55 前** | 上傳 D-Plan（**截止時間**，以主辦方系統為準） | 人上傳 |

- 第一個交易日是 **10/27**，用 10/22（四）的收盤價（10/23 臨時休市）。這一天全現金，agent 會自動建倉 22 檔（見 §5 ②）。
- 每天最多上傳 25 次，以最後一次有效上傳為準；因格式或驗證錯誤被拒收的不算次數。

---

## 3. 每天要準備的輸入

### 3.1 DataPack（必要）

- **怎麼拿：** 後台 →「文件繳交」→「下載資料包」。規格見 `docs/rules/DataPack_規格書_v4.3.md`。
- **內容：** 前一交易日結算後的持股、現金、可交易淨值、前一天委託的結果、違規紀錄。
- **注意：** 如果 `missing` 含 `prev_settlement`，代表還沒結算完，要晚點重新下載。pipeline 會直接拒絕這種檔案。

### 3.2 TEJ 匯出檔（必要，每天更新）

**每天的步驟：**

1. 從 TEJ 匯出四個資料集（**完整歷史**，不是只有新的一天），檔名改成下面這四個，放進 `data/tej/`，覆蓋前一天的 zip：
   `調整股價.zip`、`未調整股價.zip`、`三大法人買賣超.zip`、`月營收盈餘.zip`
2. 執行：
   ```powershell
   conda activate ai-cup
   python -m tejprep
   ```
3. 看畫面上每個資料集的**最後日期**是不是 T-1（月營收是最新的月份），例如：
   ```
   三大法人買賣超: 106 stocks, 124,824 rows, last date 20261001 <- 三大法人買賣超.zip (20261024101432.csv)
   月營收盈餘: 106 stocks, 6,280 rows, last date 202609 <- 月營收盈餘.zip (20261024101500.csv)
   未調整股價: 106 stocks, 124,836 rows, last date 20261001 <- 未調整股價.zip (20261024101402.csv)
   調整股價: 106 stocks, 124,836 rows, last date 20261001 <- 調整股價.zip (20261024101330.csv)
   => 4 dataset(s) written to D:\AICup\data\tej
   ```
   日線資料集的最後日期不一樣時，會多印一行 `warning: the daily datasets end on different dates`，代表有一份沒匯出到同一天，要重新匯出那份。

`tejprep` 把每個 zip 拆成每檔股票一個檔案，**整個資料夾一起取代**：先全部拆到暫存資料夾並讀回比對，四個都成功才換掉舊資料。任何一個 zip 有問題，畫面會顯示 `error: ...` 和 `nothing was replaced`，前一天的資料完全不動，修正 zip 後重跑即可。zip 拆完會保留，重跑結果一樣（說明見 `docs/components/tejprep.md`）。

拆完的結果是四個資料夾，每個資料夾裡每檔股票一個檔案，檔名是 `<代號>_<資料夾名稱>.csv`（UTF-8、逗號分隔）：

| 資料夾 | 例子 | 欄位 |
|---|---|---|
| `調整股價/` | `2330_調整股價.csv` | 證券代碼、年月日、最高價(元)、最低價(元)、收盤價(元) |
| `未調整股價/` | `2330_未調整股價.csv` | 證券代碼、年月日、收盤價(元)、成交值(千元) |
| `三大法人買賣超/` | `2330_三大法人買賣超.csv` | 證券代碼、年月日、外資買賣超市值(百萬)、投信買賣超市值(百萬) |
| `月營收盈餘/` | `2330_月營收盈餘.csv` | 證券代碼、年月、營收發布日、單月營收(千元)、去年單月營收(千元)、近 3月累計營收(千元)、去年近 3月累計營收 |

- **每次都要匯出完整歷史**：除權息後調整股價的歷史會全部重算，所以 `tejprep` 每次都整份取代。不要手動把舊的個股檔放回資料夾：每檔股票在每個資料夾只能有一個檔案，否則量化模型讀取時會報錯（`more than one file for ...`）。
- 106 檔研究池的每一檔，四個資料夾都要有檔案；少一個會報錯（`no file for ...`）。
- 資料一定要涵蓋到 T-1，否則 quant 階段會停下來：`the TEJ export ends at ...; export through ... first`。
- `data/tej/` 不進 git。

### 3.3 新聞事實（自動下載，不用準備）

pipeline 的 news 階段會從隊友的新聞 API（`config/settings.yaml` 的 `news.api_url`）下載新聞事實，人不用做任何事，只要**在 T-1 的 22:30 之後才跑**：API 每天 22:00 截止、整理當天（前一天 22:00 到當天 22:00）的新聞。

- 為 T 下載的是「前一個交易日」到「T-1」這幾天的批次，例如週一會拿到週五、六、日三批；每則新聞只會用到一次。
- **T-1 22:00 之後的新聞（例如美股收盤）不會進來**，它屬於 T 當天的批次，要到 T 的晚上才發布。
- 沒有新聞也照樣跑，LLM 只看量化報告審查。新聞的格式見 `docs/components/news.md`。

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
| `--from-stage <階段>` | 從某一步重跑：`context` / `news` / `quant` / `review` / `reasoning` / `assemble` |
| `--engine quant` | 不經 LLM 審查（階段少了 `news` 和 `review`）。只照 §7 的規則使用 |
| `--runs-dir <資料夾>` | 輸出放在別的資料夾。**試跑一律用這個**（例如 `--runs-dir runs\dryrun`），不要寫進正式的 `runs/` |
| `--news-latest` | 新聞 API 用日期查不到的批次，改用「最新一批」補上（見下面） |

**`--news-latest`：抓最新的新聞批次。** 新聞 API 每天自動產生的批次，有時沒有進日期索引（2026-10-27 時，10/24 之後的批次都是這樣），程式用日期查不到，就會印 `no published batch` 或 `not published yet`，沒有新聞照樣跑完。加上這個參數後，查不到的那天會改看 API 的「最新一批」：它的截止日剛好是 T 要的日子（前一個交易日到 T-1）就用它，畫面印 `NOTE [...] taken from /batches/latest`；最新一批是更早的日子就不用，印 `... not used`，**絕不會拿到範圍以外的新聞**。最新一批只有一批，更早而且沒有索引的日子還是補不回來。

```powershell
python -m dplan.pipeline --date 2026-10-28 --datapack D:\下載\datapack.json --news-latest
python -m dplan.pipeline --date 2026-10-28 --from-stage news --news-latest   # 只重抓新聞，接著跑完
```

API 的日期索引修好之前，**每天都加 `--news-latest`**。它只決定新聞怎麼下載，不影響任何交易規則；用了哪幾批記在 `news/batches.json`（`from_latest`）。

**結束代碼：** `0` 代表通過，可以上傳；`2` 代表沒通過或中途出錯，要看畫面訊息和 `validation.txt`。

正常的畫面大概長這樣：

```
[context]  NOTE ...（需要人注意的事，例如前一天委託被作廢）
[etf]      30 active ETFs, oldest as of 2026-10-27
[context]  NAV 1,003,076,642 | cash 14.51% | 22 holdings
[news]     cutoffs 2026-10-27 | 1 batch(es), 41 facts from 15 sources
[quant]    SIGNAL_BUY | 3 trades | 22 holdings, cash 14.90%, intent hold
[review]   23 stocks, changed {'2382': 'skip'} | 1 LLM call(s), 0 rejected
[reason]   neutral / neutral / hold cash (0.119, 0.179) | 3 decisions, 3 orders, 20 no_trade
[assemble] runs\2026-10-28\D-Plan_TEAM_042_2026-10-28.json
[validate] OK: no findings
=> passed: a human may upload the D-Plan
```

**多天試跑：** `python scripts/dry_run.py --day1 2026-09-15 --days 10` 用真實資料從全現金連跑：每天的委託用**該交易日的真實成交均價**結算（含手續費、證交稅），再模擬一份 DataPack 給隔天，模組狀態也逐日傳下去，最後印出每天的 NAV、現金、檔數、review 改了什麼和 token 用量。
- `--engine quant` 不呼叫 LLM。
- agent 引擎會照常下載新聞；新聞 API 從 2026-09-23 起才有批次，更早的日子沒有新聞。
- 每次試跑寫在自己的資料夾 `runs/dryrun/<引擎>_<第一天>/`，不會碰到正式的 `runs/`。
- TEJ 要涵蓋到最後一個交易日的前一天。模型可能記得歷史行情，所以 agent 試跑只能確認流程可行，不能衡量 LLM 的判斷力。

**不要把試跑寫進正式的 `runs/`。** 程式會從 `runs/` 找「今天之前最新的一天」讀狀態。比賽第一天（DataPack 沒有結算日期、全現金）會自動忽略更早的狀態並印出 `NOTE ... ignored the states of ...`，照樣建倉；但之後的日子不會再過濾，所以比賽前要把 `runs/` 裡比賽以前的日期資料夾移走。

---

## 5. 每一步在做什麼、檢查什麼

### ① context：今天手上有什麼 [程式]

| 做什麼 | 檢查什麼（不通過就停） |
|---|---|
| 讀 DataPack：持股、現金、`nav_tradable` | 隊伍代號、交易日要對；`as_of_date` 必須是前一個交易日；必須已經結算完 |
| 抓前一交易日 150 檔的收盤價，存到 `data/market/<日期>.json`；重跑時讀快取，價格不會變 | 那天必須是交易日；行情已經公布；150 檔都在交易所資料裡 |
| 從 MoneyDJ 更新 30 檔主動 ETF 的持股（Active Share 用）。只拿得到最新一期 | 下載失敗只警告，沿用舊資料 |
| 寫出 `portfolio_context.json`，並備份 `datapack.json` | 持有的股票都要有收盤價 |

**只提醒、不擋**的事項（畫面上的 `NOTE`）：前一天的委託被整批作廢、有個股沒有成交、累計違規天數（3 天就失去資格）、DataPack 和交易所的收盤價不一致。

### ② news：上次決策以來的新聞 [程式]

| 做什麼 | 檢查什麼 |
|---|---|
| 從新聞 API 下載前一個交易日到 T-1 每天的新聞批次，原檔存在 `news/` | 只用已完成、事實也整理好的批次；同一天有好幾批時用最新的 |
| 把各批的 ID 重新編號（S1–S899、O1–O499，和量化事實的 S9xx、O5xx 以上分開），寫出 `sources.json`、`observations.json`、`news_links.json`（每則事實直接提到哪些股票） | 來源要符合官方 Schema、事實要符合格式（數值只能是數字），事實的每個數值都要出現在新聞原文段落裡；不合格的連同引用它的事實一起丟掉，列在 `news/batches.json` |

- **API 連不上（已重試 3 次）只警告、不中斷**，這一天沒有新聞。API 恢復後可以 `--from-stage news` 重跑。
- **畫面出現 `WARNING the news of <T-1> is not published yet`**：太早跑了，T-1 的批次還沒出來。等到批次發布後用 `--from-stage news` 重跑。
- 新聞事實是新聞 API 用它自己的模型整理的，我們只下載、檢查，不再呼叫模型。

### ③ quant：今天要做哪些交易 [程式]

讀 TEJ 和**前一個交易日**的各模組狀態（`runs/<前一天>/quant/next_*_state.json`），依序跑五個模組：

| 模組 | 做什麼 |
|---|---|
| BUY | 106 檔研究池打分數：族群輪動、殘差動能、趨勢、法人、營收；選出買進候選 |
| HOLD | 每檔持股：健康續抱／拉回觀察（最多 3 天）／風險觀察 |
| TRIM | 風險觀察的持股分級減碼 25%／50%／75%；超過上限的減到 9.5% |
| SELL | 硬風險立即出清；嚴重弱化、減碼後仍弱要連續 2 天才出清 |
| SWAP | 合併成一份計畫：賣出、補到 20 檔、現金配置到約 20%、最多一組換股；訊號不夠時用「合規配置」補足檔數和現金 |

- **第一天**（沒有持股、也沒有前一天的狀態）自動改成建倉：買 20 檔，現金約 20%。
- 價格：持股用 DataPack 的收盤價，其他股票用交易所的 T-1 收盤價（和 D-Plan 委託公式用的價格一樣）；TEJ 只用來算因子。
- 最後用和 Validator 同一套規則檢查計畫：官方股數公式、賣超、150 檔、現金、檔數、單檔上限、Active Share。**計畫沒通過就停**，原因印在畫面上，也寫在 `quant/quant_plan.json`。
- 族群超過 30% 只會是漲價造成的，列成 `NOTE`，不會擋。

### ④ review：LLM 逐檔審查 [LLM + 程式]

LLM 看到每檔的事實、計畫要做什麼和量化模型的理由，加上新聞事實（直接提到那檔的新聞會列在那檔底下），對每一檔從允許的選項中選一個並寫理由（規則見 `docs/components/review.md`）：

| 選擇 | 效果 |
|---|---|
| follow / keep | 照計畫／不交易 |
| delay | 今天不賣（一般減碼、非硬風險出清），最多連續 2 天 |
| skip | 今天不買，3 個交易日內都不會被買 |
| less / more | 少買／多買 |
| add / reduce | 健康持股加／減約 1% NAV；減碼後 3 天內不會被買回 |
| reject | 放棄今天的機會換股 |

| 程式檢查 | 不合格時 |
|---|---|
| 每檔都要回答、選項是那檔允許的；硬風險出清和超限減碼只能 follow | 附上原因重問，最多 3 次 |
| 引用的事實 ID 存在，而且包含那檔自己的事實 | 同上 |
| 和計畫不同的不超過 5 檔 | 同上 |
| 用這些選擇重跑的計畫要通過所有規則 | 同上（`[PLAN] ...`） |

LLM 不寫權重和股數；posture（intent、現金區間）也由程式依最後的計畫決定。

### ⑤ reasoning：寫成 D-Plan 的各層 [程式]

| 層 | 怎麼產生 |
|---|---|
| sources | TEJ（vendor）、證交所／櫃買中心的收盤行情，以及新聞事實的來源 |
| observations | 只寫數字和事實：研究池站上 20 日均線的比例、族群輪動前三名，以及每檔持股和交易股票的報酬、均線距離、法人、營收 |
| market_view | posture 依計畫決定（淨買賣超 ±2% 內是 hold；現金區間是委託後預估現金 ±3%）；regime、stance 和文字由 LLM 寫（quant 引擎改用規則和模板） |
| inferences | 每檔一筆：LLM 審查時寫的理由；沒有審查到的（例如被跳過的股票換成另一檔）用模板寫出模組的判斷和數字 |
| decisions / no_trade | 計畫裡的每一列是一筆 decision，其他持股都放 no_trade；`funding_for` 只在換股、而且資金缺口真的存在時才標 |

接著由 ConstraintChecker 用官方公式產生委託，含手續費和證交稅，用內部限制檢查：

| 檢查 | 官方上限 | 我們的內部標準 |
|---|---|---|
| 持股檔數 | 20–30 | 20–30 |
| 單檔權重 | 10%（2330 是 25%） | 9.5%（2330 是 24.5%） |
| 現金比 | 0–25% | 2–25% |
| 委託後現金落在自己宣告的區間、淨買賣方向符合 posture | ✔ | ✔ |
| Active Share ≥ 15%（和每檔主動 ETF 分別比，前 10／前 15 大都算，取最低） | ✔ | 低於 25% 提醒 |
| 賣出不超過持股、只買 150 檔內的股票、每檔昨日持股都有交代 | ✔ | ✔ |
| `funding_for` 的資金缺口確實存在 | ✔ | ✔ |
| 因漲價超重滿 3 天必須減碼（官方寬限 5 天） | | ✔ |

**沒通過就停**（原因寫在 `reasoning.json`）。

### ⑥ assemble：組成 D-Plan [程式]

- 只留下真的被引用的事實和推論，引用鏈是 order → decision → inference → observation → source。
- 所有 ID 重新編成 S1、O1、I1、D1… 的連續編號，引用一起改寫。
- `agent_metadata`：review 用的模型和 token 數、執行時間、`code_version`。quant 引擎沒有呼叫 LLM，所以是 `other` / `dplan-quant-EXCEL106`。

### ⑦ validate：上傳前最後一關 [程式]

用**官方標準**（不加緩衝、不算手續費，和主辦方收件時的估算方式一樣）再檢查一次：

| 層 | 檢查 |
|---|---|
| 官方 JSON Schema | 欄位、型別、格式 |
| 文件規則 | ID 連續且不重複、引用都存在、`content_as_of` 不晚於完成時間、檔名正確 |
| 決策規則 | 委託和決策的方向一致、同一檔不重複 |
| 組合規則 | 上面 ⑤ 的各項（官方上限） |
| 委託公式 | 每筆股數重新獨立計算，必須和官方公式一致 |

結果寫在 `validation.txt`。**REJECT（會被拒收）和 WARN（會被記警告）都不放行**，只有 INFO 可以通過。

---

## 6. 產出的檔案（`runs/<交易日>/`）

| 檔案 | 內容 |
|---|---|
| `datapack.json` | 當天用的 DataPack 原檔 |
| `portfolio_context.json` | 持股、現金、淨值、收盤價 |
| `run.json` | 這次執行的開始時間 |
| `news/<批次>.json`、`news/batches.json` | 新聞 API 的原檔；用了哪些批次、ID 對照、丟掉了什麼和原因 |
| `sources.json`、`observations.json`、`news_links.json` | 重新編號後的新聞來源、事實、事實直接提到的股票 |
| `quant/*_signals.csv`、`combined_sell_plan.csv`、`swap_plan.csv`、`swap_pairs.csv` | 每個模組的完整結果 |
| `quant/quality.json` | 每個模組的資料、設定雜湊和檢查紀錄 |
| `quant/next_{hold,trim,sell,swap}_state.json` | **明天要讀的狀態**，不能刪 |
| `quant/compliance.txt`、`quant/quant_plan.json` | 計畫的規則檢查結果；計畫摘要（LLM 審查前） |
| `review.json` | LLM 的選擇、理由、呼叫紀錄、被退回的答案 |
| `review/` | 用 LLM 的選擇重跑的計畫（同樣的檔案）和 `next_review_state.json`（**明天要讀**：封鎖和延後天數） |
| `review_rejected.json` | 只在 review 最後放棄時出現：每次被退回的答案和原因 |
| `reasoning.json` | 事實、推論、市場觀點、決策、委託和 ConstraintChecker 的結果 |
| `D-Plan_<隊伍>_<日期>.json` | **要上傳的檔案** |
| `validation.txt` | Validator 的結果 |

這些檔案都要保留：入圍後的審查需要證明決策是 agent 自己做的，而且和當時的程式版本一致。**`quant/` 的狀態檔是隔天的輸入**，少了它，隔天會把持股當成第一次看到（觀察期、減碼基準、出清意圖都會重來）。

---

## 7. 出錯怎麼辦

| 狀況 | 處理 |
|---|---|
| `error: ... not settled yet` | DataPack 還沒結算，晚點重新下載 |
| `TWSE has no data ...` | 收盤行情還沒公布，或那天不是交易日 |
| `download failed after 3 attempts` | 交易所連線一直失敗（已自動重試 3 次）。過幾分鐘再重跑 |
| `the TEJ export ends at ...` | TEJ 還沒匯出到 T-1：重新匯出 zip、執行 `python -m tejprep`，再用 `--from-stage quant` 重跑 |
| `python -m tejprep` 顯示 `error: ...` | zip 有問題（裡面不只一個 CSV、欄位數不對、找不到證券代碼欄位），訊息會指出哪一個 zip 和第幾行。舊資料沒有被動到，重新匯出那個 zip 後重跑 |
| `[news] WARNING the news API failed` | 新聞 API 連不上，這次沒有新聞、照樣跑完。來得及就等 API 恢復後 `--from-stage news` 重跑；來不及就上傳沒有新聞的版本 |
| `[news] WARNING the news of ... is not published yet` | 太早跑了：等 T-1 的批次發布（22:00 後幾分鐘）再 `--from-stage news --news-latest` 重跑。加了 `--news-latest` 還是這樣，而且畫面說最新一批是更早的日子，代表 API 當天的批次還沒產生或失敗了，請維護 API 的隊友確認 |
| `the quant plan does not pass` | 計畫有未解決的問題或違反規則，原因在訊息和 `quant/quant_plan.json`。這代表模型或資料有問題，要查原因、修程式後重跑 |
| `previous state ...`（`StateError`） | 前一天的狀態不能用：設定改過、隊伍代號不同，或拿到同一天的狀態。不要刪狀態檔來繞過，先查原因 |
| `review: answer rejected after 3 attempt(s)` 或 LLM 呼叫失敗（網路、額度） | 先重跑 `--from-stage review` 一次。**仍然失敗就改用 `--engine quant --from-stage reasoning`**，交出純量化計畫。這條規則事先定好、每次照做；**不可以**兩種都跑完再挑一份 |
| `fail the ConstraintChecker` | D-Plan 的各層沒通過檢查，原因在訊息和 `reasoning.json`，代表 reasoning 有 bug |
| `=> NOT passed` | 看 `validation.txt`，找出原因、修正後重跑。**不可以手改 D-Plan** |
| 截止前怎麼都跑不出來 | 最後手段：`python -m dplan.fallback --date <T> --context runs/<T>/portfolio_context.json`，產生「全部不動、不下單」的 D-Plan（引用快取的 T-1 收盤行情；也可以加 `--sources <檔案>`）。第一個交易日（全現金）不能用 |

**可以重跑和不可以重跑的情況：**
- ✅ **可以：** 因為技術問題重跑，例如程式錯誤、資料沒更新、輸入有誤。同一天重跑永遠讀前一天的狀態，結果不會因為重跑而改變。
- ❌ **不可以：** 跑好幾次、挑一份比較喜歡的交易結果。這等於人工介入交易決策。

---

## 8. 上傳前檢查清單

- [ ] 結束代碼是 0，畫面顯示 `passed`
- [ ] 檔名的隊伍代號正確
- [ ] 畫面沒有出現 `uncommitted changes` 警告
- [ ] 看過畫面上的 `NOTE`（委託作廢、違規天數、族群超限等）
- [ ] 上傳的是 `runs/<交易日>/` 裡**原封不動**的 D-Plan

---

## 9. 還沒完成、要注意的地方

- **新聞只到 T-1 22:00：** 之後的新聞（美股收盤、盤前消息）要到 T 的晚上才會發布，T 的決策看不到。
- **LLM 的部分沒辦法可靠回測：** 模型可能記得歷史行情，所以它的影響範圍有上限（每天最多 5 檔、每檔約 1%）。
- **策略回測由其他人負責：** 模型參數是規格的起始設定，還沒驗證績效。
- **Active Share 的底線（15% 或 20%）和前 10／15 大還沒定案：** 目前前 10、前 15 都算，取比較嚴格的結果；底線用比賽辦法的 15%。
- **10/21 系統開放測試：** 屆時要下載真的 DataPack 核對格式，並試上傳一次，確認拒收和警示的判定標準。
- **比賽前清空 `runs/` 裡的試跑：** 例如 `runs/2026-10-01/`。第一天會忽略它們，但留著容易混淆。
