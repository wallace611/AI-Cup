# Codebook：最頂層的函數

寫給**要用程式呼叫 agent 的人**，例如寫自己的試跑腳本、批次工具或串接隊友的系統。這份只列最頂層的函數，照著寫就能跑完一天。各組件內部怎麼運作見 `docs/components/`，每天怎麼操作見 `docs/runbook.md`。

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
    team_id=settings.team_id,
    client=make_client(settings.llm),             # review 階段用的模型
    datapack=Path(r"C:\Users\me\Downloads\datapack.json"),  # 後台下載的資料包；賽前試跑傳 None
)
print(report.summary())
print("可以上傳" if report.clean else "不能上傳，看 runs/2026-10-28/validation.txt")
```

這是預設的 `agent` 引擎：量化模型產出計畫，LLM 審查。執行前 `data/tej/` 要有匯出到 T-1 的 TEJ 資料，前一個交易日的 `runs/<日期>/quant/` 和 `review/` 狀態檔也要在。新聞事實由 news 階段自動從新聞 API 下載（`settings.news.api_url`），API 連不上時只警告、照樣跑完。結果全部寫在 `runs/2026-10-28/`，要上傳的是其中的 `D-Plan_<team_id>_2026-10-28.json`。

不經 LLM 時改傳 `engine="quant"`（不需要 `client`）。

**`datapack` 要給「下載下來的那個檔案」的路徑。** pipeline 不會自己去 `runs/<日期>/` 找，而是讀你給的路徑，再複製一份到 `runs/<日期>/datapack.json` 當佐證。相對路徑（例如 `Path("datapack.json")`）是從**執行時的工作目錄**算起，不是從 `runs/<日期>/`。重跑同一天時，也可以直接傳那份備份 `runs/<日期>/datapack.json`。

這和命令列 `python -m dplan.pipeline --date 2026-10-28 --datapack datapack.json` 做的事完全一樣。

## 完整範例：`scripts/dry_run.py`

**需要範例時，直接看 `scripts/dry_run.py`。** 它就是用這份 codebook 的函數寫成的多天試跑：每天呼叫一次 `run_pipeline`，用該交易日的真實成交均價結算委託，再寫出隔天的 DataPack 接著跑，最後印出總結。

```powershell
conda activate ai-cup
python scripts/dry_run.py --day1 2026-09-15 --days 10                  # agent 引擎（會呼叫模型）
python scripts/dry_run.py --day1 2026-09-15 --days 10 --engine quant   # 不呼叫 LLM
```

| 參數 | 說明 |
|---|---|
| `--day1` | 第一個交易日，從全現金開始（預設 2026-09-15） |
| `--days` | 連跑幾個交易日（預設 2） |
| `--engine` | `agent`（預設）或 `quant` |

- **執行前要有：**
  - `data/tej/` 的 TEJ 匯出檔，要涵蓋到最後一個交易日的前一天；
  - agent 引擎還要設好 LLM 金鑰的環境變數（Azure OpenAI 是 `AZURE_OPENAI_API_KEY`，Gemini 是 `GOOGLE_API_KEY`）；
  - 第一次跑某段日子時要能連網，會下載並快取交易所行情。
- **結果寫在** `runs/dryrun/<引擎>_<第一天>/`：每一天一個資料夾，內容和正式執行的 `runs/<日期>/` 一樣。另有每天模擬出的 `datapack_<日期>.json`。不會碰到正式的 `runs/`。
- **最後印出的總結：** 每天的市場判斷、委託筆數、收盤後 NAV、當日報酬、現金比、持股檔數、review 改了什麼，以及總報酬和同期 150 檔等權重的比較、總 token 用量。

程式裡各段對應的函數：

| `dry_run.py` 裡 | 用到的函數 | 本文件 |
|---|---|---|
| `run_day()` | `run_pipeline(day, engine=..., client=..., datapack=..., runs_dir=...)` | §4 |
| `settle()` | `load_portfolio_context`、`load_dplan`、`get_daily_quotes`（成交均價 `Quote.avg_price`） | §3、§5、§6 |
| `write_datapack()` | 依 DataPack 規格書寫出隔天的資料包 | §6 |
| `summarize()` | `load_dplan` 讀每天的 D-Plan | §5 |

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
| `previous_trading_day(day)` | `date` | T 的前一個交易日，也就是計畫要用哪一天的收盤價。例：`previous_trading_day(date(2026, 10, 27))` 是 10/22（10/23 臨時休市） |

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
run_pipeline(day, *, team_id, engine="agent", client=None, from_stage="context",
             datapack=None, runs_dir=RUNS_DIR, log=print, allow_unlisted=False,
             tej_dir=TEJ_DIR, news_api_url=None, news_latest=False) -> ValidationReport
```

