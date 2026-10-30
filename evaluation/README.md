# Quant 歷史回測｜組員使用說明

這份工具讓組員使用**原專案的 Quant 五個模組**（BUY／HOLD／TRIM／SELL／SWAP），在本機 TEJ 歷史資料上逐日重跑，並比較不同策略條件、輸出 NAV、圖表及異常紀錄。

> **先說清楚：這是離線 Quant 研究回測，不含 LLM 或新聞。** 它不呼叫 Azure、OpenAI、新聞 API，也不會下載 TEJ。不是主辦方的 PIT／VWAP／合規回測；目前已知成交容量問題使部分績效不可採信。

## 1. 第一次使用（照做即可）

**環境：** Ubuntu、Python 3.11 以上、專案本身的股票池與 TEJ 資料。在專案根目錄執行：

~~~bash
python3.11 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt -r evaluation/requirements.txt

# 第一次只測 3 個 TEJ 交易日
BACKTEST_MAX_DAYS=3 bash evaluation/run_backtest.sh
~~~

已有可用的 `.venv`，不用再建立。入口會**自動執行 18 項回測單元測試與 Ruff**，然後才啟動回測；不需另外執行測試指令。

先確認 `data/tej/` 已備妥四類逐股 CSV（`調整股價`、`未調整股價`、`三大法人買賣超`、`月營收盈餘`）。若只持有舊版合併匯出，先依照 [TEJ 拆檔說明](../docs/components/tejprep.md) 處理。**舊檔請保留，勿在原件目錄直接執行會整批替換資料夾的 `prepare()`；請先在獨立暫存位置處理並核對。**

執行後到 `runs/evaluation/t07_quant_system_日期時間/index.html` 開啟圖表；異常先看 `issues.csv`。Shell 退出碼 **3** 可能表示流動性或交易品質未過關，而不是腳本無法執行。

## 2. 怎麼設計自己的回測實驗？

### 2.1 支援的參數

**在專案根目錄**，使用 `BACKTEST_...=值 bash evaluation/run_backtest.sh` 指定。全部為**單次執行的環境變數**，不會改動原本 Quant 策略或專案設定檔。

| 參數 | 作用 | 預設／限制 |
| --- | --- | --- |
| `BACKTEST_START` | 選擇第一個決策交易日，格式 `YYYY-MM-DD` | 不指定：選最早符合條件的日期 |
| `BACKTEST_END` | 最後一個決策交易日，含該日 | 不指定：使用資料中最後一個符合條件的日期 |
| `BACKTEST_MAX_DAYS` | **最多**測幾個 TEJ 交易日，不是日曆日 | 不指定：跑選定區間全部；指定需至少 2 |
| `BACKTEST_CAPACITY` | 成交容量假設 | `t1_rule_proxy`（預設）或 `trade_day_strict` |
| `BACKTEST_OUTPUT` | 指定此次結果資料夾 | 不指定：`runs/evaluation/t07_quant_system_時間戳`；指定路徑不可已存在 |

**重要語意：** 先按照 START／END 篩出符合條件的交易日，再取最前面 MAX_DAYS 天。`BACKTEST_MAX_DAYS=24` 是「最多 24 個交易日」，不是自動產生多個 24 日滑動視窗。如果起迄區間不足 24 個有效交易日，就只會跑其中可用的天數；不足 2 日則停止並報錯。

### 2.2 常見實驗，直接複製

**A. 先確認程式可執行（3 交易日，僅流程測試）**

~~~bash
BACKTEST_MAX_DAYS=3 bash evaluation/run_backtest.sh
~~~

**B. 固定起日，跑最多 24 個交易日（單一視窗）**

~~~bash
BACKTEST_START=2024-01-02 BACKTEST_MAX_DAYS=24 \
BACKTEST_OUTPUT=runs/evaluation/demo_2024_24d \
bash evaluation/run_backtest.sh
~~~

**C. 指定完整日期區間（區間內所有符合條件的交易日）**

~~~bash
BACKTEST_START=2024-01-02 BACKTEST_END=2024-06-28 \
BACKTEST_OUTPUT=runs/evaluation/demo_2024_h1 \
bash evaluation/run_backtest.sh
~~~

