# 續抱模組

> HOLD-v1.0-EXCEL106｜2026-10-17
>
> 續抱的目標是保留仍有領先能力、趨勢未破壞的既有持股，讓一般拉回有明確且有限的觀察空間。研究背景維持 106 檔，沿用買進模組的四份 Excel、族群分類及共同因子。
>
> 輸出為「續抱、觀察續抱、轉交風險／合規判斷、資料待確認」。續抱表示可交易股數維持不變；比重與門檻為待回測的起始設定。

[TOC]

## 1. 續抱與買進的分工

買進需要找到適合新投入資金的突破位置；續抱判斷目前持股的領先與趨勢是否仍值得保留。因此本模組不要求每天再次突破前高，也不因單日未通過買進條件而賣出。

續抱使用 $\widetilde H,M,F,G$ 及本篇新定義的續抱趨勢 $P$；不使用含突破的買進 $T,L,S$ 或進場過熱扣分作為續抱條件。漲多本身不等於趨勢破壞。

只有官方 DataPack 的 `holdings[].shares > 0` 才是本模組的判斷對象。106 檔全體用於因子比較；輸出明細只列實際可交易持股。應收配股不加入可交易股數。

## 2. 確定使用的資料與原始欄位

### 2.1 沿用四份 Excel

工作表仍為「A1 股票代碼與名稱、第 2 列欄名、第 3 列起歷史列」。依 A1 完整代碼與日期連接，106 檔之外的資料不加入背景。

| 來源檔案 | 實際欄位 | 程式名稱／確定用途 |
|---|---|---|
| `調整股價(日)-除權息調整.xlsx` | `年月日` | `date`；時間對齊 |
| 同上 | `最高價(元)`、`最低價(元)`、`收盤價(元)` | `high_adj, low_adj, close_adj`；ATR、均線、近高回落、殘差動能及族群報酬 |
| `未調整股價(日)-除權息調整.xlsx` | `年月日`、`收盤價(元)` | `date, close_raw`；與官方結算價格核對 |
| 同上 | `成交值(千元)` | `amount_twd`；**乘 1,000 轉元**，供族群熱度與法人強度 |
| `三大法人買賣超.xlsx` | `年月日` | `date`；時間對齊 |
| 同上 | `外資買賣超市值(百萬)`、`投信買賣超市值(百萬)` | `foreign_net_twd, trust_net_twd`；**乘 1,000,000 轉元** |
| `月營收盈餘資料.xlsx` | `年月`、`營收發布日` | `period, published_date`；當時可用的最新月份 |
| 同上 | `單月營收(千元)`、`去年單月營收(千元)` | `rev1, rev1_py`；單月年增率 |
| 同上 | `近 3月累計營收(千元)`、`去年近 3月累計營收` | `rev3, rev3_py`；近三月年增率 |

調整後價格直接使用，不再乘還原係數。營收使用同一組欄位相除；沒有新增財報、持股成本或預先計算 Beta 的需求。

### 2.2 新增的必要帳本：官方 DataPack

這些是官方檔案實際欄名，不是新增的 TEJ 資料：

| 原始欄位 | 用途 |
|---|---|
| `trade_date` | 本次預定交易日 $T$ |
| `team_id` | 帳戶識別，避免誤用其他隊伍的觀察狀態 |
| `as_of_date` | 實際持股結算日 $t$，須與行情日期一致 |
| `missing` | 判斷是否缺結算或收盤資料 |
| `account.nav_tradable` | 可交易淨值；個股權重分母 |
| `holdings[].code` | 股票代碼 |
| `holdings[].shares` | 官方可交易庫存股數 $q_i^0$ |
| `holdings[].receivable_shares` | 分辨只有應收配股的紀錄 |
| `holdings[].close_price` | 官方 $t$ 日原始收盤價，核對價量來源 |
| `holdings[].tradable_weight` | 官方結算權重，檢查單一持股上限 |

`holdings = null` 表示庫存未知；空陣列才表示沒有持股。`missing` 含 `prev_settlement` 時不能產生健康續抱。官方首日若 `as_of_date=null`、帳戶有效、持股確為空陣列且沒有缺結算標記，則記錄「首日空手」，不產生續抱列。`nav_tradable` 不能換成包含應收權益的 `aum`。

### 2.3 本系統自己的狀態紀錄

