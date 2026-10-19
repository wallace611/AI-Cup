# 賣出模組

> SELL-v1.0-EXCEL106｜2026-10-17
>
> 賣出表示退出某檔股票的全部可交易持股。一般弱化先由續抱與減碼處理；本模組在硬風險、持續嚴重弱化，或最高級減碼完成後仍未恢復領先時，建立出清意圖。
>
> 研究背景維持 106 檔，沿用四份 Excel、共同因子與減碼嚴重度。輸出出清候選、與其餘減碼合併的單一計畫及資金預檢，不直接送單。參數是待回測的起始設定。

[TOC]

## 1. 賣出與其他模組的分工

| 模組 | 本次任務 |
|---|---|
| 買進 | 找到值得投入資金的新建倉／加碼候選 |
| 續抱 | 趨勢仍可保留，或仍在有限觀察期內 |
| 減碼 | 降低仍保留部分持股的曝險 |
| **賣出** | 原標的已符合退出條件，目標可交易股數為零 |
| 換股 | 後續以其他候選承接資金、檔數與曝險 |

本模組不因持股漲多、未再次突破，或只是需要騰出資金就判定原股應出清。為其他買進籌資的選擇留給換股／資金整合，避免與訊號驅動的退出混淆。

同一檔同日若同時出現賣出與減碼，出清意圖優先；不能同時輸出 `TRIM` 與 `SELL_ALL`。出清尚在等待資料或整張問題時，也不把它悄悄降回普通減碼或健康續抱。

## 2. 確定使用的資料與實際欄位

### 2.1 原始資料沿用四份 Excel

| 來源 | 已使用的原始欄名 | 本模組對應用途 |
|---|---|---|
| `調整股價(日)-除權息調整.xlsx` | `年月日`、`最高價(元)`、`最低價(元)`、`收盤價(元)` | 均線、ATR、近高回落、族群與殘差報酬 |
| `未調整股價(日)-除權息調整.xlsx` | `年月日`、`收盤價(元)`、`成交值(千元)` | 原始收盤核對、成交熱度；成交值乘 1,000 轉元 |
| `三大法人買賣超.xlsx` | `年月日`、`外資買賣超市值(百萬)`、`投信買賣超市值(百萬)` | 法人強度與持續性；金額乘 1,000,000 轉元 |
| `月營收盈餘資料.xlsx` | `年月`、`營收發布日`、`單月營收(千元)`、`去年單月營收(千元)`、`近 3月累計營收(千元)`、`去年近 3月累計營收` | 營收支持，已含於續抱分數 $K$ |

這些資料先由既有因子與續抱程式計算。賣出程式讀取本日續抱／減碼輸出，不另建立第二套同名因子，也沒有新增 TEJ 下載欄位。

### 2.2 本日續抱與減碼結果

| 來源與欄位 | 用途 |
|---|---|
| `hold_signals.csv` 的 `code, shares, official_close_price, tradable_weight` | 與官方帳本核對 |
| 同檔 `status, ready, healthy, hard_risk, over_weight` | 觀察結果、普通退出資格與硬風險 |
| 同檔 `hold_score, ma_distance_atr, rm20, H_tilde, F` | 既有弱化嚴重度及領先失效 |
| `trim_signals.csv` 的 `code, shares, official_close_price, status` | 與本日官方庫存及價格對帳 |
| 同檔 `candidate, proposed_target_shares, proposed_sell_shares, target_weight` | 保留未被出清覆蓋的減碼建議，並驗回整張目標股數 |
| 同檔 `episode_active, anchor_shares, cumulative_level` | 與本日減碼狀態交叉核對 |
| `next_trim_state.json` 的 `episode_active, anchor_shares, cumulative_level, last_actual_shares, reconcile_required` | 確認最高級減碼的整張目標是否已由實際庫存到位，且沒有未完成對帳 |
| `hold_quality.json`、`trim_quality.json` | 核對日期、帳戶、設定及來源雜湊 |

