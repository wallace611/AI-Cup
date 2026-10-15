# 組件說明

每份文件介紹一個組件：它做什麼、怎麼用、一個簡單範例。想知道細節就直接看程式碼或問人。

| 文件 | 組件 | 一句話 |
|---|---|---|
| [data.md](data.md) | 資料與設定檔 | 150 檔股票池、主動型 ETF 清單、我們的 ETF 策略 |
| [models.md](models.md) | `dplan.models` | 所有模組之間傳遞資料用的格式（D-Plan、持股狀態、股票池） |
| [simulation.md](simulation.md) | `dplan.core` | 模擬「委託成交後組合長怎樣」，以及各種共用的檢查規則 |
| [orders.md](orders.md) | `dplan.orders` | 用官方公式把決策換算成委託股數 |
| [constraints.md](constraints.md) | `dplan.constraints` | LLM 做完決策後的檢查，不合格就把原因交回去重寫 |
| [assembler.md](assembler.md) | `dplan.assembler`、`dplan.fallback` | 把各階段產出組成 D-Plan；緊急時產生不交易的 D-Plan |
| [validator.md](validator.md) | `dplan.validator` | 提交前最後一道關卡，檢查 D-Plan 會不會被拒收或警告 |
| [llm.md](llm.md) | `dplan.llm` | 呼叫 LLM 的統一介面（Gemini），包含第一次設定步驟 |

## 整體資料流

```
SourceModule（隊友） ──► sources.json
Ledger ──────────────► 持股、現金、收盤價（PortfolioContext）
        │
        ▼
Observation → MarketInferencer → Decision      ← [LLM] 負責判斷（尚未實作）
                                   ▲    │
                          違規清單  │    ▼
                              ConstraintChecker（含產生委託）
                                        │ 通過
                                        ▼
                       組裝 D-Plan → Validator → 人工上傳   ← [code] 負責計算與把關
```

目前完成：models、core（模擬與規則）、orders、constraints、assembler、fallback、validator、llm（介面與 Gemini 連線）。

## 快速體驗

```powershell
conda activate ai-cup
python scripts/demo_models.py
```

這支腳本會把一個交易日的流程從頭跑到尾，示範 ConstraintChecker 會退回什麼樣的決策，以及 Validator 會抓到哪些錯誤。