前一交易日的 `next_hold_state.json` 作為本日 `--state` 輸入。這是本程式產生的觀察紀錄，不是官方 DataPack 欄位。

| 欄位 | 用途 |
|---|---|
| `as_of_date` | 上一次已評估的結算日 |
| `team_id`、`version` | 對應帳戶及狀態格式版本 |
| `usable` | 狀態是否可供後續使用 |
| `positions[code].episode_active` | 是否仍處於同一次弱化觀察事件 |
| `episode_age` | 該事件已經過的交易日數 |
| `recovery_streak` | 連續健康日數 |
| `risk_latched` | 是否已轉交風險判斷且尚未確認恢復 |
| `last_status` | 上次輸出狀態 |

初次執行可不提供狀態，使用第 8 節的首次評估規則。之後應持續保存；不能每天以首次執行方式重置觀察期。

## 3. 共同因子與時間口徑

令 $T$ 是預定交易日、$t$ 是上一個已完成交易日。所有日資料截止 $t$，不使用 $T$ 日未完成行情。營收只用 `published_date < T` 且月份不晚於 $t$ 所屬月的可用版本。

$\mathcal A$ 固定為 `buy_universe_106.csv` 的 106 檔，族群依 `group_id`。排名、缺值及小族群縮減沿用買進模組：

$$
Z(x)=2\frac{rank(x)-1}{n-1}-1,\qquad
Z_i(x)=\frac{n_{g,x}}{n_{g,x}+5}Z_g(x_i)+\frac5{n_{g,x}+5}Z_{\mathcal A}(x_i).
$$

排名只使用有效值，同值平均名次；$n\le1$ 時 $Z=0$。族群／背景覆蓋及殘差模型仍使用買進設定中的完整性條件。

本模組重用以下計算結果：

$$
\widetilde H_g=\frac{n_g}{n_g+5}
\left[0.30Z(RS_{20})+0.20Z(Acc)+0.20Z(Hot)+0.20Z(Flow)+0.10Z(Breadth)\right],
$$

$$
M_i=0.60Z_i(RM_{20})+0.40Z_i(RM_5),
$$

$$
F_i=0.40Z_i(FI^{投信})+0.40Z_i(FI^{外資})+0.20Z_i(Persist),
$$

$$
G_i=0.50Z_i(y3)+0.50Z_i(y1-y3).
$$

$RM$ 由與訊號窗分開的 120 日模型估計；$y1,y3$ 分別為單月與近三月營收年增率。完整推導與單位見 `買進模組_HackMD.md`。此處不重新定義另一套同名因子。

**續抱有自己的資料資格，不直接使用買進 `eligible`。** 某檔不具備買進突破所需的前高資料，不代表其續抱所需的均線、ATR 與共同因子必然不可算。營收缺值仍採中性零，其餘核心缺值不得當成健康。

## 4. 續抱趨勢 P

以調整後同口徑高、低、收計算：

$$
TR_{i,s}=\max(h_{i,s}-l_{i,s},|h_{i,s}-p_{i,s-1}|,|l_{i,s}-p_{i,s-1}|),
\qquad ATR_{i,20,t}=\frac1{20}\sum_{j=0}^{19}TR_{i,t-j}.
$$

$$
MA_{i,20,t}=\frac1{20}\sum_{j=0}^{19}p_{i,t-j}.
$$

定義 $clip(x,-1,1)=\max(-1,\min(1,x))$：

$$
D^{hold}_{i,t}=clip\left(\frac{p_{i,t}-MA_{i,20,t}}{2ATR_{i,20,t}},-1,1\right),
$$

$$
Slope_{i,t}=clip\left(\frac{MA_{i,20,t}-MA_{i,20,t-5}}{ATR_{i,20,t}},-1,1\right),
$$

$$
\boxed{P_{i,t}=0.60D^{hold}_{i,t}+0.40Slope_{i,t}}.
$$

$D^{hold}$ 衡量目前距離趨勢均線的位置；$Slope$ 衡量均線本身是否仍向上。ATR 標準化讓高低波動股票使用相同尺度，截斷則避免單一極端值主導續抱分數。這裡沒有再次突破條件。

## 5. 續抱分數

$$
\boxed{K_{i,T}=0.35M_i+0.30P_i+0.20\widetilde H_{g(i)}+0.10F_i+0.05G_i}.
$$