同日輸出仍須使用同一份官方 DataPack。不能只因日期相同，就混用不同帳戶或不同下載版本的庫存。

### 2.3 官方 DataPack

| 原始欄位 | 用途 |
|---|---|
| `team_id, trade_date, as_of_date, missing` | 帳戶、交易日 $T$、已結算日期 $t$ 與資料資格 |
| `account.nav_tradable, cash, cash_ratio_tradable, holdings_count` | 估算賣出後的資金與組合狀態 |
| `holdings[].code, shares` | 真正可賣的庫存 $q_i^0$ |
| `holdings[].receivable_shares` | 識別只有應收配股的紀錄，不加入可賣量 |
| `holdings[].close_price, tradable_weight` | 官方前日原始收盤價與權重核對 |

`nav_tradable` 不使用 `aum` 替代。`holdings=null` 是未知，不是已出清。完整且日期正確的官方帳本，才可用股票缺列或 `shares=0` 確認可交易部位已歸零。

## 3. 沿用減碼嚴重度 D

本模組不新增另一套高度重複的退出評分。令 $clip(x,0,1)=\max(0,\min(1,x))$：

$$
D_i=0.35clip\left(\frac{0.05-K_i}{0.55},0,1\right)
+0.25clip\left(-\frac{p_{i,t}-MA_{i,20,t}}{2ATR_{i,20,t}},0,1\right)
+0.20clip\left(-\frac{RM_{i,20}}2,0,1\right)
+0.10clip(-\widetilde H_{g(i)},0,1)+0.10clip(-F_i,0,1).
$$

$K$、$RM_{20}$、$\widetilde H$、$F$ 的定義沿用前兩模組；此處的比重與尺度直接讀取 `trim_module_config.json`。

若調整 $D$ 的比重，減碼與賣出使用同一新版分數，必須重新產生本日減碼結果。若只想改出清敏感度，調整 `sell_module_config.json` 的門檻與確認天數即可。

## 4. 三條出清觸發路徑

### 4.1 硬風險：立即建立出清意圖

沿用續抱的 `hard_risk`：

$$
HardRisk_i=\mathbf1[p_{i,t}<MA_{i,20,t}-2ATR_{i,20,t}
\ \lor\ (Peak_{i,20,t}-p_{i,t}\ge3ATR_{i,20,t}\land p_{i,t}<MA_{i,20,t})].
$$

硬風險成立時，不等待普通訊號的兩日確認。若其他共同因子缺失，但有效價格與 ATR 已確認硬風險，仍保留退出意圖；數量與預檢仍需要有效官方庫存及帳本。

$Peak$ 是近 20 日最高調整後收盤，不稱為買入後最高價。本版沒有使用未知成本或固定虧損百分比。

### 4.2 嚴重多因子弱化：連續兩日

普通路徑先要求五個輸入分數／尺度均為有限值、官方價格／可交易 NAV／權重核對通過，且位於 106 檔研究池內。在此前提下：

$$
A_i=\mathbf1[HoldReady_i=1\land HoldStatus_i=REVIEW\_RISK\land Healthy_i=0].
$$

再定義嚴重弱化：

$$
C_i^{severe}=A_i\times\mathbf1[D_i\ge0.60\land RM_{i,20}<0
\land p_{i,t}<MA_{i,20,t}\land(\widetilde H_{g(i)}<0\lor F_i<0)].
$$

要求 $C^{severe}$ 連續 2 個已知、相鄰交易日成立才建立新退出意圖。這條路徑不需等待部分減碼完全成交，但必須先經過既有續抱流程，不能直接跳過一般拉回觀察。

價格、個股殘差領先，以及族群或法人支持要共同轉弱；單一法人賣超或相對排名下降不會直接出清。

### 4.3 最高級減碼到位後，仍連續失去領先

令 $q_i^{anchor}$ 是減碼事件基準，$f_3$ 是第三級累計比例，預設 0.75：

