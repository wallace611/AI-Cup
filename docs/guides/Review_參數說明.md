## 0. 一分鐘理解這份設定

**REVIEW 是讓 LLM 在「被允許的選項」裡審查量化計畫，而不是交給 AI 自由下單。**

```text
BUY（找股票）+ HOLD（是否續抱）+ TRIM（減碼）+ SELL（出清）
                               ↓
                       SWAP 初版交易計畫
                               ↓
        REVIEW：列出每檔股票當日「合法的 AI 選項」
                               ↓
          Gemini 根據量化資料及提供的新聞作選擇
                               ↓
       Python 核對選項、每日變更檔數與引用事實
                               ↓
       將選擇變成 Overrides，交回 SWAP 重新配置
                               ↓
           重新計算股數、資金及限制 → D-Plan
```

**速記**：`block_days` 管暫時不能買回多久；`max_delay_days` 管可以拖延賣出多久；`step_weight` 管微調持股的大小；`less_multiplier`／`more_multiplier` 管買進偏好倍率；`max_changes` 管一天最多改動幾檔股票。

**重要區別**：本設定**不決定**選哪家 LLM，也不是模型 temperature 或 thinking budget。模型選擇在 `config/settings.yaml` 和 LLM 連線層。

## 1. 原始 JSON 與欄位速查

```json
{
  "version": "REVIEW-v1.0",
  "swap_config": "swap_module_config.json",
  "parameters": {
    "block_days": 3,
    "max_delay_days": 2,
    "step_weight": 0.01,
    "less_multiplier": 0.5,
    "more_multiplier": 1.5,
    "max_changes": 5
  }
}
```

| 參數 | 現值 | 一句話理解 | 調高後通常會…… |
|---|---:|---|---|
| `version` | `REVIEW-v1.0` | REVIEW 規則版本；用於跨日狀態銜接 | 不是強度參數；任意改版可能影響狀態連續性 |
| `swap_config` | `swap_module_config.json` | 指定下游 SWAP 的設定檔 | 檔名而非量化數字，不應當作調參 |
| `block_days` | 3 | `skip` 或 `reduce` 後，禁止買進／買回的期間 | 被擋住的時間更長，減少快速反覆交易 |
| `max_delay_days` | 2 | 一般風險賣單最多**連續**延後的天數 | AI 可延後更久，風險暴露可能增加 |
| `step_weight` | 0.01 | `add`／`reduce` 一次要求約 **1% NAV** 的部位微調 | 單次加減碼較大，可能更難滿足風控 |
| `less_multiplier` | 0.5 | `less` 使該買進候選的**偏好**乘上 0.5 | 減少買進的效果變弱（倍率越接近 1） |
| `more_multiplier` | 1.5 | `more` 使該買進候選的**偏好**乘上 1.5 | 提高該候選在資金分配中的相對優先度 |
| `max_changes` | 5 | 一天最多有 **5 個股票代號**偏離預設 `follow`／`keep` | 允許 AI 更大幅度改變原始計畫 |

## 2. REVIEW 可以選什麼？九種動作

| 選項 | 白話意義 | 典型適用對象 | 注意事項 |
|---|---|---|---|
| `follow` | 照 SWAP 交易計畫做 | 有計畫交易的股票 | 硬風險、強制權重修正通常只能選它 |
| `keep` | 沒有交易，保留原持股 | 無計畫交易的股票 | 不是取消既有賣單的指令 |
| `delay` | 今天先不賣，後續再重評 | 可延後的 `RISK_TRIM`／`RISK_EXIT` | 最多連續 `max_delay_days`；鎖定賣單不可延後 |
| `skip` | 這次買進跳過 | 一般買進、首日建倉、合規補足 | 觸發 `block_days` 暫時禁止買進 |
| `less` | 降低這檔買進的偏好 | 一般配置買進、首日建倉 | **非**直接把最後買入股數砍半 |
| `more` | 提高這檔買進的偏好 | 一般配置買進、首日建倉 | **非**直接把最終部位放大 1.5 倍 |
| `add` | 對健康持股加碼約 1% NAV | 無既定交易且未受禁止買進限制的健康持股 | 仍須重新計算整張及現金限制 |
| `reduce` | 對健康持股減碼約 1% NAV | 無既定交易的健康持股 | 至少保留一張，並觸發禁止買回期 |
| `reject` | 拒絕當日機會型換股 | `OPPORTUNITY_IN`／`OPPORTUNITY_OUT` | 與換股配對有關，不代表全面取消其他交易 |

