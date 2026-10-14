# 資料與設定檔

## 功能

存放不常變動、但每天都會用到的資料。程式透過 `dplan.paths` 取得這些檔案的位置。

| 檔案 | 內容 |
|---|---|
| `data/universe.json` | 150 檔可交易股票：代號、名稱、上市（twse）或上櫃（tpex）、產業、所屬 AI 供應鏈環節 |
| `data/active_etfs/etf_list.json` | 30 檔主動型 ETF，用來計算 Active Share（持股不能和它們太像） |
| `config/etf_strategy.yaml` | 我們繳交的 ETF 策略：名稱、主題、投資理念，之後會放進 LLM 的提示詞 |

## 怎麼用

```python
from dplan.models import load_universe

universe = load_universe()
"2330" in universe.tickers        # True
universe.get("2330").ai_chain     # "chip_asic"
```

## 注意

- `ai_chain`（AI 供應鏈環節）是**我們自己的分類**，不是官方資料。值為 `null` 代表不在 AI 候選池。分類有疑問可以直接改 `universe.json`。
- `etf_strategy.yaml` 的名稱、主題、理念必須和繳交的 docx 一字不差。
- ETF 清單裡有些 `focus` 是 `unknown`，代表光看名稱判斷不出投資台股還是海外，要等抓到持股才知道。