$$
q_i^{(3)}=\max\left(1000,\ q_i^{anchor}-1000\left\lfloor\frac{f_3q_i^{anchor}}{1000}\right\rfloor\right).
$$

減碼完成的判斷使用官方實際股數：

$$
TopTrimDone_i=\mathbf1[episode\_active_i=1\land level_i=3\land reconcile\_required_i=0
\land0<q_i^0\le q_i^{(3)}\land q_i^{anchor}-q_i^0\ge1000].
$$

不能用「昨天建議減 75%」當作已執行。也不硬寫成已減掉精確 75%：例如基準 5,000 股，整張取整後第三級保留 2,000 股，實際減掉 60%。

剩餘部位繼續失去領先的條件為：

$$
C_i^{post}=A_i\times TopTrimDone_i\times
\mathbf1[RM_{i,20}<0\land p_{i,t}<MA_{i,20,t}\land K_i<0.05].
$$

此條件連續 2 日成立才建立新退出意圖。沒有實際減碼至少一張，不能宣稱完成減碼後仍弱。

## 5. 確認計數與退出意圖

普通連續計數只在當日資料完整、日期連續且條件成立時加 1；條件不成立、未知或日期斷檔時歸零，不把缺資料當成持續惡化的證據。

$$
NewExit_i=HardRisk_i\lor(streak_i^{severe}\ge2)\lor(streak_i^{post}\ge2).
$$

新條件成立後鎖定 `pending_exit=true`。這表示退出意圖，尚未表示成交。

- 當日沒有成交或只有部分成交，下一次仍以官方最新剩餘股數重算全數賣出量。
- 只有當連續 2 日資料完整、續抱判斷健康且沒有硬風險，才取消尚未完成的退出意圖。
- 第 1 個健康日仍保留原退出意圖；單日反彈或中性不自行取消。
- 未知日不能清除退出意圖，也不計為健康恢復。
- 狀態斷檔不累積新的普通連續訊號，但已存在的退出意圖與已知硬風險仍保留。

### 股數增加的處理

若前日已存在退出意圖，且本日官方股數比前一次增加，當日輸出 `REVIEW_POSITION_CHANGE`，保留退出意圖並暫停數量建議。記錄最新官方數量；下一個已結算日若股數穩定，才可按當時全部可交易庫存續提退出。今日新成立的硬風險，不因前日尚未有退出意圖的增持而延後。

這裡不需要重建買入成本或減碼基準，也不使用昨天的委託量代替今天的實際庫存。

## 6. 全數賣出的數量與正式欄位

$$
\boxed{target\_weight_i=0,\qquad q_i^*=0,\qquad sell_i=q_i^0}.
$$

官方公式一致為：

$$
q_i^*=1000\left\lfloor\frac{0\times N}{1000P_i}\right\rfloor=0.
$$

本模組不保留減碼模組要求的至少一張；一張 1,000 股可以全數賣出。

但可交易股數仍須能產生合法整張委託：

$$
q_i^0>0,\qquad q_i^0\bmod1000=0.
$$

若庫存為 15,050，真正出清需要賣 15,050 股，與現有委託須為 1,000 倍數的規則衝突。本版輸出 `ODD_LOT_SELL_ALL_CONFLICT`，不將「賣 15,000、留 50」稱為 `SELL_ALL`。

## 7. 如何確認已經退出

需同時滿足：本日官方帳本完整、結算日有效，且該股可交易 `shares=0`。如果完整帳本已不再列該股票，亦可確認可交易部位歸零。

僅剩 `receivable_shares>0` 不影響可交易持股已退出；應收權益仍留在帳務中。

| 前次意圖與本日庫存 | 判斷 |
|---|---|
| 原想賣 100,000，本日仍 100,000 | 意圖未完成，仍按 100,000 重算 |
| 本日只剩 40,000 | 部分完成，候選賣出剩餘 40,000 |
| 本日可交易股數 0、尚有應收配股 | `EXIT_CONFIRMED`，不賣應收股 |
| `holdings=null` 或缺前日結算 | 未知，不能記已退出 |
| 首日真實空手、尚無結算日期 | 不是舊出清意圖已成交的證據 |