| 因子 | 起始比重 | 對應策略理念 |
|---|---:|---|
| 個股殘差動能 $M$ | 35% | 保留扣除共同漲跌後仍領先的個股 |
| 續抱趨勢 $P$ | 30% | 允許正常整理，確認主要趨勢仍在 |
| 族群輪動 $\widetilde H$ | 20% | 保留仍有族群行情支持的持股 |
| 法人支持 $F$ | 10% | 檢查買超強度與持續性 |
| 營收支持 $G$ | 5% | 營運支持作較低頻的輔助 |

$K$ 是約在 $[-1,1]$ 間的相對分數，不是預期報酬或勝率。調整這組比重不會更改買進模組的比重。

## 6. 健康、弱化與中性區間

先定義普通弱化：

$$
Weak_i=\mathbf1[K_i\le-0.10\ \lor\ (p_{i,t}<MA_{i,20,t}\land RM_{i,20}\le0)].
$$

健康需要分數、價格及弱化條件一致：

$$
Healthy_i=\mathbf1[K_i\ge0.05\land p_{i,t}\ge MA_{i,20,t}-0.5ATR_{i,20,t}
\land Weak_i=0\land HardRisk_i=0].
$$

兩者都不成立時為中性區間。原本健康的持股進入中性區間，延續既有判斷；已進入弱化觀察的持股，不能靠一天中性或小反彈重開觀察期。這是進入與退出採不同門檻的遲滯設計。

## 7. 硬風險與個股權重檢查

### 7.1 已知價格風險優先轉交

令近 20 日最高收盤為：

$$
Peak_{i,20,t}=\max(p_{i,t-19},\ldots,p_{i,t}),\qquad
PullbackATR_i=\frac{Peak_{i,20,t}-p_{i,t}}{ATR_{i,20,t}}.
$$

$$
HardRisk_i=\mathbf1[
p_{i,t}<MA_{i,20,t}-2ATR_{i,20,t}
\ \lor\ (PullbackATR_i\ge3\land p_{i,t}<MA_{i,20,t})].
$$

硬風險成立時立即輸出 `REVIEW_RISK`，不享有一般拉回的 3 日觀察期。若價格與 ATR 完整、已能確認硬風險，即使其他因子缺失，也保留這項風險轉交。

`Peak` 是**近 20 日最高收盤**，不稱為進場後最高價；本版沒有使用未知的買入成本或入場日期。這個條件是盤後風險訊號，不是保證以某價格成交的停損單。

### 7.2 官方個股權重上限

核對官方權重：

$$
w_i^{check}=\frac{q_i^0\times close\_price_i}{nav\_tradable}.
$$

若它與 `tradable_weight` 差異超過 $0.00001$，先列資料待確認；價格與 Excel 原始收盤須一致。有效權重超過 2330 的 25% 或其他個股的 10% 加上同一精度容差時，輸出 `REVIEW_COMPLIANCE`，交給合規／減碼模組。

這不是宣告當日已違規。被動價格上漲造成的官方五交易日調整寬限，與本篇策略性三日觀察期是兩套規則。本版不從累計違規次數猜測逐股官方寬限，也不自動把超限部位判為可長期續抱。

## 8. 狀態機：有限觀察與恢復確認

### 8.1 續抱的數量定義

只有 `HOLD` 或 `HOLD_GRACE` 提供本模組的續抱建議：

$$
q_i^{hold}=q_i^0,\qquad \Delta q_i=0.
$$

固定股數不代表固定權重。股價及其他資產價格變動後，權重自然改變；不為了保持昨天權重而自動買賣。

### 8.2 觀察事件與計數

每檔股票維護觀察事件、事件年齡 $a$、連續健康數 $c$ 及風險鎖定。

- **首次評估**：健康則 `HOLD`；弱化或中性則開始事件，$a=1$，輸出 `HOLD_GRACE`。
- **原本健康**：中性延續 `HOLD`；出現弱化時開啟事件，$a=1$。
- **事件進行中**：每經過一個交易日，$a$ 加 1。弱化日、中性日與恢復確認的第 1 日都計入。
- **恢復確認**：健康時 $c$ 加 1；非健康時歸零。連續 2 日健康且沒有硬風險，才重設事件與風險鎖定，回到 `HOLD`。
- **觀察期限**：尚未確認恢復且 $a\le3$，輸出 `HOLD_GRACE`；$a>3$ 則 `REVIEW_RISK`，持續轉交直到確認恢復。
- **硬風險**：立即 `REVIEW_RISK` 並鎖定；解除亦須連續 2 日健康，不能隔天稍有反彈就重開三日觀察。
- **資料未知**：不計為健康、不重設事件；事件已開始時仍消耗經過的交易日，避免資料缺失延長觀察期。

