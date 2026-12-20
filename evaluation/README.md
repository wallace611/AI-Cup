# Quant 回測工具

這裡是**獨立的離線 Quant 研究回測工具**。沿用原專案 BUY／HOLD／TRIM／SELL／SWAP 模組，逐日重新決策，模擬持倉及交易，並輸出比較報告。

- **不修改**原專案 Quant、Agent、資料或設定。
- **不呼叫** Azure、LLM、新聞 API 或下載行情。
- 這是**探索性研究工具**，**不是**比賽正式 PIT／VWAP／合規績效驗證。

## 1. 組員快速開始

需要 Ubuntu、Python 3.11+，以及原專案已備妥的 TEJ 與股票池資料。在 **AI-Cup 專案根目錄**執行：

上游新版讀取器要求每檔股票一份 UTF-8 CSV，營收目錄為 `data/tej/月營收盈餘/`，格式見 [TEJ 拆檔說明](../docs/components/tejprep.md)。若仍保留舊版合併匯出，先在**獨立暫存目錄**用 `tejprep` 拆檔，再只新增缺少的同一資料快照拆檔；不要覆寫原件，也不要直接在原資料目錄執行會取代整個資料夾的 `prepare()`。拆檔僅供本機使用，不提交 Git。

~~~bash
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
python -m pip install -r evaluation/requirements.txt

# 先測程式本身，不用 TEJ、不會呼叫付費模型
python -m pytest -q evaluation/tests/test_quant_system_study.py
python -m ruff check evaluation/quant_system_study.py evaluation/tests/test_quant_system_study.py

# 3 個交易日：只做流程驗證
BACKTEST_MAX_DAYS=3 bash evaluation/run_backtest.sh
~~~

一鍵入口本身會先自動執行 pytest 和 Ruff；如果你已自行測過，可直接跑最後一行。**短期試跑不是策略績效驗證。**

## 2. 回測內容

| 比較組 | 內容 |
| --- | --- |
| 原始 Quant | 原本五模組的完整交易判斷 |
| 不進行機會型換股 | 保留必要補位及風控，移除可選換股 |
| 不進行非必要減碼 | 保留強制風控，移除部分策略性減碼 |
| 同時停用上述兩項 | 同時測試前兩項修改 |
| 靜態等權參考組 | 固定研究池的價格型參考，不等於官方 Benchmark |

每一組**獨立保存現金、持股、決策狀態**，不是事後從原始結果刪掉交易。

需要更長的異常診斷時：

~~~bash
BACKTEST_MAX_DAYS=80 bash evaluation/run_backtest.sh
~~~

可選參數：

| 參數 | 用途 |
| --- | --- |
| BACKTEST_MAX_DAYS | 最多模擬的交易日數，至少 2；用於除錯 |
| BACKTEST_START / BACKTEST_END | 指定 YYYY-MM-DD 決策期間 |
| BACKTEST_OUTPUT | 指定新的輸出目錄，避免覆寫舊實驗 |
| BACKTEST_CAPACITY | t1_rule_proxy（預設）或 trade_day_strict（較嚴格容量測試） |

完整區間執行 `bash evaluation/run_backtest.sh`，會使用本機 TEJ，通常較耗時。歷史相容入口 `evaluation/run_quant_system.sh` 仍保留，但組員請優先使用 `run_backtest.sh`。

## 3. 目錄與產出

~~~text
evaluation/
├── README.md                   # 本說明
├── requirements.txt            # 僅回測額外依賴
├── run_backtest.sh             # 給組員的一鍵入口
├── run_quant_system.sh         # 舊版相容入口及自動測試
├── quant_system_study.py       # 回測引擎、策略比較、圖表及診斷
└── tests/
    └── test_quant_system_study.py
~~~

輸出預設在 `runs/evaluation/t07_quant_system_時間戳/`；所有成果留在本機的 `runs/`，**不要提交到 GitHub**。

| 檔案 | 用途 |
| --- | --- |
| index.html、report.md、report.json | 可直接打開的圖文報告與機器可讀摘要 |
| nav_curves.png、drawdown.png | NAV 及回撤 |
| vs_benchmark.png、annual_returns.png | 相對等權參考及年度結果 |
| nav_daily.csv、fills.csv | 每日 NAV、現金、成交與持倉 |
| issues.csv、capacity_violations.csv | VOID、HALT、委託方向、來源及容量限制 |
| raw_price_anomalies.csv | 未調整價格大幅跳動的待查清單 |
| 同名 .tar.gz | 完整產物壓縮包，方便交接，勿提交 Git |

交易問題請先看 `issues.csv`，再依日期及策略組別核對 `capacity_violations.csv` 與 `nav_daily.csv`。`fills.csv` **只記成功模擬成交**，不代表所有 Quant 下單均成交。

## 4. 必須知道的限制

- **程式可執行不代表績效可信。** 先前 Ubuntu 80 日檢查四組分別有 64／59／60／60 日發生整批 VOID，主要涉及交易容量與風控賣出計畫的衝突；請勿用這些 NAV／Sharpe／回撤比較策略優劣。
- 一筆委託不符合成交容量、價格或現金限制，可能導致**整批委託 VOID**。不會虛構部分成交。
- 使用既有 106 檔研究池及原專案 TEJ 資料；未重建真正歷史股票池、完整公司行動與官方 VWAP，因此不是 PIT 合規回測。
- Shell 退出碼 **3** 通常表示研究品質不可用或分支中斷。報告可能仍完整產出；務必查看 `report.json`、`issues.csv`。退出碼 0 也**不**表示官方合規驗證通過。
- 先前的測試結果是舊目錄配置下的 **18 PASS**；本次只搬移測試、更新路徑與依賴位置，仍需在 Ubuntu 對**新分支重新驗收**，不得直接宣稱已通過。

## 5. 工程維護與交接

**只整理 evaluation 專屬程式。** 原有 `src/`、`scripts/`、`config/`、`data/`、根目錄設定與歷史資料都不在本工具的修改範圍。原專案先前已追蹤的 TEJ CSV 仍按原團隊管理方式處理；**不要因為回測交接而刪除、搬動或改寫**。

提交前檢查：

~~~bash
git status -sb
git diff --stat
git diff --name-only
~~~

每次修改回測演算法時，先執行第 1 節的 pytest、Ruff 與 3 日煙霧測試；涉及成交假設才追加 80 日。PR 應交代修改原因、影響範圍、測試狀態與研究限制，**不要為了改善 NAV 而放寬 VOID 判準**。

### 與 24 日 LLM／新聞實驗的關係

這份離線 Quant 回測**不是**之前的 GPT-5.4 mini／GPT-5.4／新聞 24 日滑動實驗。後者依賴 Ubuntu Server 上尚未完整版本化的 `quick_news_run.py`、Azure 設定與其他實驗編排，**本次沒有打包、修改或宣稱已能從 GitHub 重現**。後續應另開獨立 PR，不混入這個回測框架。