### 2.1 哪些選項不是每檔都能用？

`review.py` 的 `options()` 會依每檔股票的交易來源和健康狀態動態提供選項：

- **強制風險賣出／權重修正**：若在 `locked_sells`，只能 `follow`。
- **一般風險減碼／出清**：可 `follow` 或 `delay`，但已達連續延後上限時只能 `follow`。
- **一般買進、首日建倉**：可 `follow`、`less`、`more`、`skip`。
- **合規補足買進**：只能 `follow` 或 `skip`，**沒有** `less`／`more`。
- **機會型換股**：可 `follow` 或 `reject`。
- **沒有計畫交易的健康持股**：通常可 `keep`、`add`、`reduce`；若該股被禁止買進，則只有 `keep`、`reduce`。
- **其他無計畫交易持股**：只能 `keep`。

**因此「模型想做」不等於「當天可做」**：只要不在 `options()` 回傳的選項內，就不應被接受。

## 3. 六個數值參數的具體例子

### 3.1 `block_days = 3`：避免今天取消、明天又買

例如週一 Gemini 對 A 股票選 `skip`。依原始碼註解，封鎖天數**包含決策當日**：若沒有休市與其他事件，週一、週二、週三都在封鎖期間，週四才可能重新列入（仍要符合 BUY／SWAP 的其他條件）。`reduce` 也會啟動封鎖；再次 `skip` 或 `reduce` 會重設封鎖計時。

跨日封鎖狀態由 `ReviewState.blocks` 保存，依有效交易日經過數量遞減，非單純以日曆日遞減。

### 3.2 `max_delay_days = 2`：一般風險單不能無限拖延

例如週一某股出現可延後的 TRIM：

| 日期 | 模型選擇 | 是否可行（假設每日連續觀測） |
|---|---|---|
| 週一 | `delay` | 可以，累積延後 1 日 |
| 週二 | `delay` | 可以，累積延後 2 日 |
| 週三 | `delay` | **不可以**，已達上限；只能 `follow` |

如果中間缺少連續觀測，程式會清除連續延後計數；這不代表風險訊號一定消失，而是計數規則重新開始。硬風險鎖定單完全不適用延後。

### 3.3 `step_weight = 0.01`：NAV 的 1%，不是股價 1%

假設投資組合 NAV 為新台幣 1 億元：

```text
1 億 × 0.01 = 100 萬元
```

`add` 或 `reduce` 表示希望增加或減少**約 100 萬元**的持股價值，再由 SWAP 換算整張、處理費用及限制；不保證剛好成交 100 萬元，更不代表股價需要變動 1%。

### 3.4 `less_multiplier = 0.5` 與 `more_multiplier = 1.5`

假設 SWAP 初版分配前的候選買進偏好：A＝2、B＝1。

- 對 A 選 `less`：A 偏好變 **1**，B 仍是 1；後續重新正規化與配資。
- 對 A 選 `more`：A 偏好變 **3**，B 仍是 1；後續重新正規化與配資。

這個例子只是說明**相對偏好**如何改變。最終買進金額仍受現金、持股數、單股權重、整張股數等限制影響，不能保證持股金額也恰好乘以 0.5 或 1.5。

### 3.5 `max_changes = 5`：最多改五檔，不是每天只准買賣五檔

程式把 `follow`／`keep` 視為遵循原計畫，其餘選擇都列入變更股票清單。`max_changes = 5` 控制這份清單的股票代號數量。假設原本要交易 12 檔，Gemini 對 3 檔選 `skip`／`delay`／`more`，其餘 `follow`，則只算 **3 檔變更**。

## 4. AI 給出的答案長什麼樣？

提示詞 `prompts/review.md` 要求市場觀點與每一檔股票的判斷，其中包含：

| 欄位 | 用途 |
|---|---|
| `market.regime`、`market.stance` | 對市場狀態與操作立場的描述 |
| `market.logic` | 為什麼這樣判斷，使用繁體中文 |
| `market.counter_evidence` | 哪些反向證據會使判斷改變 |
| `market.basis_refs` | 市場判斷所引用的事實編號 |
| `stocks[].ticker` | 股票代號 |
| `stocks[].choice` | 當日允許選擇之一 |
| `stocks[].premise_refs` | 個股決策引用的事實編號 |
| `stocks[].logic` | 個股選擇的理由及數據 |
| `stocks[].counter_evidence` | 什麼條件下應重新評估 |

