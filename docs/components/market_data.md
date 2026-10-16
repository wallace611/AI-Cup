# 市場資料與 PortfolioContext（`dplan.market_data`、`dplan.context`）

每天跑 pipeline 之前，要先知道兩件事：**我們手上有什麼**（持股、現金），以及**前一個交易日的收盤價**。這兩個組件就是把它們合成 `PortfolioContext`，後面的 ConstraintChecker、orders、Validator 都靠它。

```
PortfolioState（持股 + 現金，T-1 收盤後） ┐
                                         ├─► build_context ─► runs/<T>/portfolio_context.json
T-1 收盤行情（證交所 + 櫃買中心）          ┘
```

## 怎麼用

```powershell
python -m dplan.context --date 2026-10-27 --initial                          # 第一天：全現金
python -m dplan.context --date 2026-10-28 --state data/ledger/2026-10-27.json  # 之後
```

會自動找出前一個交易日、抓那天的收盤價，並且算出 `prev_nav`（現金 + Σ 股數 × 收盤價）。完整範例見 `scripts/demo_context.py`。

## 市場資料（`market_data`）

- **交易日曆：** 用 `data/trading_holidays.json`（證交所公告的休市日）。`previous_trading_day(T)` 會跳過週末和假日。**10/26 是光復節補假，所以第一個交易日是 10/27，用 10/23 的收盤價。**
- **行情：** 從證交所 `MI_INDEX` 和櫃買中心 `dailyQuotes` 抓 150 檔的收盤價、成交股數、成交金額。
  - `Quote.avg_price` = 成交金額 ÷ 成交股數，也就是主辦方的成交價（當日成交均價），之後 ledger 會用到。
  - **抓過的會存在 `data/market/<日期>.json`，之後重跑都讀這份**，保證同一天的價格不會變。要重抓請加 `--refresh`。
- **當天沒成交的股票**會列在 `no_trade`，不會有收盤價。

## 會直接報錯的情況

| 情況 | 錯誤 |
|---|---|
| T 不是交易日 | `ContextError` |
| 資料還沒公布（例如當天下午兩點前就去抓） | `MarketDataError` |
| 交易所回傳的日期和要求的不一樣 | `MarketDataError` |
| 150 檔裡有股票完全不在交易所資料中 | `MarketDataError` |
| 持股的日期不是 T-1 | `ContextError` |
| 持有的股票 T-1 沒成交，沒有收盤價 | `ContextError`（主辦方怎麼估價還不確定，先停下來讓人判斷） |

## 還沒決定的

- **`PortfolioState` 從哪來：** 第一天用 `--initial`。之後由 ledger 產生，或者照抄後台的庫存明細，還沒決定。格式：`{"as_of": "2026-10-27", "cash": 12345678, "holdings": {"2330": 25000}}`。
