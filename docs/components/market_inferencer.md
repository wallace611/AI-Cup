# MarketInferencer（`dplan.market_inferencer`）

## 功能

把當天的事實（observations）變成判斷，分兩次呼叫 LLM：

1. **市場觀點（market_view）：** regime、stance，以及 posture（淨曝險意圖＋委託後現金區間）。
2. **個股推論（inferences）：** 第 1 步的 posture 會原文貼進提示詞，當成必須遵守的承諾。

**股票代號在回答格式裡就限定為 150 檔之一**（JSON schema 的 enum），模型填不出股票池以外的代號。其餘部分，每個回答都會**用程式檢查**，不合格就把問題清單附回提示詞重問，**每個階段最多重問 2 次**；還是不合格就丟出 `AnswerRejectedError`。提示詞也會先講清楚數量上限（最多 60 條推論、每條最多引用 10 筆事實），避免模型一開始就把每檔股票各寫一條。

| 檢查 | 例子 |
|---|---|
| 引用的 obs_id 存在 | `basis_refs cites ['O9'], which are not in the observations` |
| 現金區間在內部限制 2–22% 之內、下限 ≤ 上限 | `cash range [0.0, 0.25] must lie within [0.02, 0.22]` |
| 現金超過 22%（例如第一天全現金）時意圖必須是 increase | `the intent must be increase` |
| 每檔持股都至少被一條推論涵蓋 | `holdings ['2317'] are not covered by any inference` |

## 怎麼用

範例：`python scripts/demo_market_inferencer.py`（加 `--live` 改呼叫真實模型）

```python
from dplan.briefing import load_strategy, recent_plans
from dplan.market_inferencer import infer_market

analysis = infer_market(client, observations=observations, context=context,
                        universe=universe, strategy=load_strategy(),
                        recent=recent_plans(context.trade_date))   # 前 3 天的 D-Plan，避免反覆翻多翻空

analysis.market_view          # MarketView（直接放進 D-Plan）
analysis.inferences           # [Inference]，ID 由程式編 I1、I2…
analysis.inference_tickers    # {"I1": ["2330"], ...} 每條推論涵蓋哪些股票，給 DecisionModule 用，不進 D-Plan
analysis.llm_calls            # 每次呼叫的 token，含被退回的那次，給 agent_metadata
```

## 相關檔案

- **提示詞：** `prompts/market_view.md`、`prompts/inferences.md`，退回重問時附加 `prompts/fix_errors.md`。
- **`dplan.briefing`：** 把策略、持股、事實、股票池、近期計畫轉成提示詞裡的文字區塊。DecisionModule 也會共用。
- **`dplan.llm.checked.ask_checked`：** 「呼叫 → 檢查 → 附上問題重問」的共用流程。

## 注意

- **模型只會用 observations 裡的事實**，所以 observations 沒涵蓋到的股票，不會被列為買進候選。第一天要建 20 檔以上，前提是 sources 有足夠的個股資料。
- **實測 `gemini-3.5-flash-lite` 偶爾會寫出 observations 裡沒有的說法**（例如「美股四大指數」）。正式上場前要用真實資料試跑，看需不需要換更強的模型。