| 交易日 | 訊號 | 事件年齡／健康連續數 | 輸出 |
|---|---|---|---|
| 第 1 日 | 弱化 | 1／0 | `HOLD_GRACE` |
| 第 2 日 | 健康 | 2／1 | `HOLD_GRACE` |
| 第 3 日 | 又弱化 | 3／0 | `HOLD_GRACE` |
| 第 4 日 | 中性 | 4／0 | `REVIEW_RISK` |
| 第 5 日 | 健康 | 5／1 | `REVIEW_RISK` |
| 第 6 日 | 再健康 | 重設為 0／0 | `HOLD` |

### 8.3 狀態日期與重跑

前次狀態須對應同一 `team_id`、相同狀態格式版本，以及輸入交易日序列中 $t$ 的上一個交易日。以同一份前次狀態重跑本日，結果相同；不要把本日剛產生的狀態再次餵回本日。

同日或未來狀態會拒絕處理；日期斷檔回報 `STATE_GAP`，不假定中間幾天都健康、不重設觀察事件。已知硬風險與超權重仍保留轉交。

帳本不可用時，狀態輸出明確標成 `usable:false`，不能用它取代最後一份有效狀態。缺少行情或狀態的日子不會產生已確認健康的續抱。

### 8.4 狀態輸出與下游

| 狀態 | 本模組是否建議股數不變 | 下游用途 |
|---|---|---|
| `HOLD` | 是 | 健康或原健康後進入中性區間 |
| `HOLD_GRACE` | 是，限策略觀察期內 | 一般拉回，尚未確認失去續抱條件 |
| `REVIEW_RISK` | 不提供續抱核准 | 減碼／賣出模組評估；沒有自動出清股數 |
| `REVIEW_COMPLIANCE` | 不提供續抱核准 | 合規／減碼模組評估 |
| `UNKNOWN` | 不提供續抱核准 | 補齊資料或狀態再判斷 |
| `REVIEW_UNIVERSE` | 不提供續抱核准 | 帳本出現 106 檔外持股，另行核對 |

`REVIEW_RISK` 不是已經賣出；`UNKNOWN` 也不是健康續抱。這些持股仍須在後續整合流程中有明確交代。若同時有價格風險及合規問題，保留兩者原因，不能只因顯示其中一種狀態就忽略另一項。

## 9. 與五個模組及官方文件的接合

各模組輸出是內部建議。整合時由合規與風險限制先處理，再決定減碼、出清、換股或加碼；同一檔股票最後只保留一個動作。`HOLD` 不能攔阻其他模組已確認的必要調整。

官方 `no_trade_decisions` 使用以下結構：

```json
{"ticker": "2317", "reason_refs": ["I3"]}
```

這裡 `I3` 只是格式示例，正式文件必須引用實際存在且完整連至 observations／sources 的推論。本程式不捏造 `reason_refs`，不直接產生完整 D-Plan。

續抱不寫 `action:HOLD`、不填新的 `target_weight`、不產生零股數委託。昨日每檔 `shares>0` 最終必須恰好出現在 `decisions` 或 `no_trade_decisions` 其中之一；只有應收配股的紀錄不強制列入。

單股續抱結果也不代表整體組合已滿足現金、持股檔數、族群集中或 Active Share 限制；那些條件在整合層處理。

## 10. 可調比重與門檻

`hold_module_config.json` 的續抱比重：

```json
{
  "hold": {"momentum": 0.35, "trend": 0.30, "sector": 0.20, "flow": 0.10, "revenue": 0.05},
  "trend": {"ma_distance": 0.60, "ma_slope": 0.40}
}
```

每組權重非負且合計 1。`base_config` 指向買進設定，僅重用實際欄名、單位及共同因子；續抱自己的權重與門檻放在本設定檔，不修改買進規則。

