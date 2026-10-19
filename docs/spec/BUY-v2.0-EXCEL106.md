# 買進模組：AI／半導體族群輪動領漲股策略

> BUY-v2.0-EXCEL106｜2026-10-17
>
> 固定以 106 檔為母池，依「族群轉強 → 個股領先 → 進場位置 → 波動調整」產生買進候選。本版只使用已核對的四份 Excel 欄位，所有公式比重集中於 `buy_module_config.json`。
>
> 本版輸出因子、候選與買進優先比例。最終持股比例、整張買量與委託須由後續資金／持股管理模組接用。這些公式與起始比重仍待歷史回測，尚未證明能找出未來漲幅最大的股票。

[TOC]

## 1. 股票池與目前資料狀態

`buy_universe_106.csv` 的 **106 檔全部保留**，固定以 `group_id` 的 12 個主族群分組，每股只計入一群。不依事後漲幅重新分類。當日資料不足者仍列在輸出，標示原因，不參與買進。

目前提供的 Excel 都只有標題、欄位及**單筆觀測**，而且各檔樣本股票不同。它們足以確認欄位格式，尚不足以產生 106 檔的有效排名。配套程式會明確回報資料未就緒，不以零補出假訊號。

## 2. 確定使用的實際欄位

以下位置依你提供的 `Sheet` 工作表。第 2 列是欄名；程式依欄名讀取，儲存格位置供人工核對。空格、括號均保留原樣。

### 2.1 調整股價(日)-除權息調整.xlsx

| 位置 | 原始欄位 | 程式名稱 | 確定用途 |
|---|---|---|---|
| A2 | `年月日` | `date` | 日資料連接鍵 |
| C2 | `最高價(元)` | `high_adj` | 前高突破、ATR |
| D2 | `最低價(元)` | `low_adj` | ATR |
| E2 | `收盤價(元)` | `close_adj` | 報酬、輪動、動能、均線、波動 |

直接使用檔案內同一調整口徑的高、低、收；不再乘除權息係數。以調整後收盤計算報酬，避免除權息造成假的跌幅。

### 2.2 未調整股價(日)-除權息調整.xlsx

| 位置 | 原始欄位 | 程式名稱 | 轉換與確定用途 |
|---|---|---|---|
| A2 | `年月日` | `date` | 日資料連接鍵 |
| E2 | `收盤價(元)` | `close_raw` | 保留元；檢查最新原始價格有效，供後續股數模組接用 |
| G2 | `成交值(千元)` | `amount_twd` | **乘 1,000 轉元**；熱度、法人強度分母、漲跌成交額 |

### 2.3 三大法人買賣超.xlsx

| 位置 | 原始欄位 | 程式名稱 | 轉換與確定用途 |
|---|---|---|---|
| A2 | `年月日` | `date` | 日資料連接鍵 |
| C2 | `外資買賣超市值(百萬)` | `foreign_net_twd` | **乘 1,000,000 轉元**；外資強度、持續性 |
| G2 | `投信買賣超市值(百萬)` | `trust_net_twd` | **乘 1,000,000 轉元**；投信強度、持續性 |

負值保留為賣超；零是有效資料，缺值不能補成零。這兩欄作為法人動向代理量，不等於全市場真實淨流入金額。

### 2.4 月營收盈餘資料.xlsx

| 位置 | 原始欄位 | 程式名稱 | 確定用途 |
|---|---|---|---|
| A2 | `年月` | `period` | 營收月份 |
| B2 | `營收發布日` | `published_date` | 是否在交易前已公開 |
| C2 | `單月營收(千元)` | `rev1` | 本月營收年增率分子 |
| D2 | `去年單月營收(千元)` | `rev1_py` | 本月營收年增率分母 |
| Y2 | `近 3月累計營收(千元)` | `rev3` | 近三月營收年增率分子 |
| Z2 | `去年近 3月累計營收` | `rev3_py` | 近三月營收年增率分母 |

