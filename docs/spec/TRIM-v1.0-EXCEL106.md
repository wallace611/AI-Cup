# 減碼模組

> TRIM-v1.0-EXCEL106｜2026-10-17
>
> 減碼的目的，是在領先與趨勢逐步轉弱、但尚未交由賣出模組處理時降低曝險，並修正已知的單股權重過高。一般策略減碼採同一次弱化事件的累計 25%／50%／75% 目標，保留部分持股。
>
> 沿用 106 檔背景、既有四份 Excel 與續抱判斷；不新增 TEJ 欄位。輸出是減碼建議、目標股數、可推回該股數的權重及整批預檢，不直接送單或產生完整 D-Plan。參數仍待歷史回測。

[TOC]

## 1. 與買進、續抱及後續模組的分工

一般拉回先由續抱模組觀察。`HOLD`、`HOLD_GRACE` 不會只因漲多或未再次突破而開啟新的減碼事件。

減碼主要處理兩件事：

1. **一般弱化**：續抱觀察後仍為 `REVIEW_RISK`，核心資料完整，而且當日不是健康恢復日，按弱化嚴重度減持。
2. **個股權重修正**：官方權重已超過設定上限，獨立計算必要修正，不等待一般策略觀察期。

續抱已確認的 `hard_risk` 直接輸出 `REVIEW_SELL`，交給賣出模組；不以保留 25% 部位的減碼規則取代嚴重風險處理。這是交接標記，不代表已經賣出。

## 2. 確定使用的資料與欄位

### 2.1 原始 Excel 不增加

以下原始欄位先由既有買進／續抱因子程式計算。本模組讀取本日續抱結果，避免另算一套同名因子。

| 來源 | 確定使用的原始欄名 | 對應用途 |
|---|---|---|
| `調整股價(日)-除權息調整.xlsx` | `年月日`、`最高價(元)`、`最低價(元)`、`收盤價(元)` | 殘差動能、族群報酬、均線與 ATR |
| `未調整股價(日)-除權息調整.xlsx` | `年月日`、`收盤價(元)`、`成交值(千元)` | 原始收盤核對、族群熱度與法人強度分母；成交值乘 1,000 轉元 |
| `三大法人買賣超.xlsx` | `年月日`、`外資買賣超市值(百萬)`、`投信買賣超市值(百萬)` | 法人支持；兩金額均乘 1,000,000 轉元 |
| `月營收盈餘資料.xlsx` | `年月`、`營收發布日`、`單月營收(千元)`、`去年單月營收(千元)`、`近 3月累計營收(千元)`、`去年近 3月累計營收` | 營收支持，已包含於續抱分數 $K$ |

股票池及分群仍為 `buy_universe_106.csv` 的 `code, source_name, group_id, primary_group`。日期、發布版本、有效覆蓋與缺值處理沿用前兩模組。

### 2.2 本日續抱輸出

| `hold_signals.csv` 欄位 | 減碼用途 |
|---|---|
| `code, shares, official_close_price, tradable_weight, weight_cap` | 與本日官方帳本核對 |
| `status, ready, healthy, hard_risk, over_weight` | 進入條件與風險分流 |
| `hold_score` | 續抱分數 $K$ |
| `ma_distance_atr` | $(p-MA_{20})/ATR_{20}$，判斷跌破幅度 |
| `rm20` | 絕對殘差動能是否轉負 |
| `H_tilde` | 族群支持是否轉弱 |
| `F` | 法人支持是否轉弱 |

同時讀取 `hold_quality.json`，核對日期、帳戶、DataPack 檔案雜湊、續抱設定及上一個觀測交易日。不能把昨天的續抱結果配上今天的帳本。

### 2.3 官方 DataPack

