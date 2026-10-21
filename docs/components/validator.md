# Validator（`dplan.validator`）

## 功能

提交前的最後一道關卡，檢查 D-Plan 會不會被主辦方拒收或記警告。依序檢查四層，前一層壞得太嚴重就不往下做：

| 層 | 檢查什麼 | 例子 |
|---|---|---|
| 1. 官方 schema | 欄位、型別、格式 | 股數不是 1000 的倍數 |
| 2. Model | 能不能轉成 `DPlan` 物件 | 日期是 `2026-13-40` |
| 3. 文件規則 | 欄位之間對不對得上 | D3 引用不存在的 I9 |
| 4. 組合規則 | 搭配持股資料，看委託後是否違規 | 現金變負的、持股剩 18 檔 |

第 4 層需要持股資料（`--context`），沒給就只跑前三層。Active Share 還需要主動 ETF 的持股資料（`benchmarks` 參數），沒給就不檢查。

## 怎麼用

範例：pipeline 每次最後都會跑它，結果在 `runs/<日期>/validation.txt`；單獨驗證一份檔案用 `python -m dplan.validator <檔案> --context <portfolio_context.json>`

命令列：

```powershell
python -m dplan.validator 某檔.json
python -m dplan.validator tests\fixtures\D-Plan_*.json --context tests\fixtures\context_2026-10-28.json
python -m dplan.validator 某檔.json --skip HOLDING_COUNT     # 跳過某條規則
```

結束代碼：`0` 代表沒問題，`1` 代表只有警告，`2` 代表會被拒收。

在程式裡：

```python
from dplan.validator import validate_file

report = validate_file(path, context=ctx)                  # benchmarks=[...] 可加上 Active Share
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

| 規則 | 放在哪裡 | ConstraintChecker 也會跑？ |
|---|---|---|
| `ID_FORMAT`、`REF_ORPHAN`、`REF_UNUSED`、`TIME_LOOKAHEAD`、`FILENAME` | `validator/doc_rules.py` | 否，只在 Validator |
| `ORDER_DECISION`、`TICKER_DUP`、`ACTION_WEIGHT`、`FUNDING_TARGET`、`CASH_RANGE_ORDER` | `core/decision_rules.py` | 是 |
| `OVERSELL`、`ACTION_STATE`、`COVERAGE`、`UNIVERSE`、`POSTURE_DIRECTION`、`CASH_TARGET`、`FUNDING_GAP`、`CASH_LIMIT`、`HOLDING_COUNT`、`WEIGHT_LIMIT`、`ACTIVE_SHARE` | `core/rules.py` | 是 |
| `DRIFT_TRIM` | `core/rules.py` | 只在 ConstraintChecker（需要 `runs/` 的歷史天數） |
| `ORDER_FORMULA` | `validator/formula.py` | 否，委託本來就由它產生 |

每條規則的說明寫在程式碼的 docstring 裡。

## 新增一條規則

1. 決定放哪裡：只看整份文件的放 `doc_rules.py`；只看決策和委託的放 `decision_rules.py`；需要持股資料的放 `rules.py`。
2. 寫一個函式回傳 `list[Finding]`，加進該檔案的規則字典。
3. 補一個會通過、一個會失敗的測試。
