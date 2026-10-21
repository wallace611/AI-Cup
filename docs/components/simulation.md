# 模擬與規則（`dplan.core`）

## 功能

回答「這些委託全部成交後，組合會長怎樣、有沒有違規」。所有計算都由程式完成，不呼叫 LLM。

| 模組 | 作用 |
|---|---|
| `core.proposal` | `TradeProposal`：只包含 posture、decisions、no_trade、orders，是規則的輸入 |
| `core.simulate` | 用前一天收盤價模擬成交，算出委託後的持股、權重、現金比、淨買賣金額 |
| `core.limits` | 兩組限制值：`OFFICIAL_LIMITS`（官方上限）和 `INTERNAL_LIMITS`（我們自己留的緩衝） |
| `core.decision_rules` | 只看決策本身的規則，例如買賣方向和 action 是否一致、同一檔有沒有重複 |
| `core.rules` | 需要持股資料的規則，例如持股檔數、權重、現金比、宣告方向、Active Share |
| `core.active_share` | 計算我們和主動型 ETF 的 Active Share |
| `core.report` | 檢查結果的格式：`Finding`（一個問題）和 `ValidationReport`（全部問題） |

ConstraintChecker 和 Validator 共用這些規則，差別只在套用哪一組限制值、要不要算手續費。

ConstraintChecker 執行時還沒有完整的 D-Plan，所以規則吃的是較小的 `TradeProposal`，而不是 `DPlan`。

## 怎麼用

範例：`scripts/dry_run.py`（呼叫方式見 [Codebook](../codebook.md)）

```python
from dplan.core.simulate import simulate

sim = simulate(context, orders)
sim.cash_pct          # 0.047     委託後現金比
sim.net_buy           # 2240000   買進金額 − 賣出金額
sim.holding_count     # 23
sim.weights_after     # {"2330": 0.219, ...}
```

## 限制值

| | 官方 | 內部限制 |
|---|---|---|
| 持股檔數 | 20–30 | 20–30 |
| 單檔權重 | 10%（2330 是 25%） | 9.5%（2330 是 24.5%） |
| 現金比 | 0–25% | 2–25% |
| Active Share | 低於 15% 擋下 | 低於 25% 只提醒 |

權重留 0.5% 緩衝、現金至少留 2%，是因為實際成交價是當天的成交均價，不是前一天的收盤價，結算後的權重和現金會有偏差；股數是確定的，所以檔數不留緩衝。量化模組（`dplan.quant`）用的也是這一組限制。

## Active Share

```
Active Share = ½ × Σ |我們的權重 − ETF 的權重|    （只比雙方各自的前 N 大持股，和每檔 ETF 分別比）
```

比賽辦法寫前 15 大，主辦單位 10/16 的回覆卻說前十大；權重是「佔 NAV 的比例」還是「前 N 大內重新正規化」也沒寫清楚。所以前 10、前 15 × 兩種權重，四種都算，取最低（最嚴格）的那個。ETF 持股檔案的格式寫在 `core/active_share.py` 的 `EtfHoldings`。

## 注意

- **預設不扣手續費**，和主辦方收件時的估算方式一樣。要保守估計時傳 `include_fees=True`。
- **缺收盤價會直接報錯**（`MissingPriceError`），不會自己猜一個價格。
- **權重超標分兩種：**
  - 因為買進而超標，當天就會被警告。
  - 因為股價上漲而超標，有 5 個交易日可以修正。`dplan.drift` 會從 `runs/` 裡每天存的 `portfolio_context.json` 算出已經連續超標幾天，**滿 3 天還沒減碼，`DRIFT_TRIM` 就會擋下計畫**。TRIM 模組在超重的第一天就會減碼，所以這是最後一道防線。
