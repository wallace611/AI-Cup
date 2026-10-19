# 換股模組

> SWAP-v1.0-EXCEL106｜2026-10-17
>
> 將資金由失去領先的標的轉向新領漲候選，同時完成必要替補與組合資金配置。研究範圍固定 106 檔，沿用四份 Excel 與既有因子，不新增 TEJ 下載欄位。
>
> 本模組輸出內部換股計畫，不送單、不自動上傳 D-Plan。下列門檻是可調整的研究起點，尚未證明為最佳參數。

[TOC]

## 1. 兩類換股與執行順序

| 類別 | 目的 | 是否要求新股明顯勝過原股 |
|---|---|---|
| **必要替補／資金配置** | 承接已確認的賣出、減碼，補足持股檔數並配置現金 | 不要求勝過已應退出的原股；新股仍須通過日常買進條件 |
| **機會換股** | 原股尚可持有，但新領漲候選具有持續、足夠的相對優勢 | 要求同一分數的百分位差、連續確認、持股觀察期及成本上限 |

順序固定為：

1. 保留賣出模組的 `SELL_ALL` 與其餘合法 `TRIM`。
2. 排除待出清、同日已賣／減碼及冷卻期內標的，準備買進池。
3. 優先用新標的補至至少 20 檔，再按買進偏好配置資金。
4. 必要計畫可行且沒有未處理風險／資料問題後，最多加入 **1 組**機會換股，整批重新計算。
5. 機會換股必須同時有可執行的換出與換入候選；若整批不可行，放棄這組機會換股，保留原必要計畫。

沒有足夠買進候選時，不降低突破條件，不把 `INITIAL_BUILD` 自動當日常買進，也不取消原先必要的風險退出。結果會保留候選並標示仍需處理。

## 2. 確定使用的資料與實際欄位

### 2.1 原始 Excel：沿用四份

| 檔案 | 確定使用的原始欄位 | 單位與用途 |
|---|---|---|
| `調整股價(日)-除權息調整.xlsx` | A `年月日`、C `最高價(元)`、D `最低價(元)`、E `收盤價(元)` | 調整後價量趨勢、ATR、殘差動能；已調整價格不再二次還原 |
| `未調整股價(日)-除權息調整.xlsx` | A `年月日`、E `收盤價(元)`、G `成交值(千元)` | 交易參考價、成交熱度、買進與機會賣出的流動性限制；成交值乘 1,000 轉元 |
| `三大法人買賣超.xlsx` | A `年月日`、C `外資買賣超市值(百萬)`、G `投信買賣超市值(百萬)` | 法人強度、持續性及族群支持；金額乘 1,000,000 轉元 |
| `月營收盈餘資料.xlsx` | A `年月`、B `營收發布日`、C `單月營收(千元)`、D `去年單月營收(千元)`、Y `近 3月累計營收(千元)`、Z `去年近 3月累計營收` | 沿用營收成長支持 $G$，僅使用交易日前已發布版本 |

以上先由共同因子程式計算。換股程式直接讀取下列輸出，不另下載第二套欄位。

### 2.2 本日模組輸出

| 來源 | 確定讀取的欄位 | 用途 |
|---|---|---|
| `signals.csv` | `code, group_id, S, eligible` | 同一截面的新舊分數與百分位 |
| 同檔 | `candidate, group_ok, leader_ok, entry_ok` | 只接受日常買進條件成立的新建倉／加碼 |
| 同檔 | `buy_preference` | 已含分數與波動調整的買進分配偏好 |
| 同檔 | `raw_close_asof, amount_twd_asof` | 前日未調整收盤及該日成交金額，作數量、成本、流動性估算 |
| 同檔 | `as_of, trade_date, mode, config_version` | 日期、模式與設定核對 |
| `hold_signals.csv` | `code, shares, official_close_price, tradable_weight, status, ready, hard_risk` | 機會換出資格、實際庫存及官方價格核對 |
| 同檔 | `healthy, over_weight, hold_score, ma_distance_atr, rm20, H_tilde, F` | 上游減碼／賣出來源驗證所需共同資料，沿用原模組的完整輸入 |
| `trim_signals.csv`、`next_trim_state.json` | 既有減碼候選、目標股數、權重、實際股數與事件狀態 | 核對賣出模組保留的減碼候選；不在換股另算一套減碼 |
| `sell_signals.csv`、`next_sell_state.json` | `code, shares, candidate, status, pending_exit, proposed_target_shares, proposed_sell_shares, target_weight`，狀態中的 `pending_exit, last_actual_shares` | 保留待出清意圖，檢查是否已有合法全數賣出候選 |
| `combined_sell_plan.csv` | `code, action, proposed_target_shares, proposed_sell_shares` | 同日去重後的必要賣出／減碼 |
| 四模組品質檔 | 日期、設定快照／雜湊、來源／庫存雜湊、未處理項目及前一觀測日期 | 拒絕混用帳戶、日期、設定、Excel 快照或庫存版本 |

