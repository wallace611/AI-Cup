# 模擬與規則（`dplan.core`）

## 功能

回答「這份 D-Plan 的委託全部成交後，組合會長怎樣、有沒有違規」。所有計算都由程式完成，不呼叫 LLM。

| 模組 | 作用 |
|---|---|
| `core.simulate` | 用前一天收盤價模擬成交，算出委託後的持股、權重、現金比、淨買賣金額 |
| `core.limits` | 兩組限制值：`OFFICIAL_LIMITS`（官方上限）和 `INTERNAL_LIMITS`（我們自己留的緩衝） |
| `core.rules` | 組合層的檢查規則，例如持股檔數、權重、現金比、宣告方向 |
| `core.report` | 檢查結果的格式：`Finding`（一個問題）和 `ValidationReport`（全部問題） |

Validator 和之後的 ConstraintChecker 都用這套規則，差別只在套用哪一組限制值。

## 怎麼用

```python
from dplan.core.simulate import simulate

sim = simulate(context, plan.orders)
sim.cash_pct          # 0.047     委託後現金比
sim.net_buy           # 2240000   買進金額 − 賣出金額
sim.holding_count     # 23
sim.weights_after     # {"2330": 0.219, ...}
```

## 限制值

| | 官方 | 內部緩衝 |
|---|---|---|
| 持股檔數 | 20–30 | 21–29 |
| 單檔權重 | 10%（2330 是 25%） | 9%（2330 是 24%） |
| 現金比 | 0–25% | 2–22% |

需要緩衝，是因為實際成交價是當天的成交均價，不是前一天的收盤價，結算後的數字會有偏差。

## 注意

- **預設不扣手續費**，和主辦方收件時的估算方式一樣。要保守估計時傳 `include_fees=True`。
- **缺收盤價會直接報錯**（`MissingPriceError`），不會自己猜一個價格。
- **權重超標分兩種：**
  - 因為買進而超標，當天就會被警告。
  - 因為股價上漲而超標，有 5 個交易日可以修正。
