# ConstraintChecker（`dplan.constraints`）

## 功能

LLM 做完決策之後、組裝 D-Plan 之前的檢查。它會做三件事：

1. 用官方公式產生委託。
2. 模擬成交，這裡**有算手續費**。
3. 用**內部緩衝**（比官方嚴）跑所有規則。

reasoning 階段寫好 D-Plan 的各層後由它檢查；不合格的話 pipeline 停下來，把違規清單印出來並寫在 `reasoning.json`。

## 怎麼用

範例：`scripts/dry_run.py`（呼叫方式見 [Codebook](../codebook.md)）

```python
from dplan.constraints import check_constraints

result = check_constraints(
    market_view.posture, decisions, no_trade_decisions,
    context=context,                 # 前日持股、現金、收盤價
    universe=universe,
    inference_ids={"I1", "I2", "I3"},
    benchmarks=load_benchmarks(),    # 主動 ETF 持股（dplan.pipeline.load_benchmarks）
)

result.passed              # True / False
result.proposal.orders     # 產生的委託
result.feedback()          # 要附加到重試提示詞的違規清單
```

## 範例：決策不合格時的回饋

LLM 原本決定把 2449 買到 12%：

```
- [POSTURE_DIRECTION] posture hold allows |net flow| <= 20,000,000 NTD (2.00% of NAV), but net flow is +102,240,000 NTD
- [CASH_TARGET] estimated cash after orders is -5.33%, outside the declared target_cash_pct_range [3.00%, 8.00%]
- [CASH_LIMIT] estimated cash after orders is -5.33%, outside [2.00%, 25.00%]
- [WEIGHT_LIMIT] 2449 weight 12.00% exceeds the 9.50% cap after buying
```

## 和 Validator 的差別

| | ConstraintChecker | Validator |
|---|---|---|
| 什麼時候跑 | 決策之後，還沒有完整 D-Plan | 組裝完成，提交之前 |
| 限制值 | 內部限制（9.5%、20–30 檔、現金 2–25%） | 官方上限 |
| 手續費 | 有算 | 不算（和主辦方的估算方式一致） |
| 委託股數 | 由它自己產生 | 獨立重算核對 |
| 不合格時 | 交回 LLM 重試 | 查原因、修正後重跑 |

## 注意

- **`benchmarks` 一定要傳。** 有 ETF 持股資料就傳資料；沒有資料就傳 `[]`，會出現一條 INFO 提醒；傳 `None` 代表明確跳過 Active Share 檢查。
- **股票不在 150 檔清單裡，會在產生委託前就退回。**
- **資料本身有問題時直接報錯**（缺收盤價、零股持股），因為這不是 LLM 能修正的。