`buy_preference` 已由買進模組使用近 20 日波動計算，因此不新增波動下載欄位。`amount_twd_asof` 是 **$t$ 日成交值**，不是 20 日平均成交值，也不是資金淨流入。

### 2.3 官方帳本與本模組狀態

| 來源欄位 | 用途 |
|---|---|
| DataPack `team_id, trade_date, as_of_date, missing` | 帳戶、決策日 $T$、前日結算 $t$ 與缺失狀態 |
| `account.nav_tradable, cash, cash_ratio_tradable, holdings_count` | 整批資金、淨值、現金與持股檔數 |
| `holdings[].code, shares, receivable_shares, close_price, tradable_weight` | 可交易庫存與原始收盤；應收配股不當成可賣股數 |
| `buy_universe_106.csv` 的 `code, source_name, group_id, primary_group` | 固定研究池及唯一主要族群，不重複歸類曝險 |
| `next_swap_state.json` 的 `last_actual_shares, held_observations, exit_age, pairs` | 持股觀察日數、實際歸零後冷卻及新舊配對的連續確認 |

現有持股以官方 `close_price` 計算，並核對 BUY 的未調整收盤。新標的尚未出現在帳本時，使用同日 TEJ 未調整收盤作參考，仍待正式交易資料核對。這些參考價不是未來成交均價。

## 3. 同一尺度比較新舊標的

共同買進總分沿用：

$$
L_i=0.35M_i+0.25T_i+0.25F_i+0.15G_i-0.10O_i^{rank},\qquad
S_i=0.40\widetilde H_{g(i)}+0.60L_i.
$$

其中 $\widetilde H$ 是族群輪動、$M$ 是殘差動能、$T$ 是趨勢品質、$F$ 是法人支持、$G$ 是營收支持；定義及可調比重完全沿用《買進模組》。

在 **本日全部 `eligible=true` 的股票**中排名：

$$
Q_i=\frac{rank_{ascending}(S_i)-1}{n-1},\qquad
\Delta Q_{i\to j}=Q_j-Q_i.
$$

同分使用平均名次；有效數 $n\le1$ 時設 $Q=0.5$，無法產生足夠的換股優勢。

**比較的是同一本日 BUY 的 $S_i,S_j$。** HOLD 的 $K$ 僅用於其原有風險判斷，不計算 $S_j-K_i$。BUY 與 HOLD 即使使用相近原始因子，也沒有相同的分數尺度。

## 4. 可換入集合

日常買進候選維持：

$$
BuyCandidate_j=Ready_j\land GroupOK_j\land LeaderOK_j\land EntryOK_j.
$$

不放寬原本的族群熱度、領先排名、正殘差動能、均線、突破及追價限制。可配置集合再排除：

$$
\mathcal E=\{j:BuyCandidate_j=1,\ j\notin\mathcal S,\ pending\_exit_j=0,
\ exit\_age_j\text{未知或}\ge5\}.
$$

$\mathcal S$ 是同日已選為賣出或減碼的股票。換入可為新股或既有強股加碼，但為補足持股檔數時，只能優先用目前沒有可交易持股的新股。

冷卻從 **官方可交易庫存由正數變成零** 才開始；提出賣出建議、未成交或部分成交都不開始計時。退出當日 `exit_age=0`，之後每個連續已知觀測日加 1，達 5 才可再買。未曾觀測到實際退出的空手標的，沒有虛構冷卻期。

## 5. 機會換股的完整條件

### 5.1 原股資格

原持股 $i$ 必須同時滿足：

$$
q_i^0>0,\quad q_i^0\bmod1000=0,\quad held\_observations_i\ge5,
$$

$$
HoldReady_i=1,\quad HardRisk_i=0,\quad
HoldStatus_i\in\{HOLD,HOLD\_GRACE,REVIEW\_RISK\}.
$$

另要求本日共同 $S_i$ 完整、原股本身不是買進候選，且不在同日必要賣出／減碼集合。仍為領漲買進候選的原股，不拿來當普通換股資金來源。

`held_observations` 表示本系統**連續觀測到官方持股**的天數，不是假設的實際買入天數。首次看到既有持股只記 1 日；資料斷檔後重新累積。沒有成本與歷史帳本時，不推測買入日或持股成本。

### 5.2 新股優勢、成本與換手限制

