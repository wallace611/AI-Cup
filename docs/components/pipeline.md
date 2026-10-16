# Pipeline（`dplan.pipeline`）

## 功能

一個指令跑完一天：從持股和收盤價開始，經過兩個 LLM 階段，組成 D-Plan，最後跑 Validator。**不會自動提交**，通過之後由人上傳。

```powershell
python -m dplan.pipeline --date 2026-10-27 --initial                  # 第一天：全現金
python -m dplan.pipeline --date 2026-10-28 --state holdings.json      # 之後：前一天收盤後的持股
python -m dplan.pipeline --date 2026-10-28 --from-stage decision      # 從某一段重跑
```

結束代碼 `0` 代表 Validator 通過、可以上傳；`2` 代表沒通過或某一段出錯，看 `validation.txt` 或錯誤訊息，修正後重跑。

## 每一段讀寫的檔案（都在 `runs/<日期>/`）

| 階段 | 讀 | 寫 |
|---|---|---|
| `context` | `--initial` 或 `--state`、交易所收盤價 | `portfolio_context.json` |
| （輸入） | — | `sources.json`（隊友）、`observations.json`（ObservationModule，完成前先手寫） |
| `analysis` | context、observations | `market_analysis.json`、`run.json`（開始時間） |
| `decision` | context、market_analysis | `decisions.json`（決策、委託、模擬、LLM 呼叫） |
| `assemble` | 以上全部 + sources | `D-Plan_<team_id>_<日期>.json` |
| （一定會跑） | D-Plan、context | `validation.txt` |

因為每一段都寫成檔案，`--from-stage` 可以從任何一段接著跑，前面的結果不用重算。例如 DecisionModule 失敗時，用 `--from-stage decision` 只重跑決策，不會重新呼叫 MarketInferencer。

## 在程式裡

範例：`python scripts/demo_pipeline.py`（加 `--live` 改呼叫真實模型）

```python
from dplan.pipeline import run_pipeline

report = run_pipeline(day, client=client, team_id="TEAM_042", from_stage="analysis")
report.clean        # True 才能上傳
```

## 注意

- **`team_id` 讀 `config/settings.yaml`**，主辦方配發後要記得改，否則檔名會錯。
- **主動 ETF 持股放在 `data/active_etfs/holdings/*.json`**（格式見 `EtfHoldings`）。目前還沒有資料，所以 Active Share 會顯示 INFO「沒有檢查」。
- **有還沒 commit 的改動時會警告**，因為 `code_version` 會變成 `-dirty`，正式跑之前要先 commit。