四個金額保持這一組口徑做比率，不混接工作表後段的另一組營收。金額比例可直接用原數值相除，去年對應金額必須大於零。

## 3. 讀取、時點與最少資料量

### 股票代碼與連接

你目前格式沒有逐列代碼欄。程式從 A1（例如 `2330 台積電--last1`）取得完整第一段為 `code`，再比對 106 檔名單。

- 日資料唯一鍵：`code + date`；營收唯一鍵：`code + period + published_date`。
- 保留完整代碼字串，`00400A` 不能截成 `0040`，也不能與 `2330` 的資料只按日期合併。
- 同鍵同值可去重，同鍵不同值回報衝突，不任選最後一列。
- 可將每檔股票置於不同子資料夾，各放四個固定檔名。每張表維持 A1 單一股票、第 2 列欄名、第 3 列起多筆歷史觀測。程式遞迴讀取這四種檔名。
- 106 檔外的樣本只記錄為忽略，不納入任何背景、因子或排名。

### 決策時點

$T$ 是預定交易日，$t$ 是前一個已完成的交易日。日資料使用日期不晚於 $t$ 的紀錄，最新價量必須對齊 $t$，不跨缺日填值。

營收只取 `營收發布日 < T`、且月份不晚於 $t$ 所屬月的資料；先選最新月份，再選該月份可用的最新發布日期。只有發布日期而沒有時間時，不使用 $T$ 當日發布的營收。

歷史回測須保留當時原始檔、取得時間及版本。今日匯出的歷史數值不能證明當時已知修訂值。交易日索引來自輸入日資料的日期，呼叫端須正確指定 $t,T$。

| 資料 | 每檔最少需要 | 原因 |
|---|---|---|
| 調整後價格 | 完整預設窗為 **141 個連續交易日收盤**；最近 21 日另有高、低價 | 120 日模型估計＋20 日訊號＋一期收盤；個別股票估計樣本下限見第 6 節 |
| 成交值 | 最近 **25 個交易日** | 最近 5 日對照前 20 日成交占比 |
| 原始收盤 | $t$ 日 | 最新原始價格有效性 |
| 外資與投信買賣超市值 | 最近 **5 個交易日** | 強度與持續性 |
| 月營收六欄 | 截至 $T$ 前已公開的最新月份 | 檔案已含當月、去年當月、近三月及去年近三月 |

## 4. 共同符號與排名

令 $\mathcal A$ 為 106 檔固定母池、$g(i)$ 為固定主族群。記 $p=close\_adj$、$h=high\_adj$、$l=low\_adj$、$A=amount\_twd$：

$$
r_{i,s}=\ln(p_{i,s}/p_{i,s-1}),\qquad MA_{i,k,s}=\frac1k\sum_{j=0}^{k-1}p_{i,s-j}.
$$

價格須為正；所有比例分母須為正。波動使用樣本標準差（`ddof=1`）。

數值由小到大排名，同值採平均名次，缺值不參與排名。有效樣本數 $n>1$ 時：

$$
Q(x)=\frac{rank(x)-1}{n-1},\qquad Z(x)=2Q(x)-1.
$$

$n\le1$ 時約定 $Q=0.5,Z=0$；但不能據此開啟族群領先條件。個股因子結合同群與母池排名：

$$
Z_i(x)=\frac{n_{g,x}}{n_{g,x}+5}Z_g(x_i)+\frac5{n_{g,x}+5}Z_{\mathcal A}(x_i).
$$

$n_{g,x}$ 為**該因子**在同群的有效數；分母的 5 由 `shrinkage` 控制。

每次計算採固定有效樣本，不每日改變組成。輪動樣本須最近 25 日報酬與所需價量、法人資料完整；背景至少 85 檔（106 的 80% 向上取整）。有效族群至少 3 檔且覆蓋原群 80%。殘差模型另採估計與訊號全窗完整的價格樣本，背景同樣至少 85 檔。所有背景都只來自 106 檔。

## 5. 族群輪動分數 H

