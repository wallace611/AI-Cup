# 組件說明

每份文件介紹一個組件：它做什麼、怎麼用、一個簡單範例。想知道細節就直接看程式碼或問人。

| 文件 | 組件 | 一句話 |
|---|---|---|
| [data.md](data.md) | 資料與設定檔 | 150 檔股票池、主動型 ETF 清單、我們的 ETF 策略 |
| [models.md](models.md) | `dplan.models` | 所有模組之間傳遞資料用的格式（D-Plan、持股狀態、股票池） |
| [simulation.md](simulation.md) | `dplan.core` | 模擬「委託成交後組合長怎樣」，以及持股、現金、權重等規則 |
| [validator.md](validator.md) | `dplan.validator` | 提交前最後一道關卡，檢查 D-Plan 會不會被拒收或警告 |

## 整體資料流

```
SourceModule（隊友） ──► sources.json
Ledger ──────────────► 持股、現金、收盤價（PortfolioContext）
        │
        ▼
Observation → MarketInferencer → Decision      ← [LLM] 負責判斷（尚未實作）
        │
        ▼
產生委託 → 模擬 → 組裝 D-Plan → Validator → 提交   ← [code] 負責計算與把關
```

目前完成：models、core（模擬與規則）、validator。

## 快速體驗

```powershell
conda activate ai-cup
python scripts/demo_models.py
```

這支腳本會把一個交易日的流程從頭跑到尾，並示範 Validator 會抓到哪些錯誤。