| 原始欄位 | 確定用途 |
|---|---|
| `team_id, trade_date, as_of_date, missing` | 帳戶、預定交易日 $T$、結算日 $t$ 及資料資格 |
| `account.nav_tradable` | 前日可交易淨值 $N$，官方目標股數分母 |
| `account.cash` | 前日可交易現金 $C$，檢查賣出後現金比 |
| `account.cash_ratio_tradable` | 核對 $C/N$ |
| `account.holdings_count` | 核對實際可交易持股檔數 |
| `holdings[].code, shares` | 實際可交易股數 $q_i^0$ |
| `holdings[].receivable_shares` | 排除只有應收配股的紀錄 |
| `holdings[].close_price` | 前日原始收盤價 $P_i$，供數量及金額估算 |
| `holdings[].tradable_weight` | 核對 $q_i^0P_i/N$ |

`nav_tradable` 不替換成 `aum`；應收配息與應收配股不當成可動用資金或可賣股數。帳本為 `null` 時不視為空手。

所有實際持股都納入現金／淨值及檔數核對。若帳本出現 106 檔之外的持股，保留待核對紀錄，不將它們偷偷從組合資產中刪除，也不加入研究背景。

## 3. 減碼嚴重度 D

令 $clip(x,0,1)=\max(0,\min(1,x))$。以既有續抱分數及因子計算五項弱化程度：

$$
d_i^K=clip\left(\frac{0.05-K_i}{0.55},0,1\right),
$$

$$
d_i^P=clip\left(-\frac{p_{i,t}-MA_{i,20,t}}{2ATR_{i,20,t}},0,1\right),
\qquad d_i^M=clip\left(-\frac{RM_{i,20}}2,0,1\right),
$$

$$
d_i^H=clip(-\widetilde H_{g(i)},0,1),\qquad d_i^F=clip(-F_i,0,1).
$$

$$
\boxed{D_i=0.35d_i^K+0.25d_i^P+0.20d_i^M+0.10d_i^H+0.10d_i^F}.
$$

| 項目 | 比重 | 意義 |
|---|---:|---|
| 續抱分數惡化 | 35% | 綜合領先條件變弱 |
| 跌破趨勢均線 | 25% | 用 ATR 衡量價格破壞幅度 |
| 殘差動能轉負 | 20% | 個股扣除共同行情後落後 |
| 族群支持轉弱 | 10% | 輪動行情離開原族群 |
| 法人支持轉弱 | 10% | 法人支持下降 |

$D\in[0,1]$，代表本策略的弱化程度，不是下跌機率。計算 $D$ 本身不等於減碼；仍須通過進入條件。

## 4. 累計減碼等級

$$
level_i=\begin{cases}
1,&D_i<0.30\\
2,&0.30\le D_i<0.60\\
3,&D_i\ge0.60
\end{cases},\qquad
f_i=\begin{cases}0.25,&level=1\\0.50,&level=2\\0.75,&level=3.\end{cases}
$$

同一事件採歷來最大等級：

$$
level_{i,t}^{episode}=\max(level_{i,t-1}^{episode},level_{i,t}^{new}).
$$

首次一般減碼觸發時，以當日官方可交易股數建立 $q_i^{anchor}$。在同一事件中固定此基準；不是每天拿剩下的股數再乘減碼比例。

$$
q_i^{strategy}=\max\left(1000,\ q_i^{anchor}-1000\left\lfloor\frac{f_iq_i^{anchor}}{1000}\right\rfloor\right).
$$

$$
sell_i^{strategy}=\max(0,q_i^0-q_i^{strategy}).
$$

| 狀況 | 官方實際股數 | 事件目標保留 | 本次再減 |
|---|---:|---:|---:|
| 基準 100,000 股，累計減 25% | 100,000 | 75,000 | 25,000 |
| 上次已執行，同等級延續 | 75,000 | 75,000 | 0 |
| 升為累計減 50% | 75,000 | 50,000 | 25,000 |
| 上次根本未成交，升為 50% | 100,000 | 50,000 | 50,000 |
| 已剩 40,000，事件目標 50,000 | 40,000 | 不買回 | 0 |

每次以官方實際股數確認進度。昨天產生建議，不代表昨天已經成交。

## 5. 單股超權重的獨立修正

官方上限沿用續抱設定：2330 為 25%，其他個股 10%。本策略修正目標另留 0.5 個百分點緩衝：

