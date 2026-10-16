# DecisionModule（`dplan.decision`）

## 功能

根據 MarketInferencer 的市場觀點和推論，請 LLM 決定今天要交易哪些股票、目標權重多少。LLM 只回答「哪一檔、BUY/ADD/TRIM/SELL_ALL、目標權重、引用哪些推論」，**不碰股數**；股票代號在回答格式裡就限定為 150 檔之一。之後由程式完成這些事：

1. 依序編號 D1、D2…，並把 `funding_for` 寫的股票代號換成決策 ID。
2. 檢查每筆決策引用的推論確實和這檔股票有關（用 `inference_tickers` 對照）。
3. 跑 ConstraintChecker：用官方公式產生委託、模擬成交（含手續費）、套用內部緩衝規則。
4. 也會擋下「目標權重換算後股數不變、產生不了委託」的決策，要它改放 no_trade。

不合格就把違規清單（附上 ID 對照，例如 `D1 = TRIM 1101`）交回 LLM 重寫，**最多重試 3 次**。還是不合格就丟出 `AnswerRejectedError`。

- **一次回報所有問題：** 回答裡有格式問題（例如 `funding_for` 指到不存在的買進、同一檔寫兩次）時，能轉換的部分照樣跑完所有檢查，格式問題和現金、檔數等問題一起交回。
- **`funding_for` 最多 5 檔：** 寫在回答格式裡（schema 的上限），模型寫不出更多。
- **有開思考：** `config/settings.yaml` 的 `llm.thinking_budget.decision`（預設 4096），讓模型先算好權重加總再作答。

## 怎麼用

範例：`python scripts/demo_decision.py`（加 `--live` 改呼叫真實模型）

```python
from dplan.decision import decide

result = decide(client, analysis=analysis,          # infer_market 的輸出
                context=context, universe=universe,
                strategy=load_strategy(), benchmarks=[])   # 主動 ETF 持股，沒有資料就傳 []

result.constraints.proposal.decisions            # [Decision]，ID 已編好
result.constraints.proposal.no_trade_decisions
result.constraints.proposal.orders               # 官方公式算出的委託
result.constraints.simulation.cash_pct           # 預估委託後現金比
result.llm_calls                                 # 每次呼叫，含被退回的
```

## 淨買進額度（程式先算好給 LLM）

LLM 很不會把「目標權重」換算成「委託後現金剩多少」，所以程式依 posture 和目前現金，先算出今天**淨買進（買進金額 − 賣出金額）**允許的範圍，直接寫進提示詞（`net_flow_budget`）：

| 意圖 | 下限 | 上限 |
|---|---|---|
| `increase` | 大於 0 | 現金 − 區間下限 − 0.1% 手續費緩衝 |
| `reduce` | 現金 − 區間上限 | 0 與「現金 − 區間下限 − 緩衝」取較小者 |
| `hold` | 「現金 − 區間上限」與 −2% NAV 取較大者 | 「現金 − 區間下限 − 緩衝」與 +2% NAV 取較小者 |

例如現金 7.21%、`increase`、區間 5–12%：淨買進只能在 0 到 +2.11% NAV 之間。

如果因為現金或方向被退回，回饋會多一行 `[BUDGET]`，直接寫出差多少：

```
[BUDGET] your trades buy +23.63% of NAV net (+237,433,500 NTD); allowed +0.00% to +3.28%: cut about 20.35% of NAV of buying
```

## 重試時 LLM 會看到什麼

```
(decision ids used below: D1 = TRIM 1101, D2 = BUY 2324)
- [COVERAGE] 1102 is held but appears in neither decisions nor no_trade_decisions
- [WEIGHT_LIMIT] 2324 weight 12.00% exceeds the 9.00% cap after buying
```

提示詞在 `prompts/decision.md`。
