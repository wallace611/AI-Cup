# Validator（`dplan.validator`）

## 功能

提交前的最後一道關卡，檢查 D-Plan 會不會被主辦方拒收或記警告。依序檢查四層，前一層壞得太嚴重就不往下做：

| 層 | 檢查什麼 | 例子 |
|---|---|---|
| 1. 官方 schema | 欄位、型別、格式 | 股數不是 1000 的倍數 |
| 2. Model | 能不能轉成 `DPlan` 物件 | 日期是 `2026-13-40` |
| 3. 文件規則 | 欄位之間對不對得上 | D3 引用不存在的 I9 |
| 4. 組合規則 | 搭配持股資料，看委託後是否違規 | 現金變負的、持股剩 18 檔 |

第 4 層需要持股資料（`--context`），沒給就只跑前三層。

## 怎麼用

命令列：

```powershell
python -m dplan.validator 某檔.json
python -m dplan.validator runs\demo\*.json --context runs\demo\context_2026-10-27.json
python -m dplan.validator 某檔.json --skip HOLDING_COUNT     # 跳過某條規則
```

結束代碼：`0` 代表沒問題，`1` 代表只有警告，`2` 代表會被拒收。

在程式裡：

```python
from dplan.validator import validate_file

report = validate_file(path, context=ctx)
report.clean        # 我們能不能提交（不能有 REJECT 或 WARN）
report.ok           # 主辦方會不會收（不能有 REJECT）
print(report.summary())
```

## 範例輸出

```
REJECT: 4 finding(s)
  [REJECT] REF_ORPHAN at $.decisions[2].inference_refs: D3 references I9, which does not exist in inferences
  [WARN] ORDER_FORMULA at $.decisions[0]: D1 2330: orders total -3,000 shares but the formula gives -2,000 ...
  [WARN] POSTURE_DIRECTION ...: posture reduce requires net selling, but net flow is +2,650,000 NTD
  [WARN] CASH_TARGET ...: estimated cash after orders is 3.75%, outside the declared target_cash_pct_range [8.00%, 15.00%]
```

## 嚴重度

| 等級 | 意思 | 我們的流程 |
|---|---|---|
| `REJECT` | 主辦方會拒收 | 擋下 |
| `WARN` | 主辦方會記警告 | 也擋下 |
| `INFO` | 僅供參考 | 不擋 |

我們的標準比主辦方嚴：警告累積三次就會被取消資格，所以連 WARN 也不放行。

## 規則一覽

- **文件規則：** `ID_FORMAT`、`REF_ORPHAN`、`REF_UNUSED`、`ORDER_DECISION`、`TICKER_DUP`、`ACTION_WEIGHT`、`FUNDING_TARGET`、`CASH_RANGE_ORDER`、`TIME_LOOKAHEAD`、`FILENAME`
- **組合規則：** `ORDER_FORMULA`、`OVERSELL`、`ACTION_STATE`、`COVERAGE`、`UNIVERSE`、`POSTURE_DIRECTION`、`CASH_TARGET`、`FUNDING_GAP`、`CASH_LIMIT`、`HOLDING_COUNT`、`WEIGHT_LIMIT`

每條規則的說明寫在程式碼的 docstring 裡：文件規則在 `validator/doc_rules.py`，組合規則在 `core/rules.py`，`ORDER_FORMULA` 另外在 `validator/formula.py`。

## 新增一條規則

1. 寫一個函式，輸入 D-Plan（組合規則則是輸入 `PortfolioEvaluation`），回傳 `list[Finding]`。
2. 加進 `DOC_RULES` 或 `PORTFOLIO_RULES` 字典。
3. 補一個會通過、一個會失敗的測試。