$$
cap_i^{plan}=cap_i-0.005,
\qquad q_i^{cap}=1000\left\lfloor\frac{cap_i^{plan}N}{1000P_i}\right\rfloor.
$$

只有已知超上限時才啟用，並核對 `tradable_weight` 與 $q_i^0P_i/N$。此類修正不要求策略因子全部可用，但官方股數、價格、淨值及權重本身必須一致。若同時有一般策略減碼：

$$
q_i^{candidate}=\min(q_i^0,q_i^{strategy},q_i^{cap}).
$$

沒有對應觸發的項目不放入最小值。權重修正可以超過一般策略的累計 75%，但仍須保留至少一張；若無法保留一張並符合上限，交給整合層判斷。

超權重修正不需要等策略觀察三日，也不宣告當日已違規。官方因價格波動超限的五交易日寬限仍是另一套規則；本模組不自行猜測官方寬限的剩餘天數。

## 6. 整張限制與官方 target_weight

### 6.1 部分減碼的可行數量

正式可推導的部分減碼須滿足：

$$
q_i^0\bmod1000=0,\qquad
1000\le q_i^*\le q_i^0-1000,\qquad
sell_i=q_i^0-q_i^*\in\{1000,2000,\ldots\}.
$$

一張部位沒有可保留一張的部分減碼空間。小部位按指定比例向下取整後不足一張時，回報 `NO_LOT_REDUCTION`，不擅自放大成賣一張。

若官方可交易股數為 15,050，則「目標為整千股」與「委託差額為整千股」無法同時成立：

$$
(1000k-15050)\bmod1000\ne0.
$$

因此本版在需要減碼時標示 `ODD_LOT_REVIEW`，不自行假設保留 50 股就能通過官方公式。`receivable_shares` 不加進 $q_i^0$。

### 6.2 從目標股數反推權重

官方演算法為：

$$
q_i^*=1000\left\lfloor\frac{w_i^{plan}N}{1000P_i}\right\rfloor.
$$

固定目標股數後，合法權重區間為：

$$
\frac{q_i^*P_i}{N}\le w_i^{plan}<\frac{(q_i^*+1000)P_i}{N},\qquad 0<w_i^{plan}\le cap_i.
$$

程式取交集內部值，用 Decimal 計算，並驗證轉為可輸出的數值後仍推回同一個 $q_i^*$。不能先任意四捨五入權重，再假設委託股數不變。

這裡 $N$ 永遠是前日官方 `nav_tradable`；第 7 節的扣費後估算淨值不能替換這個分母。

## 7. 同一批減碼的資金與權重預檢

### 7.1 費稅後估算

所有候選一起計算，不逐檔重複使用同一份現金空間。以 $P_i$ 為前日原始收盤價：

$$
X=\sum_i sell_iP_i,
$$

$$
fee=ROUND\_HALF\_UP(0.001425X,0),\qquad tax^{est}=0.003X,
$$

$$
c^{est}=fee+tax^{est},\qquad C'=C+X-c^{est},\qquad N'=N-c^{est}.
$$

手續費依已核對官方答覆按日總額四捨五入至整數。交易稅的個別取整精度尚未完全明確，本版保留線性估算，不宣稱與平台逐元一致。日後若加上同日買進，整批費用須再由整合層合併計算。

### 7.2 整批條件

$$
0\le\frac{C'}{N'}\le0.25,\qquad
\frac{q_i'P_i}{N'}\le cap_i\quad\text{對全部實際持股},\qquad
20\le\#\{i:q_i'>0\}\le30.
$$

此處用 Decimal 比值嚴格檢查上限，不把來源核對的精度容差當成可超限額度。未減碼的持股也要重算，因為扣費使 NAV 下降，其權重可能升高。

純減碼保留每檔至少一張，持股檔數通常不變；因此它不能修復原本少於 20 檔或超過 30 檔的組合。