| 參數 | 說明 |
|---|---|
| `day` | 交易日 T（不是執行當天） |
| `team_id` | 要和 DataPack、檔名一致，通常是 `settings.team_id` |
| `engine` | `"agent"`（預設，量化 + LLM 審查）或 `"quant"`（只有量化模型） |
| `client` | `agent` 需要：`make_client(...)` 或 `FakeLLMClient` |
| `datapack` | 後台下載的 DataPack 路徑。`None` = 全現金開局，只用在賽前試跑 |
| `from_stage` | 從哪一步開始。agent：`"context"` / `"news"` / `"quant"` / `"review"` / `"reasoning"` / `"assemble"`；quant 少了 `"news"` 和 `"review"`。前面步驟的檔案要已經在 `runs_dir/<day>/` 裡 |
| `tej_dir` | TEJ 匯出檔的資料夾，預設 `data/tej/` |
| `news_api_url` | 新聞 API 的網址，預設讀 `config/settings.yaml` 的 `news.api_url` |
| `news_latest` | 日期查不到的批次，改用 API 的「最新一批」補上（命令列 `--news-latest`，見 runbook §4） |
| `runs_dir` | 輸出資料夾，預設 `runs/`。試跑請換成別的資料夾，例如 `runs/dryrun/`，才不會和正式檔案混在一起 |
| `log` | 每一步的進度文字會傳給這個函數，預設 `print`；傳 `lambda _: None` 就不輸出 |
| `allow_unlisted` | 同上，只給試跑用 |

**依序做的事：**

1. **context：** DataPack 加上 T-1 收盤價，得到持股狀態；同時更新主動 ETF 持股。
2. **news（agent）：** 從新聞 API 下載前一個交易日到 T-1 的新聞批次，寫出 `sources.json`、`observations.json`、`news_links.json`。
3. **quant：** 讀 TEJ 和前一天的狀態，BUY → HOLD → TRIM → SELL → SWAP 產出計畫，再用 Validator 的規則檢查。
4. **review（agent）：** LLM 逐檔在允許的選項內選擇，程式用這些選擇重跑 SWAP 並再檢查一次。
5. **reasoning：** 把計畫寫成事實、推論、市場觀點和決策，ConstraintChecker 用官方公式產生委託並檢查。
6. **assemble：** 組成 D-Plan。
7. **validate：** 一定會跑，結果寫進 `validation.txt`。

quant 引擎沒有第 2、4 步。

單獨呼叫第 2–5 步：