在固定有效樣本中，$r_g,r_{\mathcal A}$ 為族群與母池的等權報酬。母池只代表這 106 檔，不代表整體台股。

### 相對強度與加速

$$
RS_{g,k,t}=\sum_{j=0}^{k-1}(r_{g,t-j}-r_{\mathcal A,t-j}),\qquad
Acc_{g,t}=RS_{g,5,t}-RS_{g,5,t-5}.
$$

### 成交占比升溫

$$
v_{g,s}=\frac{\sum_{i\in g}A_{i,s}}{\sum_{i\in\mathcal A}A_{i,s}},\qquad
Hot_{g,t}=\ln\left(\frac{\frac15\sum_{j=0}^{4}v_{g,t-j}}{\frac1{20}\sum_{j=5}^{24}v_{g,t-j}}\right).
$$

這衡量成交熱度移轉，不能把成交額增加直接解讀為資金淨流入。

### 法人支持與擴散

令 $NB^F=foreign\_net\_twd$、$NB^I=trust\_net\_twd$：

$$
Flow_{g,t}=\frac{\sum_{j=0}^{4}\sum_{i\in g}(NB^F_{i,t-j}+NB^I_{i,t-j})}{\sum_{j=0}^{4}\sum_{i\in g}A_{i,t-j}},\qquad
Breadth_{g,t}=\frac1{n_g}\sum_{i\in g}\mathbf1[p_{i,t}>MA_{i,20,t}].
$$

### 合成

下列 $Z$ 在有效族群間排名：

$$
H_g=0.30Z(RS_{20})+0.20Z(Acc)+0.20Z(Hot)+0.20Z(Flow)+0.10Z(Breadth),
\qquad \widetilde H_g=\frac{n_g}{n_g+5}H_g.
$$

以 $\widetilde H$ 做族群領先排名；群內有效數較少時分數向零縮減。

## 6. 個股殘差動能 M

此項估計個股扣除母池與同群共同漲跌後的領先程度，直接使用價格自行估計模型。

估計窗為 $t-139$ 至 $t-20$ 的 120 筆報酬，訊號窗為 $t-19$ 至 $t$ 的 20 筆報酬，兩窗分開。固定價格背景須完整覆蓋全窗；個別股票的估計共同樣本可少於 120 筆，但至少 60 筆，最近 20 筆訊號必須完整。這不會把估計期間移到最近 20 日內。

計算股票 $i$ 時，母池與同群平均均排除自己。剩餘同群有效股至少 2 檔且覆蓋原同群其他股票 80%；否則 M 無效。令 $m_{i,s}=r_{\mathcal A\setminus i,s}$、$z_{i,s}=r_{g(i)\setminus i,s}$，先在估計窗以含截距最小平方法剔除族群的母池共同變動：

$$
z_{i,s}=a_i+b_i m_{i,s}+u_{i,s}.
$$

用估計窗平均與標準差將 $m,u$ 標準化為 $x_1,x_2$，再估計：

$$
\min_{\alpha_i,\beta_i,\gamma_i}
\sum_{s\in train}(r_{i,s}-\alpha_i-\beta_i x_{1,i,s}-\gamma_i x_{2,i,s})^2
+\lambda(\beta_i^2+\gamma_i^2),\qquad\lambda=1.
$$

截距不受懲罰，兩階段共用估計日期。固定模型與標準化參數套入最近 20 日，得到 $\epsilon_{i,s}$，不在訊號窗重新估計模型：

$$
RM_{i,k,t}=\frac{\sum_{j=0}^{k-1}\epsilon_{i,t-j}}{\sigma_{\epsilon_i,train}\sqrt{k}},\quad k\in\{5,20\},
\qquad M_i=0.60Z_i(RM_{20})+0.40Z_i(RM_5).
$$

模型分母為零或無法估計時，M 無效，不自行改用另一個模型補值。

## 7. 突破與趨勢品質 T

