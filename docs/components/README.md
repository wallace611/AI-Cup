# 組件說明

每份文件介紹一個組件：它做什麼、怎麼用、一個簡單範例。想知道細節就直接看程式碼或問人。

**每天負責執行的人，先看 [操作手冊](../runbook.md)**：要準備什麼、指令怎麼下、每一步檢查什麼、出錯怎麼辦。

**要用程式呼叫 agent 的人，看 [Codebook](../codebook.md)**：最頂層的函數、參數、回傳值和例外，照著寫就能跑完一天。

| 文件 | 組件 | 一句話 |
|---|---|---|
| [data.md](data.md) | 資料與設定檔 | 150 檔股票池、主動型 ETF 清單、我們的 ETF 策略 |
| [models.md](models.md) | `dplan.models` | 所有模組之間傳遞資料用的格式（D-Plan、持股狀態、股票池） |
| [pipeline.md](pipeline.md) | `dplan.pipeline` | **從這裡開始**：一個指令跑完一天，每一段寫到 `runs/<日期>/` |
| [market_data.md](market_data.md) | `dplan.market_data`、`dplan.datapack`、`dplan.context` | 交易日曆、前一日收盤價、後台資料包，組出當天的持股狀態 |
| [simulation.md](simulation.md) | `dplan.core` | 模擬「委託成交後組合長怎樣」，以及各種共用的檢查規則 |
| [orders.md](orders.md) | `dplan.orders` | 用官方公式把決策換算成委託股數 |
| [constraints.md](constraints.md) | `dplan.constraints` | LLM 做完決策後的檢查，不合格就把原因交回去重寫 |
| [market_inferencer.md](market_inferencer.md) | `dplan.market_inferencer` | [LLM] 市場觀點和個股推論，答案不合格會附上問題重問 |
| [decision.md](decision.md) | `dplan.decision` | [LLM] 決定交易和目標權重，不合格就帶著違規清單重寫（最多 3 次） |
| [assembler.md](assembler.md) | `dplan.assembler`、`dplan.fallback` | 把各階段產出組成 D-Plan；緊急時產生不交易的 D-Plan |
| [validator.md](validator.md) | `dplan.validator` | 提交前最後一道關卡，檢查 D-Plan 會不會被拒收或警告 |
| [llm.md](llm.md) | `dplan.llm` | 呼叫 LLM 的統一介面（Gemini），包含第一次設定步驟 |

## 整體資料流

```
SourceModule（隊友） ──► sources.json
DataPack + 交易所收盤價 ► 持股、現金、收盤價（PortfolioContext）
        │
        ▼
Observation → MarketInferencer → Decision      ← [LLM] 負責判斷（Observation 尚未實作）
                                   ▲    │
                          違規清單  │    ▼
                              ConstraintChecker（含產生委託）
                                        │ 通過
                                        ▼
                       組裝 D-Plan → Validator → 人工上傳   ← [code] 負責計算與把關
```

目前完成：models、market_data 與 context、core（模擬與規則）、orders、constraints、assembler、fallback、validator、llm（介面與 Gemini 連線）、market_inferencer、decision、pipeline。尚未完成：ObservationModule。

## 範例程式

每個組件在 `scripts/` 都有一支簡短的 `demo_<組件>.py`，示範在程式裡怎麼呼叫它：

```powershell
conda activate ai-cup
python scripts/demo_context.py       # 換成 models、orders、simulation、constraints、
                                     #   assembler、fallback、validator、llm、
                                     #   market_inferencer、decision、pipeline、drift、
                                     #   etf_holdings
```