| 函數 | 回傳 | 用途 |
|---|---|---|
| `dplan.news.fetch_news(day, out_dir, *, api_url, use_latest=False)` | `NewsResult` | news 階段。`.observations`、`.sources`（筆數）、`.missing_dates`（還沒有批次的日子）、`.from_latest`（用最新一批補上的日子）、`.dropped`（丟掉的項目和原因）；API 連不上丟 `NewsError` |
| `day.run_quant(context, pack, *, team_id, runs_dir, universe, benchmarks)` | `QuantPlan` | quant 階段。`.rows`（今天的交易）、`.intent`、`.cash_after`、`.ready`（`problems`、`findings` 都是空的） |
| `day.all_cash_pack(context, team_id)` | `DataPack` | 沒有 DataPack 的試跑用：把 context 的持股當成已結算 |
| `day.load_quant_plan(path)` | `QuantPlan` | 讀 `runs/<日期>/quant/quant_plan.json` |
| `day.prepare_day(context, pack, *, team_id, runs_dir, universe, benchmarks)` | `Day` | 跑完 BUY、HOLD、TRIM、SELL；之後可以用不同的選擇重跑 SWAP |
| `day.plan_day(day, overrides=None)` | `Planned` | SWAP（加上審查的選擇）和規則檢查；`.plan` 是 `QuantPlan` |
| `dplan.review.review_plan(client, day, plan, *, observations, news, strategy, cfg, news_links=None)` | `(ReviewResult, Planned)` | review 階段。`.choices`（`{代號: 選擇}`）、`.written`（LLM 寫的理由） |
| `reasoning.build_reasoning(plan, context, quotes, universe, *, benchmarks)` | `Reasoning` | reasoning 階段。`.constraints.passed`、`.constraints.proposal`（決策、委託） |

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
| `dplan.pipeline.PipelineError` | 各階段 | 缺輸入檔；quant 計畫或 reasoning 沒通過檢查（訊息裡有原因） |
| `dplan.quant.day.QUANT_ERRORS`（`QuantError`、`StateError`、`TejDataError`…） | quant | TEJ 沒匯出到 T-1、前一天的狀態不能用（設定改過、隊伍不同） |
| `dplan.news.NewsError` | news | 只有直接呼叫 `fetch_news` 時會看到；`run_pipeline` 會攔下來警告、不中斷 |
| `dplan.llm.LLMError` | review | 模型呼叫失敗。子類別 `AnswerRejectedError` 代表答案重問後仍不合格，被退回的答案存在 `*_rejected.json` |
| `dplan.assembler.AssemblyError` | assemble | 引用不存在的 ID，代表前面某一步有 bug |

## 5. 讀結果

| 函數 | 回傳 | 用途 |
|---|---|---|
| `dplan.models.load_dplan(path)` | `DPlan` | 讀 D-Plan。常用：`.market_view`（regime、stance、posture）、`.decisions`、`.orders`、`.no_trade_decisions`、`.agent_metadata`（模型、token 數） |
| `dplan.models.load_portfolio_context(path)` | `PortfolioContext` | 讀 `runs/<日期>/portfolio_context.json`：`.prev_nav`、`.cash`、`.holdings`（`{代號: 股數}`）、`.prev_close`（`{代號: 收盤價}`） |
| `dplan.validator.validate_file(path, context=...)` | `ValidationReport` | 單獨驗證一份 D-Plan 檔，例如確認某份檔案能不能上傳 |

`runs/<日期>/` 裡每個檔案的內容見 `docs/runbook.md` §6。

## 6. 結算（只有試跑需要）

正式比賽由主辦方結算，結果在隔天的 DataPack 裡。試跑時要自己模擬，`dry_run.py` 的 `settle()` 是這樣算的（兩種引擎都一樣）：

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

## 新聞事實的檔案格式（`runs/<日期>/`）

news 階段會自動寫出這三個檔案（說明見 `docs/components/news.md`）。新聞 API 那幾天都沒有批次時，已經在資料夾裡的檔案不會被動到，所以也可以自己放（例如試跑 API 開始之前的日子）。

**`sources.json`**：官方 schema 的 sources 清單，每筆至少要有 `source_id`、`authority`、`url`、`content_as_of`。新聞用 `S1`–`S899`（`S901` 起是量化事實的來源）。

**`news_links.json`**（可以沒有）：`{"O3": ["2330", "2454"]}`，每則事實直接提到哪些股票，review 會把它列在那檔底下。

**`observations.json`**：用 `dplan.news.ObservationStage` 建立最不容易出錯：

```python
from dplan.models import Observation
from dplan.news import ObservationStage

stage = ObservationStage(observations=[
    Observation(obs_id="O1", source_ref=["S1"], topic="tw_market",
                statement="股票池 150 檔中 72 檔上漲，平均漲跌 +0.52%",
                values={"up_count": 72, "avg_chg_pct": 0.52}),
])
Path("runs/2026-10-28/observations.json").write_text(stage.model_dump_json(indent=2), encoding="utf-8")
```

| 欄位 | 限制 |
|---|---|
| `obs_id` | `O1`–`O499`，同一天不重複（`O501` 起是量化事實） |
| `source_ref` | 1–10 筆，必須是 `sources.json` 裡的 `source_id` |
| `statement` | 5–500 字，只寫事實，不寫判斷 |
| `values` | 只能放數字 |
| `topic` | 小寫英文、數字、底線 |