$$
TR_{i,s}=\max(h_{i,s}-l_{i,s},|h_{i,s}-p_{i,s-1}|,|l_{i,s}-p_{i,s-1}|),
\qquad ATR_{i,20,t}=\frac1{20}\sum_{j=0}^{19}TR_{i,t-j}.
$$

$$
B_{i,t}=\frac{p_{i,t}-\max(h_{i,t-20},\ldots,h_{i,t-1})}{ATR_{i,20,t}},\quad
TE_{i,t}=\frac{\sum_{j=0}^{19}r_{i,t-j}}{\sum_{j=0}^{19}|r_{i,t-j}|},\quad
UD_{i,t}=\frac{\sum_{j=0}^{4}A_{i,t-j}\operatorname{sign}(r_{i,t-j})}{\sum_{j=0}^{4}A_{i,t-j}}.
$$

前高**不含當日 $t$**；ATR 必須為正。`TE` 衡量向上趨勢的連續性，`UD > 0` 表示近五日上漲日成交額大於下跌日。

$$
T_i=0.40Z_i(B)+0.30Z_i(TE)+0.30Z_i(UD).
$$

## 8. 法人支持 F

$$
FI^a_{i,t}=\frac{\sum_{j=0}^{4}NB^a_{i,t-j}}{\sum_{j=0}^{4}A_{i,t-j}},\qquad
Persist^a_{i,t}=\frac15\sum_{j=0}^{4}\operatorname{sign}(NB^a_{i,t-j}),\quad a\in\{F,I\}.
$$

$$
F_i=0.40Z_i(FI^I)+0.40Z_i(FI^F)+0.20Z_i\left((Persist^F+Persist^I)/2\right).
$$

以成交額標準化，避免大型股僅因金額大而得高分；持續性區分單日大買與連續買進。

## 9. 營收支持 G

只使用第 2.4 節同一組四個金額：

$$
y1_i=rev1/rev1\_py-1,\qquad y3_i=rev3/rev3\_py-1,\qquad Gap_i=y1_i-y3_i.
$$

$$
G_i=0.50Z_i(y3)+0.50Z_i(Gap).
$$

$y3$ 衡量近三月成長基礎；$Gap$ 為**單月相對近三月成長差**，不是本期與前期三月年增率之差。

去年分母非正、資料缺失或尚未發布時，該項先排除於排名，再將其標準化分數設為中性零；不放大另一項的比重。營收全缺時 `G=0` 並列缺值標記，允許其他核心資料完整的股票繼續計算。

## 10. 過熱懲罰、領先分數與總分

$$
D5_{i,t}=\frac{p_{i,t}-MA_{i,5,t}}{ATR_{i,20,t}},\qquad O_i=\max(0,D5_{i,t}-2).
$$

以包含零值的有效樣本排名，令 $Q^+(O_i)=\mathbf1[O_i>0]Q(O_i)$，再以同群／母池縮減：

$$
O_i^{rank}=\frac{n_{g,O}}{n_{g,O}+5}Q_g^+(O_i)+\frac5{n_{g,O}+5}Q_{\mathcal A}^+(O_i).
$$

$O=0$ 時懲罰固定為零。個股領先與買進總分為：

$$
\boxed{L_i=0.35M_i+0.25T_i+0.25F_i+0.15G_i-0.10O_i^{rank}}
$$

$$
\boxed{S_i=0.40\widetilde H_{g(i)}+0.60L_i}.
$$

$S$ 是相對分數，不能當成報酬率或勝率，也不能直接與費率比較。

## 11. 日常買進條件

先計算所有有效截面的因子與排名，**再**套用條件，避免先只挑上漲股才相互排名。

$$
GroupOK_i=\mathbf1[Q_{groups}(\widetilde H_{g(i)})\ge0.60\land RS_{g(i),5}>0\land Breadth_{g(i)}>0.50].
$$

$$
LeaderOK_i=\mathbf1[Q_{stocks}(L_i)\ge0.70\land RM_{i,20}>0\land p_{i,t}>MA_{i,20,t}].
$$

