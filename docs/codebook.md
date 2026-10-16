# Codebook：最頂層的函數

寫給**要用程式呼叫 agent 的人**，例如寫自己的試跑腳本、批次工具或串接隊友的系統。這份只列 `scripts/dry_run.py` 用到的最頂層函數，照著寫就能跑完一天。各組件內部怎麼運作見 `docs/components/`，每天怎麼操作見 `docs/runbook.md`。

---

## 一天的流程，最少要寫這些

```python
from datetime import date
from pathlib import Path

from dplan.llm import make_client
from dplan.pipeline import run_pipeline
from dplan.settings import load_settings

settings = load_settings()                        # config/settings.yaml
report = run_pipeline(
    date(2026, 10, 28),                           # 交易日 T
    client=make_client(settings.llm),             # 設定檔裡的模型
    team_id=settings.team_id,
    datapack=Path(r"C:\Users\me\Downloads\datapack.json"),  # 後台下載的資料包；賽前試跑傳 None
)
print(report.summary())
print("可以上傳" if report.clean else "不能上傳，看 runs/2026-10-28/validation.txt")
```

執行前，`runs/2026-10-28/` 裡要先有 `sources.json` 和 `observations.json`（隊友產生，格式見最後一節）。結果全部寫在 `runs/2026-10-28/`，要上傳的是其中的 `D-Plan_<team_id>_2026-10-28.json`。

**`datapack` 要給「下載下來的那個檔案」的路徑。** pipeline 不會自己去 `runs/<日期>/` 找，而是讀你給的路徑，再複製一份到 `runs/<日期>/datapack.json` 當佐證。相對路徑（例如 `Path("datapack.json")`）是從**執行時的工作目錄**算起，不是從 `runs/<日期>/`。重跑同一天時，也可以直接傳那份備份 `runs/<日期>/datapack.json`。

這和命令列 `python -m dplan.pipeline --date 2026-10-28 --datapack datapack.json` 做的事完全一樣。

---

## 1. 設定與基本資料

| 函數 | 回傳 | 用途 |
|---|---|---|
| `dplan.settings.load_settings()` | `Settings` | 讀 `config/settings.yaml`。常用：`.team_id`、`.llm`（模型、思考預算） |
| `dplan.llm.make_client(settings.llm)` | `LLMClient` | 依設定建立模型 client。金鑰或設定有問題時丟 `LLMConfigError` |
| `dplan.models.load_universe()` | `Universe` | 150 檔股票池。`.tickers`（代號集合）、`.stocks`（清單）、`.get("2330")`（名稱、上市櫃、`ai_chain`） |
| `dplan.paths.RUNS_DIR` | `Path` | `runs/` 資料夾，pipeline 預設寫在這裡 |

測試時可以把 `make_client(...)` 換成 `dplan.llm.fake.FakeLLMClient([答案1, 答案2, ...])`，它會依序回傳事先準備好的答案，不需要呼叫真的模型。

## 2. 交易日曆（`dplan.market_data`）

| 函數 | 回傳 | 用途 |
|---|---|---|
| `is_trading_day(day)` | `bool` | 是不是交易日（週末和 `data/trading_holidays.json` 的休市日都不是） |
| `previous_trading_day(day)` | `date` | T 的前一個交易日，也就是計畫要用哪一天的收盤價。例：`previous_trading_day(date(2026, 10, 27))` 是 10/23 |

沒有 `next_trading_day`，需要時自己往後找第一個 `is_trading_day` 為真的日子（`dry_run.py` 裡有範例）。

## 3. 行情（`dplan.market_data`）

```python
get_daily_quotes(day, universe, *, refresh=False, allow_unlisted=False) -> DailyQuotes
```

- **用途：** 取得某一天 150 檔的收盤行情。第一次會從證交所、櫃買中心下載，存到 `data/market/<日期>.json`，之後都讀這份。`refresh=True` 會重新下載。
- **網路錯誤：** 連線中斷、逾時、伺服器錯誤會自動重試最多 3 次。
- **會丟出 `MarketDataError` 的情況：** 休市、資料還沒公布、下載一直失敗，或股票池裡的股票不在交易所資料中。
- **`allow_unlisted=True` 只給試跑用：** 試跑過去日期時，跳過那天還沒掛牌的股票並發出 warning。**正式程式不要傳。**

`DailyQuotes` 常用的欄位：

| 欄位 | 內容 |
|---|---|
| `.date` | 行情日期 |
| `.quotes` | `{代號: Quote}`，只有當天有成交的股票 |
| `.closes()` | `{代號: 收盤價}` |
| `.no_trade` | 當天沒成交的股票 |
| `.urls` | 實際抓取的網址，可以拿來當 `sources.json` 的 `url` |

`Quote` 有 `.close`（收盤價）、`.volume`（成交股數）、`.value`（成交金額），以及 `.avg_price`（成交均價 = 成交金額 ÷ 成交股數，也就是主辦方計算成交的價格）。

## 4. 跑一天：`run_pipeline`（`dplan.pipeline`）

```python
run_pipeline(day, *, client, team_id, from_stage="context", datapack=None,
             runs_dir=RUNS_DIR, log=print, allow_unlisted=False) -> ValidationReport
```