對未持有且位於 $\mathcal E$ 的新股 $j$：

$$
\boxed{\Delta Q_{i\to j}\ge0.25}.
$$

用等額換股的估計成本率設獨立上限：

$$
\kappa_{swap}=2c_{fee}+c_{tax}+2s_{buffer}\le0.01.
$$

預設 $c_{fee}=0.001425,c_{tax}=0.003,s_{buffer}=0.001$，因此：

$$
\kappa_{swap}=0.00785=0.785\%.
$$

這是換手成本篩選，不是「分數差可以賺回成本」的證明。$\Delta Q$ 沒有報酬率單位，不能直接扣費率或稱為預期報酬。滑價緩衝只用於機會換股成本門檻，沒有當成已知實際成交價或在帳本估算重複扣除。

還要求：

$$
q_i^0P_i/N\le0.10,\qquad q_i^0P_i\le0.05A_{i,t}.
$$

即單日最多一組機會換股，原股權重不超過 10%，且機會賣出額不超過前日成交值 5%。必要風險退出不因這個研究用流動性門檻而被取消。

符合全部條件的**同一對** $i\to j$ 必須連續 2 個已知、相鄰觀測日成立。條件中斷或換成另一個候選，就重新計數；資料斷檔不承接先前確認。

多組同時確認時，依百分位差由大到小、新股 $S$ 由高到低、股票代碼排序，逐組嘗試整批配置。取第一組可行者；其餘不執行。

## 6. 必要替補與買進比例

先把當日官方庫存 $q_i^0$ 套用必要的 SELL_ALL／TRIM 目標，形成 $q_i^{base}$。對機會換股，再把被選中的原股設為零，並要求對應新股至少完成最低新建倉量。

### 6.1 最低新建倉

預設最低新建倉為前日可交易 NAV 的 1%，按整張向上取整：

$$
q_j^{min}=1000\max\left(1,\left\lceil\frac{0.01N}{1000P_j}\right\rceil\right).
$$

依買進偏好由高到低，先為持股檔數不足選入新股，直到至少 20 檔；每筆仍要通過資金、個股、族群、流動性與最多 30 檔的限制。無法買到最低量的股票跳過，繼續找其他合格候選。

機會換股若無法買入指定的新股，整組放棄；不留下只有賣出、沒有換入的機會交易。

### 6.2 沿用波動調整偏好

買進模組已計算：

$$
a_j=\frac{\exp(2(S_j-S_{max}))}{\max(\sigma_{j,20},\sigma_{floor})},\qquad
b_j^{pref}=a_j/\sum_{k\in\mathcal B}a_k.
$$

本模組使用 `buy_preference`，不重新估計另一個波動模型。剔除不可買標的後，剩餘偏好仍保持原相對大小。

補足檔數後，設本次已配置買進金額 $v_j^{buy}$。每一步優先分配給：

$$
j^*=\arg\min_{j\in\mathcal E_{feasible}}\frac{v_j^{buy}}{b_j^{pref}}.
$$

已持有或已開倉者每次加 1,000 股；尚未開倉者先買最低新建倉量。每一步重算整批成本與全部部位限制，再決定是否接受。無法再加碼的股票從後續配置移除。

停止條件為：估算現金比已達 15% 或以下、沒有可再配置的標的，或達計算步數上限。15% 是配置目標，**不是必須精確命中的硬限制**；整張可能小幅跨過它，但必須保有至少 2% 的策略現金緩衝。步數上限觸發時標為待處理，不放行最終計畫。

這是可重現的整張配置法，不宣稱找到全域最優組合。最低建倉、限制及候選數不足時，實際比例不會與 `buy_preference` 完全相等。

## 7. 整張、個股、族群與流動性

### 個股與新買進規模

預設本模組買進後目標市值以原 NAV 計不超過 8%，並受官方上限減 0.5 個百分點的緩衝限制：

$$
q_j^*P_j\le\min(0.08,cap_j-0.005)N.
$$

官方結算預檢則使用扣費後的 $N'$：台積電不超過 25%、其餘不超過 10%。8% 是本版新配置的研究限制，不是官方要求。

### 族群集中

