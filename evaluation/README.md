# Quant 回測工具｜使用說明與交接

這個目錄提供一套**不呼叫 LLM、不下載行情、不修改組員交易策略**的離線 Quant 研究回測工具，供組員檢查 BUY、HOLD、TRIM、SELL、SWAP 五個模組在歷史資料下的交易行為與異常。

> 本工具是**研究用途的模擬器**，不是主辦方的正式成交、績效或合規驗證器。目前存在大量流動性超限引起的整批委託作廢，請勿拿輸出的 NAV 排名主張策略優劣。

## 1. 功能與程式在哪裡

| 功能 | 主要檔案 | 說明 |
| --- | --- | --- |
| 一鍵執行 | evaluation/run_backtest.sh | 建議給組員使用的統一入口 |
| Quant 全系統回測 | evaluation/quant_system_study.py | 每日獨立重新計算五模組、模擬委託及持倉 |
| 相對策略比較 | 同上 | 原始策略、移除機會型換股、移除非必要減碼、同時移除兩者 |
| 靜態等權參考 | 同上 | 現有 106 檔研究池的價格型參考組，**非官方 Benchmark** |
| 流動性及成交診斷 | 同上 | 記錄 VOID、HALT、計畫拒絕、買賣方向、委託來源及交易額比例 |
| 測試 | tests/test_quant_system_study.py | 合成資料驗證成交、費稅、股數、狀態隔離與診斷 |
| 安全盤點 | evaluation/check_repository.sh | 只讀檢查被 Git 追蹤的敏感／大型輸出路徑 |
| 舊版進入點 | evaluation/run_quant_system.sh | 保留給既有使用者；統一入口會呼叫它 |

這次**沒有把開發分支上的所有評估工具、Azure 連線或設定變更帶進 main**，避免意外更動正式交易 Pipeline。

另外，先前在 Ubuntu Server 進行的「24 個交易日、每隔 5 日滑動，對照 Quant / GPT-5.4 mini / GPT-5.4 / 新聞」是**另一項實驗**，使用原專案 scripts/dry_run.py 及 Server 端 quick_news_run.py。這次乾淨交接**未包含該 Server 腳本、私有新聞原始資料或實驗 ZIP**；需要另行版本化與測試後才可宣稱可由 GitHub 一鍵重現。

## 2. 前置條件

- Ubuntu / Python 3.11 以上。
- 在專案根目錄，已建立 .venv 並安裝需求套件。
- 本機 data/tej/ 有完整 TEJ 匯出資料；資料不能提交 GitHub。
- 本機存在原專案的股票池與 Quant 設定檔（例如 data/buy_universe_106.csv 和 config/quant/）。
- 進行長區間回測前，需留足最少 200 個 TEJ 交易日的暖機資料。

以下命令請**從專案根目錄**執行：

~~~bash
cd /data/ai-cup/AI-Cup
source .venv/bin/activate
python -m pip install -r requirements.txt
bash evaluation/check_repository.sh
python -m pytest -q tests/test_quant_system_study.py
python -m ruff check evaluation/quant_system_study.py tests/test_quant_system_study.py
~~~

第一次只想檢查流程，不要直接跑數年：

~~~bash
BACKTEST_MAX_DAYS=80 bash evaluation/run_backtest.sh
~~~

完整區間（需要本機 TEJ，執行成本較高）：

~~~bash
bash evaluation/run_backtest.sh
~~~

指定日期區間（保留足夠的歷史資料暖機）：

~~~bash
BACKTEST_START=2024-01-02 BACKTEST_END=2024-06-28 bash evaluation/run_backtest.sh
~~~

流動性敏感度測試（較嚴格的 T 日成交額限制）：

~~~bash
BACKTEST_MAX_DAYS=80 BACKTEST_CAPACITY=trade_day_strict bash evaluation/run_backtest.sh
~~~

參數對照：

| 環境變數 | 用途 | 預設 |
| --- | --- | --- |
| BACKTEST_MAX_DAYS | 最多測試幾個決策交易日；僅供排錯，不作正式績效 | 全部日期 |
| BACKTEST_START | 第一個決策日期 | 資料可用起點 |
| BACKTEST_END | 最後一個決策日期 | 資料可用終點 |
| BACKTEST_OUTPUT | 輸出目錄，請使用未存在的新路徑 | runs/evaluation/quant_system_時間戳 |
| BACKTEST_CAPACITY | t1_rule_proxy 或 trade_day_strict | t1_rule_proxy |

內部歷史相容參數仍叫 T07_*，一般使用者不需接觸。

## 3. 策略比較怎麼看