**D. 80 日成交風險診斷，比較兩種容量模型**

~~~bash
BACKTEST_START=2024-01-02 BACKTEST_MAX_DAYS=80 \
BACKTEST_CAPACITY=t1_rule_proxy \
BACKTEST_OUTPUT=runs/evaluation/capacity_t1_2024 \
bash evaluation/run_backtest.sh

BACKTEST_START=2024-01-02 BACKTEST_MAX_DAYS=80 \
BACKTEST_CAPACITY=trade_day_strict \
BACKTEST_OUTPUT=runs/evaluation/capacity_strict_2024 \
bash evaluation/run_backtest.sh
~~~

`BACKTEST_OUTPUT` 路徑**每次必須不同**，程式會拒絕覆寫既有輸出。上述 2024 日期是**指令示範，不代表一定有完整的有效行情或一定能成交**。若不指定 START／END／MAX_DAYS，就是跑資料中可用的完整區間，可能涵蓋數年；首次使用**不建議直接跑完整區間**。

### 2.3 我最多可以測多久？

- 可以測 **3 日、24 日、80 日、指定半年或多年**；程式沒有固定只能測 24 日或一年。
- **實際最早／最晚日期取決於本機 TEJ 歷史匯出**，不是 GitHub Commit 日期，也不是新聞 API 的日期。
- 程式在所選交易日前要求至少 **200 個 TEJ 交易日暖機**，且首次符合條件的 T−1 至少有 **85 檔**研究池股票具正價格及成交額；因此**不能保證從資料第一天就開始回測**。
- 當日 Quant 決策使用 T−1 以前的資料，模擬在 T 日以**未調整收盤價作代理成交**。這不等同真實成交價格或主辦方 VWAP。
- 每次新的實驗從 **NT$10 億現金、零持股**開始，不會承接另一個實驗的持倉，也不會自動沿時間滑動建立多組視窗。
- 執行結束請以 `report.json` 的 `metadata.run_start`、`run_end`、`expected_sessions`、`sampled_sessions` 確認**真正跑到的日期及天數**，不要只看下指令時設定的日期。
- 指定 MAX_DAYS 的測試會標 `debug_only`。**少於 40 個交易日不會產生完整有效的整體績效評分**，但仍可用來確認執行與診斷流程。

## 3. 資料到底從哪裡來？

### 3.1 此工具實際讀取的資料

| 輸入 | 來源及位置 | 在回測中的用途 |
| --- | --- | --- |
| 調整股價 | **TEJ 歷史匯出**，`data/tej/調整股價/<股票代碼>_調整股價.csv` | Quant 的歷史價格、技術指標與訊號 |
| 未調整股價 | **TEJ 歷史匯出**，`data/tej/未調整股價/` | T−1／T 收盤價、成交值與成交容量、NAV |
| 三大法人買賣超 | **TEJ 歷史匯出**，`data/tej/三大法人買賣超/` | Quant 法人相關訊號 |
| 月營收盈餘 | **TEJ 歷史匯出**，`data/tej/月營收盈餘/` | 已發布營收的 Quant 訊號 |
| 106 檔研究股票池 | `data/buy_universe_106.csv` | 決定研究候選股票及分組 |
| 150 檔可交易清單 | `data/universe.json` | 原 Quant 合規檢查使用的股票範圍 |
| 五個 Quant 模組設定 | `config/quant/*_module_config.json` | 原策略權重、窗口、門檻與交易規則 |

TEJ 逐股檔需為 **UTF-8（可含 BOM）、逗號分隔**，四類資料每檔股票都必須存在，營收資料夾名稱為 `月營收盈餘`。資料格式以 [實際讀取器](../src/dplan/quant/data.py) 為準，舊 UTF-16 合併匯出不可直接當作新版讀取器的逐股輸入。

**這支回測不會呼叫 TEJ API，也不會自動補缺失行情。** 缺少必要股票／價格會停止或記錄不可用，不會默默拿隔日價格補上。每次輸出中的 `metadata.data_fingerprint` 和 `metadata.configs` 可以用來辨認當次資料與五個模組設定的雜湊。

