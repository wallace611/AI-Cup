# Models（`dplan.models`）

## 功能

定義所有模組之間傳遞資料的格式。每個模組都是「讀進一種 model、輸出另一種 model」，格式錯了在建立物件的當下就會報錯。

| Model | 代表什麼 |
|---|---|
| `DPlan` | 一份完整的 D-Plan，和官方 schema 一一對應 |
| `Observation`、`MarketView`、`Inference`、`Decision`、`NoTradeDecision`、`Order`… | D-Plan 裡的各層 |
| `PortfolioContext` | 前一天收盤後的狀態：NAV、現金、持股、收盤價 |
| `Universe` | 150 檔股票池 |

## 怎麼用

範例：`scripts/dry_run.py`（呼叫方式見 [Codebook](../codebook.md)）

```python
from dplan.models import load_dplan, write_dplan, dump_dplan

plan = load_dplan(path)        # 讀檔；格式不對會拋出 ValidationError
plan.decisions[0].ticker       # "2330"
plan.filename                  # "D-Plan_TEAM_042_2026-10-28.json"
plan.source_ids                # ["S1", "S2", ...]

write_dplan(plan, out_path)    # 寫檔（UTF-8）
dump_dplan(plan)               # 轉成 dict
```

自己建立一筆決策：

```python
from dplan.models import Decision

Decision(decision_id="D1", ticker="2330", action="TRIM",
         target_weight=0.23, inference_refs=["I1"])

Decision(..., target_weight=0.3, ...)   # 報錯：schema 規定上限 0.25
```

## 設計原則

- **只檢查格式，不檢查語意。** 引用不存在的 ID（例如 `I9`）在 model 這層不會報錯，交給 Validator 處理。
- **sources 不解析。** sources 由隊友的系統產生，`plan.sources` 就是原始的 dict 清單，原封不動放進 D-Plan。
- **讀進來再寫出去，內容完全不變。** 時間戳存成字串，整數不會變成小數。