| 顯示名稱 | 含意 |
| --- | --- |
| 原始 Quant（Q0） | 五模組全部照原策略執行 |
| 不進行機會型換股（Q1） | 保留必要風控與補位，停用可選的機會換股 |
| 不進行非必要減碼（Q2） | 保留強制風險退出和超限調整，停用部分策略性減碼 |
| 同時移除兩項（Q3） | Q1 + Q2 |
| 靜態等權參考（B3） | 固定 2026 年研究池的簡化價格參考，不代表官方歷史股票池 |

每個 Quant 組別會**獨立保有現金、持股及模組狀態**，逐日重新計算，不是事後從 Q0 刪除交易。

## 4. 輸出在哪裡、如何交接

所有回測成果應放在 runs/evaluation/ 下；此目錄已被 .gitignore 忽略，不要直接提交到 Git。

| 輸出檔 | 作用 |
| --- | --- |
| report.md / report.json | 結論、品質狀態、策略對照及重要限制 |
| index.html | 不需網路的視覺化研究報告 |
| nav_curves.png、drawdown.png、vs_benchmark.png、annual_returns.png | NAV、回撤、基準比較與年度圖 |
| nav_daily.csv | 每日 NAV、現金和持股等資料 |
| fills.csv | 模擬成功成交的委託 |
| issues.csv | 交易作廢、資料缺漏與不合法計畫 |
| capacity_violations.csv | 有壓力或作廢的委託；包含 side、origin、T−1／T 日成交額參與比例 |
| 同名 .tar.gz | 方便組員下載的完整報告包，**不要 commit** |

如果想交給組員分析，請分享產出的 tar.gz，並告訴對方使用的 Git commit、TEJ 資料版本、回測期間及容量模式。不要在資料包內放 API Key 或其他私密檔案。

## 5. 最容易誤判的地方（必讀）

**執行結束 ≠ 績效有效。** 即使完成全部決策日，若出現大量 VOID、資料缺漏或價格異常，NAV、Sharpe、MDD 與消融差異都不適合當成策略優劣證據。

目前已在 Ubuntu 的 80 日排錯中確認：Q0～Q3 分別有 64、59、60、60 個交易日出現 VOID，超過 5% T−1 成交額限制造成大量風險賣單被整批取消。來源以 RISK_EXIT 為主，部分來自 RISK_TRIM。這是**回測器的容量假設與 Quant 賣出計畫之間的落差**，不是原策略績效已獲認證。請先檢查 issues.csv 及 capacity_violations.csv。

- 預設 t1_rule_proxy 依 T−1 成交額執行容量檢查；T 日超過 5% 的成交壓力可能只記警告，屬樂觀價格代理。
- trade_day_strict 對 T 日成交額套用較嚴格限制；兩種模式均非主辦方成交價格。
- 一筆委託不合格可能使當日**整批 VOID**，不是部分成交；不能假定原本應買賣的股份已成交。
- 現有 106 檔股票池並非各歷史日期的真正 PIT 股票池；歷史 ETF、公司行動、股利與官方 VWAP 未完整重建。
- 參考組 B3 不包含正式競賽所需的所有因素。任何圖表都應標示「探索性研究，非正式合規回測」。

## 6. 開發者修改與驗收規則

1. 保持原 Quant 程式和正式 Pipeline 不變；想嘗試分批出清，請在**另開的回測實驗分支**中修改成交模擬，不可直接放寬限制以追求漂亮績效。
2. 每次修改後先跑上述 pytest、Ruff，再用 BACKTEST_MAX_DAYS=80 測試；報表需能定位每筆 VOID 的方向、來源和成交額比例。
3. 正式跑多年度前先核對 TEJ 是否完整、測試開始日期是否具有暖機資料。
4. PR 需說明修改目的、檔案清單、測試結果、輸出差異及尚未解除的研究限制。
5. 本 GitHub 分支僅包含程式碼與文件。真實 TEJ、runs/、模型 API 金鑰、新聞 ZIP、PDF 與 Linux Server 暫存資料不得直接推送。

## 7. 團隊如何合併到 main

建議先通過 Linux Server 的 pytest、Ruff 與 80 日煙霧測試，再合併**乾淨交接 PR**，而不是合併包含 78 個提交的歷史工作分支。

在 GitHub 檢查 PR 的變更檔案與測試結果，確認只有評估功能、依賴及忽略規則後，使用 Squash and merge（或團隊既有規則）合併至 finyster/AI-Cup 的 main。

合併後組員可：

~~~bash
git fetch origin
git switch main
git pull --ff-only origin main
source .venv/bin/activate
BACKTEST_MAX_DAYS=80 bash evaluation/run_backtest.sh
~~~

如果自己的 Ubuntu 工作目錄仍停留在舊回測分支，先跑 git status -sb，**不要在未保存本機變更時強行切分支**。本文件只適用於這份倉庫；是否為他人 repo 的 fork，仍需依 git remote -v 或 GitHub 倉庫設定確認。