$$
EntryOK_i=\mathbf1[0\le B_i\le1.5\land UD_i>0\land D5_i\le3].
$$

有效族群只有一群時不啟動 `GroupOK`。$Q_{stocks}$ 只對完成核心計算的股票排名。

令 $Ready_i$ 表示最新原始價格、核心價量／法人、族群覆蓋與殘差模型完整且有效，則：

$$
BuyCandidate_i=Ready_i\times GroupOK_i\times LeaderOK_i\times EntryOK_i.
$$

| 模式 | 候選定義 |
|---|---|
| `SIGNAL_BUY` | 滿足上述全部條件 |
| `INITIAL_BUILD` | 全部 `Ready=1` 股票按相對分數供首日建倉接用 |

首日模式不宣稱每檔均為強突破訊號，也不保證候選已構成合規完整組合。由呼叫者明確指定模式，不因候選少自行切換。

## 12. 含波動調整的買進優先比例

對候選集合 $\mathcal B$，$\sigma_{i,20}$ 為近 20 日報酬樣本標準差；$\sigma_{floor}$ 是 106 檔有效正波動的第 20 百分位。令 $S_{max}=\max_{i\in\mathcal B}S_i$：

$$
a_i=\frac{\exp(2(S_i-S_{max}))}{\max(\sigma_{i,20},\sigma_{floor})},\qquad
\boxed{buy\_preference_i=\frac{a_i}{\sum_{j\in\mathcal B}a_j}}.
$$

候選比例合計 1，非候選為 0。無候選時全部為 0 並回報原因，不除以零。

此比例代表本次可用買進預算的偏好，尚未納入既有持股、現金、個股／族群集中限制或整張取整。已納入的買進風險包括波動調整、ATR 追價限制與過熱懲罰；整體組合風險須由後續資金與持股管理模組處理。

## 13. 比重設定與程式執行

以下為 `buy_module_config.json` 的 `weights` 內容；修改各組比重後即可重算：

```json
{
  "sector": {"rs20": 0.30, "acc5": 0.20, "heat": 0.20, "flow": 0.20, "breadth": 0.10},
  "momentum": {"rm20": 0.60, "rm5": 0.40},
  "trend": {"breakout": 0.40, "efficiency": 0.30, "up_down_amount": 0.30},
  "flow": {"trust": 0.40, "foreign": 0.40, "persistence": 0.20},
  "revenue": {"yoy3": 0.50, "growth_gap": 0.50},
  "stock": {"momentum": 0.35, "trend": 0.25, "flow": 0.25, "revenue": 0.15},
  "total": {"sector": 0.40, "stock": 0.60},
  "overheat_penalty": 0.10
}
```

各組正向權重須非負且合計 1；`overheat_penalty` 為獨立非負扣分係數。設定不合法時回報錯誤，不自行正規化。比如想提高族群重要性，只改：

```json
"total": {"sector": 0.50, "stock": 0.50}
```

同檔案亦集中管理所有已使用的視窗、折減與進場門檻：

| 設定名稱 | 初值 | 對應 |
|---|---:|---|
| `windows.short`、`windows.long` | 5、20 | 短、長視窗 |
| `windows.heat_base` | 20 | 短視窗之前的熱度基期 |
| `windows.train`、`windows.train_gap`、`windows.min_train` | 120、20、60 | 模型估計、保留訊號期、最少估計樣本 |
| `shrinkage`、`coverage` | 5、0.80 | 小樣本折減、有效覆蓋 |
| `min_sector_members`、`min_sector_others_momentum` | 3、2 | 族群與排除自身後同群下限 |
| `ridge_alpha` | 1 | 模型懲罰 |
| `sector_percentile_min`、`stock_percentile_min` | 0.60、0.70 | 族群、個股領先百分位 |
| `breadth_min_exclusive` | 0.50 | 站上均線比例須嚴格大於此值 |
| `breakout_min`、`breakout_max` | 0、1.5 | 突破 ATR 距離 |
| `ma5_atr_max`、`overheat_start` | 3、2 | 五日均線偏離上限、過熱起點 |
| `score_temperature` | 2 | 優先比例對分數差異的敏感度 |
| `volatility_floor_quantile` | 0.20 | 波動下限百分位 |