| 參數 | 說明 |
|---|---|
| `day` | 交易日 T（不是執行當天） |
| `client` | `make_client(...)` 或 `FakeLLMClient` |
| `team_id` | 要和 DataPack、檔名一致，通常是 `settings.team_id` |
| `datapack` | 後台下載的 DataPack 路徑。`None` = 全現金開局，只用在賽前試跑 |
| `from_stage` | 從哪一步開始：`"context"` / `"analysis"` / `"decision"` / `"assemble"`。前面步驟的檔案要已經在 `runs_dir/<day>/` 裡 |
| `runs_dir` | 輸出資料夾，預設 `runs/`。試跑請換成別的資料夾，例如 `runs/dryrun/`，才不會和正式檔案混在一起 |
| `log` | 每一步的進度文字會傳給這個函數，預設 `print`；傳 `lambda _: None` 就不輸出 |
| `allow_unlisted` | 同上，只給試跑用 |

**依序做的事：**

1. **context：** DataPack 加上 T-1 收盤價，得到持股狀態；同時更新主動 ETF 持股。
2. **analysis：** MarketInferencer 產生市場觀點和推論。
3. **decision：** DecisionModule 決定交易，ConstraintChecker 用官方公式產生委託並檢查。
4. **assemble：** 組成 D-Plan。
5. **validate：** 一定會跑，結果寫進 `validation.txt`。

**回傳的 `ValidationReport`：**

| 屬性 | 意思 |
|---|---|
| `.clean` | **能不能上傳**：沒有 REJECT 也沒有 WARN |
| `.ok` | 主辦方會不會收：沒有 REJECT |
| `.findings` | 每一項問題（`rule_id`、`severity`、`message`） |
| `.summary()` | 可以直接印出來的文字 |

**可能丟出的例外**（命令列版本會攔下並印出 `error:`）：

| 例外 | 來自 | 常見原因 |
|---|---|---|
| `dplan.context.ContextError` | context | 那天不是交易日、持股的股票沒有收盤價 |
| `dplan.datapack.DataPackError` | context | DataPack 的隊伍或日期不對、還沒結算 |
| `dplan.market_data.MarketDataError` | context | 行情還沒公布、下載失敗 |
| `dplan.pipeline.PipelineError` | 各階段 | 缺輸入檔，例如 `observations.json` |
| `dplan.llm.LLMError` | analysis、decision | 模型呼叫失敗。子類別 `AnswerRejectedError` 代表答案重問後仍不合格，被退回的答案存在 `*_rejected.json` |
| `dplan.assembler.AssemblyError` | assemble | 引用不存在的 ID，代表前面某一步有 bug |

## 5. 讀結果

| 函數 | 回傳 | 用途 |
|---|---|---|
| `dplan.models.load_dplan(path)` | `DPlan` | 讀 D-Plan。常用：`.market_view`（regime、stance、posture）、`.decisions`、`.orders`、`.no_trade_decisions`、`.agent_metadata`（模型、token 數） |
| `dplan.models.load_portfolio_context(path)` | `PortfolioContext` | 讀 `runs/<日期>/portfolio_context.json`：`.prev_nav`、`.cash`、`.holdings`（`{代號: 股數}`）、`.prev_close`（`{代號: 收盤價}`） |
| `dplan.validator.validate_file(path, context=...)` | `ValidationReport` | 單獨驗證一份 D-Plan 檔，例如確認某份檔案能不能上傳 |

`runs/<日期>/` 裡每個檔案的內容見 `docs/runbook.md` §6。

## 6. 結算（只有試跑需要）

正式比賽由主辦方結算，結果在隔天的 DataPack 裡。試跑時要自己模擬，`dry_run.py` 的 `settle()` 是這樣算的：

```python
from dplan.core.simulate import BUY_FEE_RATE, SELL_FEE_RATE, SELL_TAX_RATE  # 0.1425%、0.1425%、0.3%

# 每筆委託用「該交易日」的成交均價成交；當天沒成交的股票，委託不成立
amount = order.shares * quotes.quotes[order.ticker].avg_price
cash -= amount * (1 + BUY_FEE_RATE)                    # 買進
cash += amount * (1 - SELL_FEE_RATE - SELL_TAX_RATE)   # 賣出
nav = cash + sum(shares * close for 每檔持股)            # 用當天收盤價計值
```

算完後依 `docs/rules/DataPack_規格書_v4.3.md` 的格式寫出下一天的 DataPack，可以直接參考 `dry_run.py` 的 `write_datapack()`。

---

## 輸入檔格式（放在 `runs/<日期>/`）

**`sources.json`**：官方 schema 的 sources 清單，每筆至少要有 `source_id`、`authority`、`url`、`content_as_of`。

**`observations.json`**：用 `dplan.pipeline.ObservationStage` 建立最不容易出錯：

```python
from dplan.models import Observation
from dplan.pipeline import ObservationStage

stage = ObservationStage(observations=[
    Observation(obs_id="O1", source_ref=["S1"], topic="tw_market",
                statement="股票池 150 檔中 72 檔上漲，平均漲跌 +0.52%",
                values={"up_count": 72, "avg_chg_pct": 0.52}),
])
Path("runs/2026-10-28/observations.json").write_text(stage.model_dump_json(indent=2), encoding="utf-8")
```

| 欄位 | 限制 |
|---|---|
| `obs_id` | `O1`、`O2`…，同一天不重複 |
| `source_ref` | 1–10 筆，必須是 `sources.json` 裡的 `source_id` |
| `statement` | 5–500 字，只寫事實，不寫判斷 |
| `values` | 只能放數字 |
| `topic` | 小寫英文、數字、底線 |

如果 observations 是用 LLM 產生的，`ObservationStage(llm_calls=[...])` 要記下每次呼叫的 token，才會算進 D-Plan 的 `agent_metadata`。**一份 D-Plan 只能有一家模型供應商**，所以要和 agent 用同一家（目前是 Gemini）。
