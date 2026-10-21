# 產生委託（`dplan.orders`）

## 功能

把決策的目標權重換算成委託股數。只能用官方公式，不能手動調整，也不讓 LLM 自己算股數。

```
目標股數 = floor(目標權重 × 前日 NAV ÷ 前日收盤價 ÷ 1000) × 1000
委託股數 = 目標股數 − 目前持股        （正數＝買進，負數＝賣出，0 就不下單）
```

## 怎麼用

範例：`scripts/dry_run.py`（呼叫方式見 [Codebook](../codebook.md)）

```python
from dplan.orders import generate_orders, target_shares

target_shares(0.23, 102_000_000, 1480)      # 15000

orders = generate_orders(decisions, context)
orders[0].side, orders[0].shares             # ("SELL", 2000)
orders[0].derivation_detail
# "target_shares = floor(0.23×102,000,000 / 1480 / 1000)×1000 = 15,000；現持 17,000 → SELL 2,000"
```

完整的計算過程會寫進 `derivation_detail`，主辦方抽查時可以直接對照。

## 注意

- **通常不需要直接呼叫。** ConstraintChecker 會自動呼叫它產生委託。
- **持股不是 1000 的整數倍時會報錯**（`OrderGenerationError`），例如除權後多出零股。這種委託無法用整張下單，要交給人處理。
- **Validator 另外寫了一份同樣的公式來核對**（`validator/formula.py`），這兩份程式故意不共用，避免同一個 bug 兩邊都抓不到。
