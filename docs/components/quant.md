# 量化模型（`dplan.quant`）

## 功能

依 `docs/spec/` 的五份規格，每天用 TEJ 資料決定交易，全部是程式、不呼叫 LLM。研究範圍是 `data/buy_universe_106.csv` 的 106 檔（12 個族群），是官方 150 檔的子集。

| 模組 | 檔案 | 一句話 |
|---|---|---|
| BUY | `buy.py` | 106 檔打分數（族群輪動、殘差動能、趨勢、法人、營收），選出買進候選和偏好 |
| HOLD | `hold.py` | 每檔持股：健康續抱／拉回觀察（最多 3 天）／風險觀察 |
| TRIM | `trim.py` | 風險觀察的持股分級減碼 25%／50%／75%；超過上限的減到 9.5% |
| SELL | `sell.py` | 硬風險立即出清；嚴重弱化、減碼後仍弱要連續 2 天；和 TRIM 合併成一份賣出計畫 |
| SWAP | `swap.py` | 補到 20 檔、現金配置到約 15%、最多一組換股；訊號不夠時用合規配置補足；第一天建倉 22 檔 |
| 規則檢查 | `compliance.py` | 計畫用和 Validator 同一套規則檢查（官方公式、檔數、現金、上限、Active Share） |
| 審查規則 | `review.py` | LLM 每檔可以選什麼、選了會改變什麼、效果持續幾天（見 [review.md](review.md)） |
| pipeline 的 quant 階段 | `day.py` | 讀前一天的狀態、跑五個模組、寫出 `runs/<日期>/quant/`；`prepare_day` / `plan_day` 讓 review 用不同的選擇重跑 SWAP |
| pipeline 的 reasoning 階段 | `reasoning.py` | 把計畫寫成 D-Plan 的各層（LLM 寫的理由，沒有就用模板），交給 ConstraintChecker |

共用的部分：`data.py`（讀 TEJ）、`pool.py`（106 檔）、`rank.py`（排名）、`config.py`（讀設定）、`state.py`（跨日狀態）、`basket.py`（權重編碼、整批費稅預檢）。

## 設定與狀態

- **參數**在 `config/quant/{buy,hold,trim,sell,swap}_module_config.json`。組合限制（檔數、單檔上限、現金）只有一份，在 `dplan.core.limits.INTERNAL_LIMITS`。
- **狀態**：HOLD、TRIM、SELL、SWAP 每天寫 `next_*_state.json`，隔天當作 `previous` 讀回來，例如觀察期第幾天、減碼基準股數、出清意圖、換股配對確認了幾天。狀態記錄了設定的雜湊值，設定改過、隊伍不同、或讀到同一天以後的狀態都會被拒收（`StateError`）。

## 在程式裡

```python
from dplan.quant.day import all_cash_pack, run_quant
from dplan.quant.reasoning import build_reasoning

plan = run_quant(context, pack, team_id="TEAM_042", runs_dir=runs, universe=universe,
                 benchmarks=benchmarks)        # 五個模組 + 規則檢查 → QuantPlan
plan.rows, plan.intent, plan.ready              # 今天的交易、淨曝險意圖、能不能用
r = build_reasoning(plan, context, quotes, universe, benchmarks=benchmarks)
r.constraints.passed                            # D-Plan 各層通過 ConstraintChecker
```

## 範例程式

| 指令 | 示範 |
|---|---|
| `python scripts/demo_quant_buy.py`（hold、trim、sell、swap 同理） | 單一模組怎麼呼叫 |
| `python scripts/demo_quant_chain.py` | 從全現金連跑 5 天，看狀態怎麼影響隔天的決定 |
| `python scripts/demo_quant_pipeline.py` | 量化引擎的 quant 和 reasoning 兩段，以及一次跑完 |

## 注意

- **TEJ 每次都要匯出完整歷史**，程式只讀每個資料集最新的那一份；資料要涵蓋到 T-1。
- **價格**：持股用 DataPack 的收盤價，其他股票用交易所的 T-1 收盤價；TEJ 只用來算因子。
- **參數還沒回測**（回測由其他人負責），是規格的起始設定。