| 參數 | 初值 | 定義 |
|---|---:|---|
| `ma_window`、`atr_window` | 20、20 | 趨勢均線、ATR 視窗 |
| `slope_window` | 5 | 均線斜率間隔 |
| `peak_window` | 20 | 最高收盤比較窗 |
| `trend_distance_scale_atr` | 2 | 趨勢距離標準化尺度 |
| `healthy_score_min`、`weak_score_max` | 0.05、-0.10 | 健康與弱化門檻 |
| `healthy_ma_buffer_atr` | 0.5 | 健康價格相對均線容許範圍 |
| `grace_days`、`recovery_days` | 3、2 | 最多觀察日、連續恢復日 |
| `hard_ma_break_atr`、`hard_peak_pullback_atr` | 2、3 | 硬風險距離 |
| `ordinary_stock_cap`、`tsmc_cap` | 0.10、0.25 | 本地官方文件核對的權重上限；不能當成任意放寬規則的策略參數 |
| `weight_tolerance` | 0.00001 | 官方權重與核算值容許差 |
| `price_tolerance` | 0.000001 | 官方與原始收盤價核對容許差（元） |

調整參數後須重新回測，並保留設定與狀態版本。改觀察期會改變既有事件的處理，不應藉由反覆改參數替弱化持股延長期限。

## 11. 程式輸入、輸出與執行

完整預設共同因子仍需 141 個交易日收盤（個別股票模型樣本下限沿用買進模組）、25 日成交值、5 日法人與當時已發布的最新營收。新增趨勢本身需至少 25 日調整收盤、20 日調整高低價及 ATR 的前一期收盤，已涵蓋在共同歷史需求內。

```powershell
python -m pip install -r requirements.txt
python hold_signals.py --data-dir "C:\資料" --datapack "C:\官方資料包.json" --as-of 2026-10-16 --trade-date 2026-10-19 --config hold_module_config.json --output-dir "C:\續抱結果\20261019"
```

第二個評估日起，加入上一評估日狀態：

```powershell
python hold_signals.py --data-dir "C:\資料" --datapack "C:\官方資料包.json" --as-of 2026-10-19 --trade-date 2026-10-20 --state "C:\續抱結果\20261019\next_hold_state.json" --output-dir "C:\續抱結果\20261020"
```

以上日期只示範呼叫方式，須使用當次實際交易日與對應 DataPack。行情資料夾格式沿用買進模組。

| 輸出檔 | 用途 |
|---|---|
| `hold_signals.csv` | 實際可交易持股、續抱因子／分數、風險、狀態、是否核准股數不變及原因 |
| `next_hold_state.json` | 本次觀察狀態，供下一個評估日讀取 |
| `hold_quality.json` | 帳本與資料資格、只有應收配股的排除紀錄、設定快照及執行資訊 |

主要輸出欄位與公式對應：

| 類別 | 實際程式欄位 |
|---|---|
| 官方庫存 | `code, shares, receivable_shares, official_close_price, tradable_weight` |
| 均線與波幅 | `close_adj, ma20, ma20_lag, atr20, peak_close` |
| 趨勢與共同因子 | `ma_distance_atr, ma_slope_atr, pullback_atr, P, H_tilde, M, F, G, rm20` |
| 評分與判斷 | `hold_score, ready, healthy, weak, hard_risk, over_weight` |
| 狀態與輸出 | `episode_active, episode_age, recovery_streak, risk_latched, status, hold_approved, preserve_shares, reason, data_notes` |

`ma_distance_atr` 為未截斷的 $(p-MA)/ATR$；進入 $P$ 時才除以 `trend_distance_scale_atr` 並截斷。`hold_approved` 只代表本模組建議，不代表已執行或已通過整體組合檢查。

目前並未提供實際 DataPack 或完整歷史，本次交付為可執行模組與公式，沒有產生真實持股的續抱結論。程式測試不等於已驗證績效。

## 12. 依據與適用範圍

官方持股與權重欄位依本地《DataPack 規格書 v4.3》第 2.1、2.4、2.5 節；不交易決策依《D-Plan 撰寫指南 v4.3》第 ⑤ 節及 Schema；應收配股排除依已保存的 2026-10-14 官方回覆。

設置持有緩衝與不同進出門檻的目的，是在維持訊號品質與交易成本之間取捨；可參考 [AQR：Implementing Momentum: What Have We Learned?](https://www.aqr.com/insights/research/working-paper/implementing-momentum-what-have-we-learned)。本篇的權重、ATR 門檻、3 日觀察及 2 日恢復確認是本策略研究設定，不是該研究已驗證的台股最佳參數。
