# Review（`dplan.review`、`dplan.quant.review`）

## 功能

[LLM] 量化模型產出計畫後，LLM 逐檔看計畫和新聞，**從程式允許的選項中挑一個**；程式把選擇當成限制條件重跑 SWAP，再檢查一次所有規則。LLM 不寫權重、股數或 ID，只寫選擇和理由；它寫的理由會成為 D-Plan 的推論和市場觀點。

| 選擇 | 效果 | 哪些股票可以選 |
|---|---|---|
| `follow` / `keep` | 照計畫／不交易 | 全部 |
| `delay` | 今天不賣，隔天重新提出 | 一般減碼、非硬風險的出清；最多連續 2 天 |
| `skip` | 今天不買，**3 個交易日內**都不會被買 | 新買、加碼、合規配置、首日建倉 |
| `less` / `more` | 買進偏好 ×0.5／×1.5 | 訊號買進、首日建倉 |
| `add` / `reduce` | 加／減約 1% NAV（整張）；減碼後 3 天內不會被買回 | 健康（HOLD）的持股 |
| `reject` | 放棄今天的機會換股 | 換股的兩檔 |

- **鎖定**（只能 `follow`）：硬風險出清、超過上限的減碼。
- 每天最多 5 檔和計畫不同；參數在 `config/quant/review_module_config.json`。
- **posture（intent、現金區間）仍由程式依最後的計畫決定**。

## 程式檢查（不合格就附上原因重問，最多 3 次）

- 每檔都要回答一次，選項必須是那檔允許的。
- 引用的事實 ID 要存在，而且一定要包含那檔自己的事實。
- 和計畫不同的不超過 5 檔。
- **用這些選擇重跑出來的計畫要能通過規則**，不行就把原因交回去（`[PLAN] ...`）。

## 在程式裡

範例：`python scripts/dry_run.py --day1 2026-09-15 --days 5`（agent 引擎，每天都會跑 review；執行方法見 [Codebook](../codebook.md)）

```python
from dplan.quant.day import prepare_day
from dplan.review import review_plan

day = prepare_day(context, pack, team_id=..., runs_dir=..., universe=..., benchmarks=...)
result, planned = review_plan(client, day, base_plan, observations=facts, news=news,
                              strategy=load_strategy(), cfg=load_review_config(),
                              news_links=links)  # news_links.json，可以不給
result.choices      # {代號: 選擇}
planned.plan        # 用這些選擇重跑的計畫
```

Pipeline 裡是 `agent` 引擎的 `review` 階段，結果寫在 `runs/<日期>/review.json` 和 `runs/<日期>/review/`。

## 注意

- **選擇的效果會跨日**：`skip`、`reduce` 的 3 天封鎖和 `delay` 的連續天數寫在 `review/next_review_state.json`。只跑 `quant` 引擎的日子也會遵守還沒到期的封鎖。
- **新聞事實**由 news 階段寫在 `runs/<日期>/observations.json`（加上 `sources.json`，見 [news.md](news.md)），直接提到某檔的新聞會列在那檔底下；沒有新聞也照樣跑，只看量化報告。
- **LLM 的部分沒辦法可靠回測**：模型可能「記得」歷史行情，所以影響範圍有上限。