上面未冠前綴者均在 `parameters` 內。公式以預設視窗表示；改視窗需滿足程式限制並補足對應資料。調參需保留設定版本，以未參與調參的期間驗證。

### 資料夾與執行

安裝所需套件：

```powershell
python -m pip install numpy pandas openpyxl
```

將 `buy_signals.py`、`buy_module_config.json`、`buy_universe_106.csv` 放在同一資料夾。資料按股票放入子資料夾，各保留第 2 節的四種固定檔名及原始欄名。

```text
資料/
  2330/
    調整股價(日)-除權息調整.xlsx
    未調整股價(日)-除權息調整.xlsx
    三大法人買賣超.xlsx
    月營收盈餘資料.xlsx
  其他股票代碼/
    （同樣四種檔名，各含該股票歷史列）
```

日期僅示範參數格式，執行時填本次 $t,T$：

```powershell
python buy_signals.py --data-dir "C:\資料" --as-of 2026-10-16 --trade-date 2026-10-19 --mode SIGNAL_BUY --config buy_module_config.json --output-dir "C:\結果"
```

```text
讀106檔與設定 → 按A1辨識股票、按欄名讀四份資料
→ 單位換算、衝突與截止時點檢查 → 固定有效背景與族群
→ 計算H、M、T、F、G、O → 截面排名與L、S
→ Ready與三項條件 → 買進優先比例 → 輸出全部106檔與品質紀錄
```

| 輸出 | 內容 |
|---|---|
| `signals.csv` | 106 檔、原始因子、H／M／T／F／G／O／L／S、資料資格、條件、候選與 `buy_preference` |
| `data_quality.json` | 讀取檔案、忽略代碼、歷史與覆蓋、錯誤及執行資訊 |

`signals.csv` 的主要程式欄位如下：

| 公式 | 實際輸出欄位 |
|---|---|
| 族群 H | `rs20, rs5, acc5, heat, sector_flow, breadth, H, H_tilde` |
| 殘差動能 M | `rm20, rm5, momentum_train_n, M` |
| 趨勢 T | `breakout, efficiency, up_down_amount, T` |
| 法人 F | `flow_foreign, flow_trust, persistence, F` |
| 營收 G | `revenue_period, revenue_published_date, yoy1, yoy3, revenue_growth_gap, G` |
| 過熱與風險 | `ma5_atr, overheat, overheat_penalty_score, volatility` |
| 排序與候選 | `L, S, sector_percentile, stock_percentile, score_rank, eligible, group_ok, leader_ok, entry_ok, candidate, buy_preference` |
| 資料狀態 | `status, reason, data_notes` |

`eligible` 對應 $Ready$，只表示本模組資料與因子可用；不代表已通過帳戶及交易委託檢核。`data_quality.json` 亦保存完整設定快照及其 SHA-256，方便重現每次調整。

程式不自動標 BUY 或 ADD，因為尚未讀取既有庫存。買進條件失敗亦不代表應賣出；續抱、減碼、賣出與換股由其他模組處理。

## 14. 方法依據與驗證邊界

族群動能與殘差動能方向分別參考 [Moskowitz 與 Grinblatt：Do Industries Explain Momentum?](https://onlinelibrary.wiley.com/doi/10.1111/0022-1082.00146) 及 [Blitz、Huij 與 Martens：Residual Momentum](https://papers.ssrn.com/sol3/papers.cfm?abstract_id=2319861)。本版的 106 檔背景、兩階段模型、短視窗、營收差、權重與門檻是本策略研究設定，不是文獻已驗證的台股交易績效。

程式的格式、因子與設定測試不等於績效回測；補齊真實歷史及當時可得版本後，才能評估扣除費稅後的報酬、回撤與換手率。