$$
\boxed{\sum_{i:g(i)=g}q_i^*P_i/N'\le0.30\quad\forall g}.
$$

30% 是研究用的主要族群上限，不是競賽條款。全部剩餘持股都要計算；既有持股原本已超過時，單靠買入其他股票不會解除超限，結果標示 `REVIEW_RISK`，等待追加減碼／資金管理處理。

每檔只用名單中的一個 `group_id` 計算，避免同股重複列在多個供應鏈環節。這不等於各族群風險獨立，也沒有宣稱能消除整個 AI／半導體主題的共同下跌風險。

### 買進流動性

$$
(q_j^*-q_j^0)_+P_j\le0.05A_{j,t}.
$$

這是相對前日成交額的參與率限制。它不能保證未來有相同成交量，也不是實際市場衝擊模型。

所有本日變動股數均為 1,000 股倍數；未交易的既有零股可原樣留存。待全數退出的零股衝突維持上游待處理，不轉成新的合法出清。

## 8. 同一批買賣的費稅與現金

令 $P_i$ 為前日原始收盤參考價：

$$
B=\sum_i(q_i^*-q_i^0)_+P_i,\qquad
X=\sum_i(q_i^0-q_i^*)_+P_i.
$$

$$
fee=ROUND\_HALF\_UP\bigl(0.001425(B+X),0\bigr),\quad
tax^{est}=0.003X.
$$

$$
\boxed{C'=C+X-B-fee-tax^{est},\qquad N'=N-fee-tax^{est}}.
$$

手續費對同日買賣總金額計算一次，交易稅只估算賣方。能使用同日賣出款支應買進，但要把全部交易放在同一份預算，不能每個配對各用一次原現金。

股票通常賣方證交稅率可參考[證交所投資指南](https://www.twse.com.tw/zh/about/company/guide.html)；本程式仍沿用已核對競賽費率及取整規則，不把實際券商折扣當競賽參數。交易稅金額精度仍標示估算。

最終數量預檢：

$$
0.02\le C'/N'\le0.25,\qquad20\le\#\{i:q_i^*>0\}\le30,
$$

$$
q_i^*P_i/N'\le cap_i,\qquad
\sum_{i:g(i)=g}q_i^*P_i/N'\le0.30.
$$

2% 是策略安全緩衝；官方現金下限本身為零。比值採 Decimal 嚴格檢查，資料核對容差不當作放寬額度。扣費縮小 NAV 時，未交易股票也可能因此超權重。

若必需替補仍不足 20 檔，標 `NEEDS_REPLACEMENT`；現金高於 25%，標 `NEEDS_REALLOCATION`；其餘策略／權重風險標 `REVIEW_RISK`。保留候選與全部原因，不把不可行計畫標成可執行。

## 9. 正式目標權重與淨曝險

每個變動股數只輸出一個最終目標，沒有同股買進與賣出兩列。

$$
q_i^*=1000\left\lfloor\frac{w_i^{encoded}N}{1000P_i}\right\rfloor.
$$

對正數整張目標，在下列區間內編碼權重，並驗回原目標股數：

$$
w_i^{encoded}\in[q_i^*P_i/N,(q_i^*+1000)P_i/N)\cap[0,cap_i].
$$

全數出清使用 $w_i^{encoded}=0$。編碼用前日 NAV $N$；實際組合風險預檢另用估算扣費後 $N'$，兩者用途不同。

淨曝險參考值依指南的 2% 範圍：

$$
z=(B-X)/N,\qquad
intent=\begin{cases}
hold,&|z|\le0.02,\\
increase,&z>0.02,\\
reduce,&z<-0.02.
\end{cases}
$$

因此換股不一定宣告 `hold`。輸出只提供參考，沒有代寫正式 D-Plan 的現金區間與推論引用。

`funding_for` 需正式決策 ID、同日 BUY/ADD 以及拿掉調度賣出後的實際資金缺口檢查，本模組不自動貼上該標記。Active Share 未輸入指定 ETF 持股，明列 `NOT_EVALUATED`；`integration_required` 保持 `true`。

## 10. 跨日狀態與來源一致性

`next_swap_state.json`：

| 欄位 | 意義 |
|---|---|
| `version, team_id, as_of_date, usable` | 模組版本、帳戶、已評估結算日及可用性 |
| `config_fingerprint` | 五模組設定與 106 檔名單的合併雜湊 |
| `positions[code].last_actual_shares` | 上一次官方可交易庫存 |
| `held_observations` | 連續觀測到正持股的日數 |
| `exit_age` | 實際由正股數歸零後的已知冷卻日數；未觀測退出時為 null |
| `pairs[old>new]` | 本日仍符合條件的同一對機會換股之連續確認數 |

首次可以省略狀態；之後保存完整 106 檔紀錄。重跑同一天使用同一份前日狀態，不能將本日新狀態回餵本日。

同日／未來狀態、錯帳戶、缺列 106 檔、設定雜湊不同或 `usable:false` 會拒收。設定調整後應由歷史重新產生狀態，避免舊門檻與新門檻混用。

當前帳本未知時輸出不可用狀態，保留最後已知觀測，不建立虛構退出／新建倉。首日無已結算日期的真實空帳戶也不能證明先前持股已賣出。本版遇真實首日空手時明列 `INITIAL_BUILD_REQUIRED`，不把初始建倉當換股。

本套件更新共同 Excel 讀取器，對**實際讀入的同一份位元資料**保存 SHA-256；BUY 與 HOLD 必須使用相同 Excel 快照，再連同 HOLD／TRIM／SELL 的 DataPack 及設定雜湊一起核對。請用本套件重新產生上游結果；舊結果缺 Excel 雜湊會拒收。這是來源一致性檢查，不等於匯出資料已具備歷史公告版本的完整追溯性。

## 11. 可調設定

`swap_module_config.json`：

```json
{
  "version": "SWAP-v1.0-EXCEL106",
  "sell_config": "sell_module_config.json",
  "parameters": {
    "target_cash_ratio": 0.15,
    "cash_safety_ratio": 0.02,
    "max_buy_target_weight": 0.08,
    "min_new_position_weight": 0.01,
    "stock_cap_buffer": 0.005,
    "group_cap": 0.30,
    "max_amount_participation": 0.05,
    "rank_gap_min": 0.25,
    "max_pair_cost_rate": 0.01,
    "slippage_buffer_each_side": 0.001,
    "pair_confirm_days": 2,
    "min_observed_holding_days": 5,
    "reentry_cooldown_days": 5,
    "max_opportunity_pairs": 1,
    "max_opportunity_sell_weight": 0.10,
    "max_allocation_steps": 200000
  }
}
```

本版 `max_opportunity_pairs` 固定接受 1。其餘研究門檻可依驗證調整；官方整張、檔數、現金及個股限制不任意放寬。共同分數比重仍在 `buy_module_config.json`，減碼嚴重度在 `trim_module_config.json`，避免同名分數分裂成不同版本。

## 12. 執行與輸出

同日依序產生 BUY → HOLD → TRIM → SELL → SWAP，完整命令見《換股模組使用說明》。換股呼叫：

```powershell
python swap_signals.py --buy-dir "C:\結果\20261019\buy" --hold-dir "C:\結果\20261019\hold" --trim-dir "C:\結果\20261019\trim" --sell-dir "C:\結果\20261019\sell" --datapack "C:\官方資料包.json" --as-of 2026-10-16 --trade-date 2026-10-19 --output-dir "C:\結果\20261019\swap"
```

下一個評估日加上本模組自己的前日狀態：

```powershell
--state "C:\結果\前日\swap\next_swap_state.json"
```

日期僅示例，需換成實際交易日及對應 DataPack。

| 輸出 | 內容 |
|---|---|
| `swap_plan.csv` | 同股去重的最終 BUY／ADD／TRIM／SELL_ALL 候選與目標、數量、權重、來源與整批判斷 |
| `swap_pairs.csv` | 本日符合優勢條件的機會配對、百分位差、連續確認、成本率、是否選入與原因 |
| `next_swap_state.json` | 下次使用的官方持股觀測、冷卻與配對確認 |
| `swap_quality.json` | 所有設定／來源核對、整批費稅／資金／檔數／風險、配置結果及未處理項目 |

`swap_plan.csv` 的 `origin` 區分 `RISK_EXIT`、`RISK_TRIM`、`OPPORTUNITY_OUT`、`OPPORTUNITY_IN`、`REPLACEMENT_OR_CASH_ALLOCATION`。新股與加碼可合併承接多筆必要賣出款，不強行假裝每筆都是等金額的一對一換股。

`candidate` 概念已在上游完成；本檔每列是待整合候選。`plan_ready=true` 表示本模組的整批數量／資金／風險檢查通過且沒有未處理項目，**不表示 Active Share 或完整正式 D-Plan 已完成**。

## 13. 驗證與目前界線

35 項換股數學、狀態與流程測試已通過，包含必要替補、沒有候選、同股不得賣後買回、機會換股確認、冷卻與觀察期、整批買賣費稅、2% 淨曝險界線、整張權重驗回、族群上限、庫存未知與來源快照衝突。

共同讀取器新增 Excel 快照雜湊後，前四模組的 141 項測試也全部通過。另已跑完四份 Excel → BUY → HOLD → TRIM → SELL → SWAP 全流程：模擬資料中 4 檔需退出，缺少足夠可買入候選且仍有族群集中問題時，正確保留風險退出並標記不可直接放行。

這些驗證確認公式與程式行為，不代表完成真實歷史績效回測。目前沒有實際官方帳本與完整歷史，因此沒有對真實持股發出換股結論。