若現金不足以容納整批賣出，保留候選數量供審核，輸出 `NEEDS_REALLOCATION`，交由同日買進／換股配對。程式不暗中只執行部分候選，也不把無法執行的風險減碼改稱正常續抱。

以線性費稅率 $f=0.004425$ 看現金限制：

$$
X\lesssim\frac{0.25N-C}{1-0.75f}.
$$

這解釋現金已達 25% 時，正數的純減碼一般沒有獨立可行空間。

### 7.3 預檢的界線

預檢使用前日價格估算；實際依交易日成交與平台結算。`plan_ready` 需要該股為有效候選、整批數值預檢通過，且沒有其他未解的持股處置。它仍不代表已可直接提交。

本版沒有輸入 ETF 持股，因此 Active Share 明列 `NOT_EVALUATED`，`integration_required` 持續為 `true`。`action_coordination_required` 則另外指出目前是否還有數量、資金或其他持股處置需要協調。正式整合仍需處理所有持股的唯一動作、推論引用、公司行動及其他組合限制。

## 8. 狀態、成交確認與恢復

`next_trim_state.json` 保存本系統自己的狀態：

| 欄位 | 用途 |
|---|---|
| `version, team_id, usable, as_of_date` | 格式、帳戶、可用性及上一個已評估交易日 |
| `positions[code].episode_active` | 是否處於同次策略減碼事件 |
| `anchor_shares` | 事件最初官方股數 |
| `cumulative_level` | 該事件歷來最高減碼等級 |
| `recovery_streak` | 連續健康日數 |
| `last_actual_shares` | 前次官方實際股數，不能用建議股數替代 |
| `reconcile_required` | 事件內出現無法直接套用舊基準的股數增加 |
| `last_status` | 前次輸出狀態 |

狀態規則：

- 同一事件的等級只升不降；改善一天不自動買回已減的部位。
- 連續 2 日續抱判斷健康且沒有超權重，才關閉事件；中性或資料不足不清除事件。
- 若實際股數比前次增加，先轉交 `REVIEW_POSITION_CHANGE`，不自行提高基準來稀釋已減比例。公司行動或其他模組加碼須先核對；健康確認後才可結束舊事件。
- 狀態必須與同一帳戶、格式版本及上一個觀測交易日相符。同日／未來狀態拒收；斷檔不重設基準，不開啟新的普通減碼，已知超權重仍可獨立提出修正。
- 重跑本日仍使用原本的前日狀態；輸入不被修改，同樣輸入會得到同樣的數量與狀態。
- 帳本未知時輸出 `usable:false`，不以空部位覆寫最後有效紀錄。

首次部署可不帶狀態，以當時實際股數開始；之後務必持續保存。每天省略狀態會失去累計基準，不符合本策略的運作方式。

## 9. 可調設定

`trim_module_config.json` 的嚴重度比重：

```json
{"score": 0.35, "trend": 0.25, "momentum": 0.20, "sector": 0.10, "flow": 0.10}
```

每項非負且合計 1。常用參數：

| 設定 | 初值 | 用途 |
|---|---:|---|
| `hold_score_reference`、`hold_score_scale` | 0.05、0.55 | 續抱分數弱化尺度 |
| `trend_break_scale_atr`、`momentum_scale` | 2、2 | 趨勢與殘差動能弱化尺度 |
| `severity_thresholds` | 0.30、0.60 | 等級分界 |
| `cumulative_fractions` | 0.25、0.50、0.75 | 事件累計減碼目標 |
| `recovery_days` | 2 | 關閉事件的健康確認日數 |
| `lot_size`、`min_retained_lots` | 1000、1 | 官方整張單位、至少保留張數 |
| `cap_buffer` | 0.005 | 超權重修正的策略緩衝 |
| `commission_rate`、`tax_rate` | 0.001425、0.003 | 已核對費率；非任意最佳化權重 |
| `cash_cap`、`min_holdings`、`max_holdings` | 0.25、20、30 | 本地競賽文件的組合限制 |
| `weight_tolerance`、`money_tolerance` | 0.00001、2 元 | 比率與帳本核對精度 |