模型不直接輸入股數、價格或目標權重；由程式將合法選擇轉為 `Overrides`，交給 SWAP 重新計算。

Prompt 也明確指出：若沒有額外、可信的理由，應**優先 `follow` 或 `keep`**，而不是為了表現「AI 有用」而刻意修改。

## 5. REVIEW 的跨日狀態：不能只看今天

跨日狀態主要包含：

```text
runs/<交易日期>/review/next_review_state.json
  ├─ blocks：各股仍有幾個有效觀測日不可買
  └─ delays：各股連續延後風險賣單的次數
```

- `blocks`：跨日遞減，保留有效的禁止買入限制。
- `delays`：只有狀態連續時才保留；不連續就清空連續延後計數。
- `persisted_overrides()`：即使當天沒有新的 LLM 審查，也能將還在生效的封鎖條件帶入 SWAP。

**容易誤解**：REVIEW 輸出的「今天不賣」是決策，不代表隔天不用重新檢查；也不代表已經取消風險或解除了官方規則。

## 6. 換成 GPT、Claude、Qwen 或 DeepSeek 也適用嗎？

**REVIEW 的六個參數原則上可以共用，但目前這份專案的 LLM 工廠只有 `gemini` Provider 分支。** 這是兩個不同層次：

| 層次 | 內容 | 換模型時 |
|---|---|---|
| 決策規則層 | `review_module_config.json`、`quant/review.py` | 通常可原封不動沿用 |
| 提示詞層 | `prompts/review.md` | 可作基準，但須測試各模型的遵循效果 |
| 模型抽象介面 | `llm/base.py` | 儘量共用 |
| 模型接入層 | `llm/gemini.py`、`llm/__init__.py` | 需加入新 Provider 並處理回傳格式／錯誤 |
| 執行設定層 | `config/settings.yaml` | 需改供應商、模型名稱與適當的授權資訊 |

目前 `src/dplan/llm/__init__.py` 的 `make_client()` 僅接受 `settings.provider == "gemini"`，其他 provider 會拋出 `LLMConfigError`。**因此只在 `settings.yaml` 寫 `provider: openai` 或 `provider: qwen` 並不能保證程式可運作。**

### 6.1 多模型比較的正確方式

```text
         同一日 DataPack／市場新聞／SWAP 原始計畫
                          ↓
         同一份 review_module_config.json
                 ↙        ↓         ↘
              Gemini     GPT        Qwen
                 ↘        ↓         ↙
            各自的 REVIEW 選擇與理由
                          ↓
       分別套回 SWAP → 驗證合規 → 比較結果
                          ↓
               與 quant-only 基準對比
```

公平比較應固定輸入日期、事實資料、量化版本與 REVIEW 權限，再觀察模型是否正確理解資訊，而不是同時修改大量量化參數。

| 比較面向 | 建議檢查的問題 |
|---|---|
| 格式合規 | 每檔股票都有答案嗎？選項有沒有超出允許集合？ |
| 引用真實性 | 理由是否能對應實際給出的 `fact id`，有沒有捏造新聞？ |
| 修改率 | 改了幾檔？哪些改動確實有額外依據？ |
| 重現性 | 相同輸入重跑，結果有多大的差異？ |
| 執行可行性 | 重新 SWAP 後是否違反現金、股數、權重與交易限制？ |
| 交易成效 | 與 quant-only 比，成本後報酬、回撤、換手率是否改善？ |

**不要只比「哪個模型說得比較有道理」。** REVIEW 的好壞必須搭配規則驗證與樣本外績效分析，才能評估它是否真的帶來價值。

## 7. 實際調參時，先看哪裡？

| 你希望 REVIEW 更…… | 可研究的參數 | 可能代價 |
|---|---|---|
| 保守、少變動 | `max_changes` ↓ | AI 即使發現新資訊，也較難修正原計畫 |
| 避免短期反覆買回 | `block_days` ↑ | 可能錯失快速恢復的買進機會 |
| 減少延後出場風險 | `max_delay_days` ↓ | 可能較早賣出後又遇反彈 |
| 容許 AI 更大幅加減碼 | `step_weight` ↑ | 資金配置更易觸及上限與整張限制 |
| 降低某候選的配資 | `less_multiplier` ↓ | 可能減少配置到真正的領漲股 |
| 強化某候選買進偏好 | `more_multiplier` ↑ | 可能集中持股、增加追高風險 |