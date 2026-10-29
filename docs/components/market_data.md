# 市場資料與 PortfolioContext（`dplan.market_data`、`dplan.datapack`、`dplan.context`）

每天跑 pipeline 之前，要先知道兩件事：**我們手上有什麼**（持股、現金、淨值），以及**前一個交易日的收盤價**。這三個組件把它們合成 `PortfolioContext`，後面的 ConstraintChecker、orders、Validator 都靠它。

```
DataPack（後台下載：持股、現金、淨值，T-1 結算後）┐
                                                ├─► prepare_context ─► runs/<T>/portfolio_context.json
T-1 收盤行情（證交所 + 櫃買中心，買新股要用）     ┘
```

## 怎麼用

```powershell
python -m dplan.context --date 2026-10-28 --datapack datapack.json   # 比賽期間
python -m dplan.context --date 2026-10-15 --initial                  # 賽前試跑：全現金
```

範例：`scripts/dry_run.py`（呼叫方式見 [Codebook](../codebook.md)）

## DataPack（`datapack`）

每天跑之前由人到後台「文件繳交 → 下載資料包」下載（規格：`docs/rules/DataPack_規格書_v4.3.md`）。**持股以它為準**，賣出不能超過裡面的 `shares`。

| 來自 DataPack | 用在 |
|---|---|
| `account.nav_tradable` | `prev_nav`（所有權重的分母，也是委託公式用的 NAV） |
| `account.cash` | `cash` |
| `holdings[].shares`（> 0 的） | `holdings`；`receivable_shares`（配股）不能賣，不算進去 |
| `holdings[].close_price` | 持股的收盤價；沒持有的股票用交易所行情 |

會直接拒絕的情況：DataPack 的隊伍或交易日不對、`as_of_date` 不是 T-1、還沒結算（`missing` 含 `prev_settlement`，請晚點重新下載）。

會**提醒**（不擋）跑的人：前一天委託被整批作廢（`voided`）、有個股沒成交（`excluded_codes`）、累計違規天數、DataPack 和交易所的收盤價不一致。

## 市場資料（`market_data`）

- **交易日曆：** `data/trading_holidays.json`。**10/26 是光復節補假，第一個交易日是 10/27，用 10/22 的收盤價（10/23 臨時休市）。** 颱風等臨時休市不在證交所的假日表裡，要手動加進 `closed`。
- **行情：** 證交所 `MI_INDEX` 和櫃買中心 `dailyQuotes`，150 檔的收盤價、成交股數、成交金額。抓過的存在 `data/market/<日期>.json`，重跑都讀這份；`--refresh` 重抓。連線中斷、逾時、伺服器 5xx 錯誤或資料只傳一半時，**自動重試最多 3 次**（間隔 3、6 秒）；404 這類錯誤和「休市、還沒公布」不重試。
- **當天沒成交的股票**列在 `no_trade`，沒有收盤價，也不能買。
- **股票池裡的股票整列不在交易所資料裡**（還沒用這個代號掛牌、下市、轉上市櫃）：**預設直接報錯**，比賽時一律如此，因為這通常代表資料或股票池出了問題。例如 3718 中光電投控 9 月才用這個代號掛牌，之前是 5371 中光電。
  - **只有試跑過去日期時**可以傳 `allow_unlisted=True`（`get_daily_quotes`、`prepare_context`、`run_pipeline` 都有這個參數）：這些股票會列在 `unlisted`、當成沒有行情（不能買），並發出 `UserWarning`。`scripts/dry_run.py` 就是這樣用的；正式的 `python -m dplan.pipeline` 不會傳這個參數。
  - 用 flag 抓下來的快取，之後沒帶 flag 讀到時一樣會報錯，快取不會把問題藏起來。
