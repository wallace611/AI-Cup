# Pipeline（`dplan.pipeline`）

## 功能

一個指令跑完一天：從持股和收盤價開始，量化模型產出計畫，LLM 逐檔審查，寫成 D-Plan，最後跑 Validator。**不會自動提交**，通過之後由人上傳。

```powershell
python -m dplan.pipeline --date 2026-10-28 --datapack datapack.json   # 比賽期間：後台下載的資料包
python -m dplan.pipeline --date 2026-10-15 --initial                  # 賽前試跑：全現金
python -m dplan.pipeline --date 2026-10-28 --from-stage reasoning     # 從某一段重跑
python -m dplan.pipeline --date 2026-10-28 --engine quant ...         # 不經 LLM 審查（技術失敗時的備案）
python -m dplan.pipeline --date 2026-10-28 --engine llm ...           # 舊的純 LLM 流程
```

結束代碼 `0` 代表 Validator 通過、可以上傳；`2` 代表沒通過或某一段出錯，看 `validation.txt` 或錯誤訊息，修正後重跑。

## 三種引擎

| 引擎 | 階段 | 誰決定交易 |
|---|---|---|
| `agent`（預設） | `context` → `quant` → `review` → `reasoning` → `assemble` | 量化模型產出計畫，LLM 在允許的選項內調整（[review.md](review.md)） |
| `quant` | `context` → `quant` → `reasoning` → `assemble` | 只有量化模型（[quant.md](quant.md)），全程是程式；review 技術失敗時的備案 |
| `llm` | `context` → `analysis` → `decision` → `assemble` | 舊的純 LLM 流程（[market_inferencer.md](market_inferencer.md)、[decision.md](decision.md)） |

## 每一段讀寫的檔案（都在 `runs/<日期>/`）

| 階段 | 讀 | 寫 |
|---|---|---|
| `context` | `--datapack`（或 `--initial`）、交易所收盤價、主動 ETF 持股 | `datapack.json`（原檔備份）、`portfolio_context.json` |
| `quant` | context、datapack、TEJ（`data/tej/`）、前一個交易日的 `quant/next_*_state.json` | `quant/`（各模組結果、明天的狀態、`quant_plan.json`）、`run.json`（開始時間） |
| `review`（agent） | context、`quant/quant_plan.json`、`observations.json` + `sources.json`（新聞，可以沒有）、前一天的 `review/next_review_state.json` | `review.json`（LLM 的選擇和理由、呼叫紀錄、被退回的答案）、`review/`（用選擇重跑的計畫、明天的審查狀態） |
| `reasoning` | context、計畫（agent：`review/quant_plan.json`；quant：`quant/quant_plan.json`）、T-1 行情快取 | `reasoning.json`（D-Plan 各層、委託、ConstraintChecker 結果） |
| `analysis`（llm） | context、`sources.json`、`observations.json` | `market_analysis.json`、`run.json` |
| `decision`（llm） | context、market_analysis | `decisions.json` |
| `assemble` | 上面引擎產出的檔案 | `D-Plan_<team_id>_<日期>.json` |
| （一定會跑） | D-Plan、context | `validation.txt` |

`quant` 的計畫沒通過規則檢查、`review` 重問 3 次仍不合格（`AnswerRejectedError`，被退回的答案在 `review_rejected.json`）、`reasoning` 沒通過 ConstraintChecker，都會停下來並印出原因，不會產生 D-Plan。

因為每一段都寫成檔案，`--from-stage` 可以從任何一段接著跑，前面的結果不用重算。同一天重跑 `quant` 時讀的永遠是**前一個交易日**的狀態，所以結果一樣。

## 在程式裡

範例：`python scripts/demo_review.py`（agent 的 review 階段）、`python scripts/demo_quant_pipeline.py`（量化引擎）、`python scripts/demo_pipeline.py`（LLM 引擎）

```python
from dplan.pipeline import run_pipeline

report = run_pipeline(day, team_id="TEAM_042", client=client, datapack=path)  # agent 引擎
report = run_pipeline(day, team_id="TEAM_042", engine="quant", datapack=path) # 不經 LLM
report.clean        # True 才能上傳
```

## 注意

- **`team_id` 讀 `config/settings.yaml`**，要和 DataPack 一致，否則檔名和檢查都會錯。
- **TEJ 要匯出到 T-1**，否則 `quant` 階段會停下來。
- **前一天的狀態**從 `runs_dir` 裡今天之前最新的日期資料夾讀。第一天（DataPack 沒有結算日期、全現金）會忽略更早的狀態並提醒，一定建倉。**試跑請用 `--runs-dir` 寫到別的資料夾**；多天試跑用 `scripts/dry_run.py`。
- **主動 ETF 持股：** context 階段會從 MoneyDJ 更新 `data/active_etfs/<代號>_<日期>.json`，同一檔取最新日期。下載失敗會警告並沿用舊檔，不會中斷流程。**只拿得到最新一期持股**，所以試跑過去日期時，用的也是最新持股，Active Share 僅供參考。
- **`allow_unlisted`（只給試跑用）：** `run_pipeline(..., allow_unlisted=True)` 會把股票池中不在交易所資料裡的股票（例如還沒用新代號掛牌）當成沒有行情並警告，不中斷流程。命令列沒有這個選項，比賽時遇到一律報錯。
- **有還沒 commit 的改動時會警告**，因為 `code_version` 會變成 `-dirty`，正式跑之前要先 commit。