**歷史資料限制：** 106 檔研究池是現有固定股票池，不是每年當時的官方選股名單。調整後股價可能被後來的公司行動重算，尚未證明歷史版本完全無前視偏誤。因此即使可以測多年，也不等於具有正式樣本外或 PIT 效力。

### 3.2 新聞到底來自哪裡？此工具會用嗎？

**本回測工具：完全沒有使用新聞。** `evaluation/quant_system_study.py` 只執行 Quant；**不存在** `BACKTEST_NEWS=on`、`BACKTEST_MODEL=gpt` 等參數，不能用它直接比較「有新聞／沒新聞」或 GPT-5.4 mini／GPT-5.4。

團隊**另一套**正式 Agent Pipeline 的新聞來源如下，供理解整體系統：

| 項目 | 實際位置／機制 |
| --- | --- |
| 新聞服務 | 團隊的 **News／Observation API**，不是 TEJ 行情 |
| API 入口 | `https://ai-cup-news-api-ei7y5tclaa-de.a.run.app` |
| 設定檔 | `config/settings.yaml` 的 `news.api_url` |
| 下載與驗證程式 | `src/dplan/news.py` |
| 新聞內容 | API 的批次 `sources`（來源紀錄）與 `observations`（整理後事實），不是回測器自行抓新聞網頁 |
| Agent 存檔 | `runs/<交易日>/sources.json`、`observations.json`、`news_links.json`，以及 `news/` 批次紀錄 |
| 新聞時間規則 | 為交易日 T 取得**前一交易日至 T−1** 的批次，各批次以台北時間 **22:00** 為截止點；T−1 22:00 後的新聞不會放進 T 當日計畫 |

新聞 API 的 `sources` 可能記錄個別媒體文章及證據片段，具體新聞**原始發布單位、文章 URL、批次時間和涵蓋率必須看那次的 sources／batch 才能確認**，不能只看到有 Observation 就宣稱 LLM 已核實原文。

先前的 **24 交易日 Agent／GPT／新聞比較**是在 Ubuntu Server 上以另一套 dry-run 編排執行，目前**沒有納入這次的 evaluation 交接分支**。若要研究新聞效果，須另行建可重現的比較實驗，不能把本 Quant 回測當成已完成新聞測試；且回放新聞必須核對**生成／可取得時間**，不能把事後生成的新聞視為當時就已存在。

## 4. 哪些設定能改？哪些不能用指令改？

| 設定 | 現在如何調整 | 建議 |
| --- | --- | --- |
| 開始／結束日期、最多交易日、輸出資料夾 | `BACKTEST_START`／`END`／`MAX_DAYS`／`OUTPUT` | **可直接調整**；每組使用獨立輸出 |
| 成交容量模型 | `BACKTEST_CAPACITY` | **可直接比較**兩種假設，不能挑績效漂亮的版本當真實結果 |
| Quant 策略權重、回看期間、買賣門檻 | 原專案 `config/quant/*.json` | **不是回測 CLI 選項**；改它就是改策略，須另開研究分支並保存版本 |
| 股票候選池及分組 | `data/buy_universe_106.csv`，合規股票清單 `data/universe.json` | **不是 CLI 選項**；不要直接改團隊共用資料 |
| 初始資金 | 程式固定 `1_000_000_000` 元 | **沒有 CLI 選項** |
| 暖機長度／初始可交易股票門檻 | 程式固定 200／85 | **沒有 CLI 選項** |
| 四組消融實驗 | 自動一起執行 | 不是使用者可自由勾選的策略組合 |
| 新聞／LLM 模型 | **不支援** | 另使用 Agent Pipeline，不要改本工具參數去假裝新聞實驗 |

**兩種容量模式：** `t1_rule_proxy` 按原 Quant 的 T−1 5% 成交額限制審查，T 日超過 5% 會記錄樂觀流動性警告；`trade_day_strict` 對 T 日 5% 成交額設為硬限制。兩者均使用 T 日收盤價代理，**不是可執行的實際 VWAP**；一筆訂單無法成交可能使**整批 VOID**。風險退出也可能被整批取消，所以現有結果仍需診斷。

