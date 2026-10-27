# 組件說明

每份文件介紹一個組件：它做什麼、怎麼用、一個簡單範例。想知道細節就直接看程式碼或問人。

**每天負責執行的人，先看 [操作手冊](../runbook.md)**：要準備什麼、指令怎麼下、每一步檢查什麼、出錯怎麼辦。

**要用程式呼叫 agent 的人，看 [Codebook](../codebook.md)**：最頂層的函數、參數、回傳值和例外，照著寫就能跑完一天。

| 文件 | 組件 | 一句話 |
|---|---|---|
| [data.md](data.md) | 資料與設定檔 | 150 檔股票池、主動型 ETF 清單、我們的 ETF 策略 |
| [models.md](models.md) | `dplan.models` | 所有模組之間傳遞資料用的格式（D-Plan、持股狀態、股票池） |
| [pipeline.md](pipeline.md) | `dplan.pipeline` | **從這裡開始**：一個指令跑完一天，每一段寫到 `runs/<日期>/` |
| [tejprep.md](tejprep.md) | `tejprep` | 每天把 TEJ 的四個 zip 拆成每檔股票一個檔案（獨立於 dplan） |
| [news.md](news.md) | `dplan.news` | 每天從新聞 API 下載上次決策以來的新聞事實，給 review 看 |
| [quant.md](quant.md) | `dplan.quant` | 量化模型（BUY、HOLD、TRIM、SELL、SWAP）產出計畫，再寫成 D-Plan 的各層 |
| [review.md](review.md) | `dplan.review`、`dplan.quant.review` | [LLM] 逐檔審查量化計畫，在程式允許的選項內調整，程式重跑計畫再檢查 |
| [market_data.md](market_data.md) | `dplan.market_data`、`dplan.datapack`、`dplan.context` | 交易日曆、前一日收盤價、後台資料包，組出當天的持股狀態 |
| [simulation.md](simulation.md) | `dplan.core` | 模擬「委託成交後組合長怎樣」，以及各種共用的檢查規則 |
| [orders.md](orders.md) | `dplan.orders` | 用官方公式把決策換算成委託股數 |
| [constraints.md](constraints.md) | `dplan.constraints` | 決策寫好後的檢查：用官方公式產生委託，用內部限制檢查 |
| [assembler.md](assembler.md) | `dplan.assembler`、`dplan.fallback` | 把各階段產出組成 D-Plan；緊急時產生不交易的 D-Plan |
| [validator.md](validator.md) | `dplan.validator` | 提交前最後一道關卡，檢查 D-Plan 會不會被拒收或警告 |
| [llm.md](llm.md) | `dplan.llm` | 呼叫 LLM 的統一介面（Gemini），包含第一次設定步驟 |

## 整體資料流

```
DataPack + 交易所收盤價 ► 持股、現金、收盤價（PortfolioContext）
新聞 API ► news：前一個交易日到 T-1 的新聞事實
TEJ 匯出檔 + 前一天的狀態 ─┐
        │                  ▼
        └──► quant：BUY → HOLD → TRIM → SELL → SWAP → 規則檢查   ← [code] 量化模型產出計畫
                           │
                           ▼
             review：LLM 逐檔選擇（+ 新聞事實）→ 程式重跑 SWAP     ← [LLM] 在允許的選項內調整
                           │
                           ▼
             reasoning：事實、推論、市場觀點、決策
                           │
                           ▼
              ConstraintChecker（含產生委託）
                           │ 通過
                           ▼
          組裝 D-Plan → Validator → 人工上傳                     ← [code] 負責計算與把關
```

這是預設的 `agent` 引擎。`--engine quant` 跳過 news 和 review（全程是程式，技術失敗時的備案）。

目前完成：models、market_data 與 context、core（模擬與規則）、orders、constraints、assembler、fallback、validator、llm、news（新聞事實由隊友的新聞 API 整理，我們下載）、quant（五個模組、quant 與 reasoning 兩段）、review、pipeline。

## 範例程式

在程式裡怎麼呼叫各組件，看 [Codebook](../codebook.md)；完整、可以直接執行的範例是 `scripts/dry_run.py`（多天試跑，執行方法見 Codebook）。之後新增的組件會另外附 `scripts/demo_<組件>.py`。