成功提交、產生訂單或整批 `executed` 標記，都不能單獨取代個股實際庫存確認。

## 8. 與減碼合併，避免重複賣出

對每檔股票依序選擇：

1. 合法的出清候選：使用 `SELL_ALL`、目標 0，覆蓋同股的 `TRIM`。
2. 出清意圖尚存在但數量被資料／零股／股數變動阻擋：抑制同股 `TRIM`，交給整合層處理。
3. 尚未確認出清、且沒有既有退出意圖：可保留原本合法的 `TRIM` 候選。
4. 其餘股票不生成零股數交易。

不能直接沿用減碼輸出的 `plan_ready`：出清改變了賣出總額、持股檔數與組合權重，須將選出的 `SELL_ALL` 與其餘 `TRIM` 重新合併預檢。

`combined_sell_plan.csv` 每股最多一列，僅列正數賣出候選。它是內部待整合計畫，不是已提交的正式訂單。

## 9. 整批費稅、現金與持股檔數

$$
X=\sum_{i\in SELL\_ALL}q_i^0P_i+\sum_{i\in TRIM}(q_i^0-q_i^*)P_i.
$$

$$
fee=ROUND\_HALF\_UP(0.001425X,0),\qquad tax^{est}=0.003X,
$$

$$
C'=C+X-fee-tax^{est},\qquad N'=N-fee-tax^{est}.
$$

將同一批計算一次，不分別用兩份現金預算放行。手續費按日總額取整；交易稅精度仍標估算。若同日配入買進，整合層要再合併買賣成本。

$$
0\le C'/N'\le0.25,\qquad20\le\#\{i:q_i'>0\}\le30,
\qquad q_i'P_i/N'\le cap_i\quad\text{對全部剩餘持股}.
$$

比值使用 Decimal 嚴格檢查；來源核對容差不當成可超限額度。減碼以外的未動持股，也可能因扣費使 NAV 減少而超權重。

- 出清後少於 20 檔：`NEEDS_REPLACEMENT`，等待同日替補。
- 現金超過 25%：`NEEDS_REALLOCATION`，等待同日買進／換股配對。
- 剩餘個股超權重：`REVIEW_REBALANCE`。
- 資料未能確認：不將數量預檢標成通過。

這些限制不取消風險退出意圖，也不代表原股恢復健康。保留候選交給換股／整合模組處理。

Active Share 沒有輸入 ETF 資料，明列 `NOT_EVALUATED`；`integration_required` 保持 `true`。本模組不捏造 D-Plan 推論引用，也不保證實際交易日成交價等於前日收盤。

## 10. 狀態與可調參數

`next_sell_state.json` 保存本系統自己的紀錄：

| 欄位 | 用途 |
|---|---|
| `version, team_id, usable, as_of_date` | 格式、帳戶、可用性及上一已評估交易日 |
| `positions[code].pending_exit` | 退出意圖是否仍存在 |
| `severe_streak, post_trim_streak` | 兩條普通退出路徑的連續確認數 |
| `recovery_streak` | 連續健康數 |
| `last_actual_shares` | 上次官方庫存，不是上次建議賣出量 |
| `trigger_reason, last_status` | 觸發來源與上次判斷 |

首次執行可不帶狀態；之後持續保存，重跑同一天仍使用同一份前日狀態。同日或未來狀態、錯帳戶或版本不符會拒收。帳本未知時輸出 `usable:false`，不能以它取代最後有效狀態。

`sell_module_config.json`：

```json
{
  "version": "SELL-v1.0-EXCEL106",
  "trim_config": "trim_module_config.json",
  "parameters": {
    "severe_score_min": 0.60,
    "severe_confirm_days": 2,
    "post_trim_confirm_days": 2,
    "recovery_days": 2,
    "lot_size": 1000
  }
}
```