官方限制與股數單位不能當作任意放寬的策略參數。調整比重或分級後須重算、保留設定版本，再以未參與調參的期間評估。

## 10. 執行流程與輸出

先執行本日續抱模組，再執行減碼；兩者必須使用相同 DataPack 與日期：

```powershell
python hold_signals.py --data-dir "C:\資料" --datapack "C:\官方資料包.json" --as-of 2026-10-16 --trade-date 2026-10-19 --output-dir "C:\結果\20261019\hold"
python trim_signals.py --hold-dir "C:\結果\20261019\hold" --datapack "C:\官方資料包.json" --as-of 2026-10-16 --trade-date 2026-10-19 --output-dir "C:\結果\20261019\trim"
```

從下一評估日起，續抱加上前日 `next_hold_state.json`，減碼加上自己的前日狀態：

```powershell
python trim_signals.py --hold-dir "C:\結果\20261020\hold" --datapack "C:\官方資料包.json" --as-of 2026-10-19 --trade-date 2026-10-20 --state "C:\結果\20261019\trim\next_trim_state.json" --output-dir "C:\結果\20261020\trim"
```

日期僅示範，請依實際交易日更換。兩份狀態分別保存，不可互換。

| 輸出 | 內容 |
|---|---|
| `trim_signals.csv` | 各實際持股的嚴重度、減碼原因、累計等級、候選保留／賣出股數、權重編碼及預檢狀態 |
| `next_trim_state.json` | 下次使用的策略事件紀錄；不代表建議已成交 |
| `trim_quality.json` | 帳本與續抱來源核對、設定快照、整批費稅／現金／權重／檔數及待整合項目 |

主要程式輸出欄位：

| 欄位 | 意義 |
|---|---|
| `severity, desired_level` | 本次一般減碼觸發時計算的 $D$ 與等級；未觸發可留白 |
| `anchor_shares, cumulative_level` | 同一事件基準與歷來最高累計等級 |
| `strategic_target_shares` | 一般策略事件的目標保留量，可能已高於實際庫存；不代表應買回 |
| `cap_target_shares` | 已知超權重的修正目標 |
| `proposed_target_shares, proposed_sell_shares` | 本次有效候選保留量與減持量；非候選不產生交易 |
| `target_weight` | 通過官方 floor 驗算的權重編碼 |
| `candidate, plan_ready, basket_status` | 個股候選、內部可接手程度及整批數值預檢 |
| `status, reason, reconcile_required` | 判斷與待核對原因 |

`TRIM_CANDIDATE` 表示有有效部分減碼建議；`TARGET_REACHED` 表示官方數量已到事件目標；`NO_TRIM` 不開啟新減碼。`REVIEW_SELL`、`ODD_LOT_REVIEW`、`REVIEW_SMALL_POSITION`、`REVIEW_POSITION_CHANGE`、`REVIEW_WEIGHT_ENCODING`、`REVIEW_UNIVERSE` 與 `UNKNOWN` 都是明確交接，不能當成已執行的減持。

沒有觸發的持股不產生零股數交易委託；資料未知、整張限制、現金不足或嚴重風險，都保留明確交接原因。

本次沒有實際 DataPack 與完整歷史，因此交付為可執行的模組與數學規格，尚無真實減碼結論。程式數值測試不等於績效回測。

## 11. 依據

官方 floor 公式及整張限制依本地《D-Plan 撰寫指南 v4.3》第 ⑥ 節與 Schema；帳本依《DataPack 規格書 v4.3》；現金、個股上限、檔數及費率依 10/05 競賽辦法；每日手續費取整依保存的 2026-10-12 官方答覆。其他帳務精度仍以平台為準。

分級與事件基準的目的，是在控制曝險時避免反覆交易；交易實作取捨可參考 [AQR：Craftsmanship Alpha](https://www.aqr.com/insights/research/journal-article/craftsmanship-alpha-an-application-to-style-investing)。本篇的嚴重度權重、分界與 25%／50%／75% 累計減碼比例是本策略研究設定，不是該研究已驗證的台股最佳參數。
