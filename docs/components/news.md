# 新聞事實（`dplan.news`）

## 功能

從隊友的新聞 API 下載新聞事實，寫成 D-Plan 格式的 `sources.json`、`observations.json`，給 review 階段的 LLM 看和引用。**只下載、檢查，不呼叫模型**：事實是新聞 API 用它自己的模型（Gemini）整理好的。

API 每天 22:00 截止出一批：「前一天 22:00 到當天 22:00」的新聞（這天叫做截止日）。為交易日 T 下載的是**前一個交易日到 T-1** 每個截止日的批次：

| 交易日 T | 下載的截止日 |
|---|---|
| 10/28（三） | 10/27 |
| 10/05（一） | 10/02、10/03、10/04（週末的新聞一起進來） |

每則新聞只會用到一次。**T-1 22:00 之後的新聞屬於 T 的批次，要到 T 晚上才發布，T 的決策看不到。**

## 怎麼處理

- 同一個截止日有好幾批時，用最新完成、事實已整理好（`observation_ready`）的那批。
- API 的日期索引可能沒有每日批次。`use_latest=True`（命令列 `--news-latest`）會在日期查不到時改看 `/batches/latest`，它的截止日在 T 的範圍內才用，記在 `from_latest`。
- 各批的 ID 都從 S1、O1 開始，合併時**重新編號**成 S1–S899、O1–O499（量化事實用 S901、O501 以上）；`news/batches.json` 的 `id_map` 記錄每個 ID 原本是哪一批的哪一個。
- 來源用官方 JSON Schema 檢查、事實用 `Observation` 格式檢查（數值只能是數字），而且**事實的每個數值都要出現在它引用的原文段落（`evidence`）裡**；不合格的丟掉（來源被丟掉時，引用它的事實也一起丟掉），原因寫在 `news/batches.json` 的 `dropped`。
- 每則事實的證據**直接提到**哪些股票寫在 `news_links.json`，review 會把它列在那檔底下（`news naming it: O3, O7`）。

| 檔案（`runs/<日期>/`） | 內容 |
|---|---|
| `news/<批次>.json` | API 的原檔（批次資訊 + 事實 + 連結） |
| `news/batches.json` | 用了哪些批次、還沒有批次的日子、ID 對照、丟掉的項目 |
| `sources.json`、`observations.json` | 重新編號後的來源和事實 |
| `news_links.json` | `{事實 ID: [股票代號]}` |

那幾天都沒有事實時，**不會覆蓋**資料夾裡已有的 `observations.json`（例如手動放的試跑資料）。

## 在程式裡

範例：`scripts/demo_news.py`

```python
from dplan.news import fetch_news

result = fetch_news(date(2026, 10, 28), Path("runs/2026-10-28"), api_url=settings.news.api_url)
result.observations, result.sources   # 筆數
result.missing_dates                  # 還沒有批次的截止日
```

Pipeline 裡是 `agent` 引擎的 `news` 階段（`quant` 引擎不下載、也不使用新聞）。

## 注意

- **API 連不上**（已重試 3 次）時 pipeline 只警告、照樣跑完；直接呼叫 `fetch_news` 會丟 `NewsError`。
- **太早跑**（T-1 的批次還沒出來）會印 `WARNING ... not published yet`，等批次出來後 `--from-stage news` 重跑。
- API 的回補資料從截止日 2026-09-23 開始，更早的日子沒有新聞。