嚴重度比重與組合限制使用減碼設定中的同一版本。普通退出門檻與確認天數可在賣出設定調整；官方整張與組合限制不任意放寬。調參後須保留完整設定與結果，再做歷史驗證。若改變訊號定義，請更新相關設定的 `version`，並重新由歷史產生狀態，避免舊門檻的連續計數接到新規則。

## 11. 執行與輸出

同日先產生續抱，再產生減碼，最後產生賣出：

```powershell
python hold_signals.py --data-dir "C:\資料" --datapack "C:\官方資料包.json" --as-of 2026-10-16 --trade-date 2026-10-19 --output-dir "C:\結果\20261019\hold"
python trim_signals.py --hold-dir "C:\結果\20261019\hold" --datapack "C:\官方資料包.json" --as-of 2026-10-16 --trade-date 2026-10-19 --output-dir "C:\結果\20261019\trim"
python sell_signals.py --hold-dir "C:\結果\20261019\hold" --trim-dir "C:\結果\20261019\trim" --datapack "C:\官方資料包.json" --as-of 2026-10-16 --trade-date 2026-10-19 --output-dir "C:\結果\20261019\sell"
```

往後三個模組各自加上自己的前日狀態。賣出呼叫的新增部分為：

```powershell
--state "C:\結果\前日\sell\next_sell_state.json"
```

日期僅示例；使用實際交易日與對應官方 DataPack。修改共享設定後，先重跑依賴該設定的上游結果，不混用舊快照。

| 輸出 | 內容 |
|---|---|
| `sell_signals.csv` | 實際持股與本日退出對帳事件、觸發條件、確認計數、退出意圖及原因 |
| `combined_sell_plan.csv` | 已合併去重的 `SELL_ALL` 與 `TRIM` 候選、數量與預檢 |
| `next_sell_state.json` | 下次使用的退出意圖紀錄 |
| `sell_quality.json` | 來源與設定核對、整批資金／檔數／權重、待協調項目及出清確認 |

`sell_signals.csv` 的決策欄位：

| 欄位 | 意義 |
|---|---|
| `severity, severe_condition, severe_streak` | 共用嚴重度、嚴重弱化是否成立及已連續幾日 |
| `post_trim_complete, post_trim_target_shares, post_trim_condition, post_trim_streak` | 實際最高級減碼到位與持續失去領先的確認 |
| `pending_exit, recovery_streak, trigger_reason` | 待出清意圖、連續健康數與最初／最新觸發來源 |
| `proposed_target_shares, proposed_sell_shares, target_weight` | 本日候選目標、賣出量與正式權重編碼；出清時為 0、實際全部可賣股數、0 |
| `candidate` | 是否已有合法整張出清候選，不表示組合可直接執行 |
| `plan_ready` | 合併賣出／減碼的數量預檢通過且無未處理項目；仍需後續整合 |
| `status, reason, basket_status` | 個股判斷、原因與整批資金／檔數／權重結果 |

主要個股狀態為 `NO_SELL`、`EXIT_WATCH`、`SELL_ALL_CANDIDATE`、`EXIT_CONFIRMED`、`EXIT_CANCELLED`、`UNKNOWN`、`REVIEW_POSITION_CHANGE`、`ODD_LOT_SELL_ALL_CONFLICT`、`REVIEW_UNIVERSE`。

本次尚無實際 DataPack 與完整歷史，因此交付為可執行規格，沒有真實持股的出清結論。數值與狀態測試不等於績效回測。

## 12. 依據

官方 `SELL_ALL`、零權重、目標股數與整張限制依本地《D-Plan 撰寫指南 v4.3》及 Schema；可交易庫存、帳本時點與應收配股依《DataPack 規格書 v4.3》；資金限制與費率依已核對競賽文件及官方回答。

兩日確認、既有意圖的恢復規則，以及沿用的弱化分數，是本策略研究設定，不是已經驗證的最佳賣出時點。
