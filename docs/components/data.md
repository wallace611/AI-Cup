# 資料與設定檔

## 功能

存放不常變動、但每天都會用到的資料。程式透過 `dplan.paths` 取得這些檔案的位置。

| 檔案 | 內容 |
|---|---|
| `data/universe.json` | 150 檔可交易股票：代號、名稱、上市（twse）或上櫃（tpex）、產業、所屬 AI 供應鏈環節 |
| `data/active_etfs/etf_list.json` | 30 檔主動型 ETF，用來計算 Active Share（持股不能和它們太像） |
| `data/active_etfs/<代號>_<日期>.json` | 各 ETF 每日完整持股（只含個股），由 `python -m dplan.etf_holdings` 從 MoneyDJ 下載；pipeline 的 context 階段也會自動更新 |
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
- ETF 清單裡的 `focus` 是光看名稱猜的。實際持股抓下來後，00983A、00989A、00402A 完全沒有台股，00986A、00997A 幾乎沒有，Active Share 對它們一定接近 100%。
- **Active Share 的風險在台股科技型 ETF。** 用 10/15 的持股試算，照 AI 熱門股建倉（2330 + 台光電、奇鋐、健策…）對 00981A、00406A 只有約 20–24%，高於 15% 底線，但低於 25% 警示線。
- **ETF 持股是第三方（MoneyDJ）整理的資料**，官方來源是各投信官網（格式各不相同）。只用於內部檢查，不會寫進 D-Plan。
- **只拿得到最新一期持股，沒有歷史資料。** MoneyDJ 只顯示最新公布的持股，pipeline 也一律使用每檔 ETF 最新的檔案。正式比賽每天跑當天的計畫，用的就是最新公布的持股，沒有問題。**試跑過去的日期時，用的仍是最新持股**（可能比 T-1 還新），這時 Active Share 的數字只能參考。日誌的 `[etf] ... oldest as of <日期>` 會顯示用到的持股日期。