## 5. 怎麼看實驗結果？怎麼重現？

完成後以 `report.json` 確認 `metadata` 的日期、暖機、股票池、資料指紋、設定雜湊、容量模式及 `debug_only`，再看 `variants` 的四組狀態。四組比較會**獨立保存現金、持股與策略狀態**，不是事後刪掉訂單。

| 檔案 | 要看什麼 |
| --- | --- |
| `index.html`、`report.md`、`report.json` | 一般使用者的報告入口、條件與是否可解讀 |
| `nav_curves.png`、`drawdown.png` | NAV 軌跡與最大回撤 |
| `vs_benchmark.png`、`annual_returns.png` | 相對靜態等權參考與年度價格型報酬 |
| `nav_daily.csv` | 每日日期、資產、現金、下單及交易品質 |
| `fills.csv` | **成功模擬成交**的委託與成本 |
| `issues.csv` | `BATCH_VOID`、`PLAN_REJECTED`、`HALT` 等異常原因 |
| `capacity_violations.csv` | 受限制的委託，含 `side`、`origin`、T−1／T 成交額比例 |
| `raw_price_anomalies.csv` | 原始收盤價大幅跳動的待檢查資料 |
| `runs/evaluation/<本次輸出目錄>.tar.gz` | 報告打包成果，不包含 TEJ 原始資料；不要提交 Git |

每次交接實驗結果，至少一起提供 **Git Commit、日期範圍、有效交易日數、`data_fingerprint`、設定雜湊、容量模式與報告目錄**。條件不同的 NAV 不能直接解釋為某項策略改良造成的差異。

### 執行完成不代表績效可信

- 少於 40 日會被標成 `INCOMPLETE`，**不能拿它的績效排行**；3／24 日主要用於流程與交易行為排錯。
- 即使天數足夠，只要任一組**沒有成功成交、VOID／拒絕計畫／流動性壓力超過 5% 交易日**，會被標記為 `UNUSABLE`，部分績效欄位清空。
- **Shell 退出碼 3** 代表至少一組不符合研究完整性／品質要求或中斷；報告可能仍正常產出。退出碼 0 仍不代表正式 PIT 合規。
- 已有的 Ubuntu 80 日診斷中，四組分別出現 **64／59／60／60 日整批 VOID**。這是成交假設與風控交易計畫間的重大限制，不能用那些 NAV、Sharpe 或回撤主張策略較好。
- 固定股票池、事後調整價格、公司行動與股利缺失、官方成交價／ETF 規則未完整重建，仍使多年回測屬**探索性描述**。

**2026-10-30 交接驗收：** 在 Fork `main` 的獨立 Ubuntu 工作目錄完成 18 項 pytest、Ruff、Shell 語法檢查；3 日回測產出四組 Quant、Benchmark、HTML、CSV、圖表與異常診斷，績效品質因流動性壓力標示 BLOCKED。此交接分支使用相同回測程式，但組員在自己環境中仍需準備 TEJ 資料。

## 6. 開發者維護規則（首次使用者可略過）

本工具僅新增 `evaluation/` 內的檔案。**不修改**原專案的 `src/`、`scripts/`、`config/`、`data/`、根目錄 `requirements.txt` 或 `.gitignore`。不得把金鑰、TEJ CSV、新聞快取、`runs/`、ZIP／PDF 實驗產物推上 GitHub。

修改程式後請先執行：

~~~bash
python -m pytest -q evaluation/tests/test_quant_system_study.py
python -m ruff check evaluation/quant_system_study.py evaluation/tests/test_quant_system_study.py
bash -n evaluation/run_backtest.sh evaluation/run_quant_system.sh
~~~

如修改了 Quant 設定，請另開分支、固定設定檔版本及測試期間，**不要在組員正式使用的 main 上直接調參**。有關正式 D-Plan、新聞與 LLM，請閱讀 [團隊每日操作手冊](../docs/runbook.md)，那是另一個流程。
