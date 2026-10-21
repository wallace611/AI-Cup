# Assembler 與 Fallback（`dplan.assembler`、`dplan.fallback`）

## Assembler：把各階段的產出組成 D-Plan

LLM 各階段產出的 ID 可能亂跳（O7、O3、I30…），也可能多產出一些最後沒用到的東西。Assembler 依序做四件事：

1. **只留下實際被引用的：** 沒被任何決策引用的 inference，以及只有它引用的 observation 和 source，一律拿掉。
2. **清理 sources：** 只保留 schema 允許的欄位，隊友系統附帶的原始內容等內部欄位會被拿掉。
3. **重新編號：** 每一層都改成 S1、O1、I1、D1 開始的連續編號，所有引用一起改寫。
4. **填好 `agent_metadata`：** 加總所有 LLM 呼叫的 token、填入模型版本和執行時間。

```python
from dplan.assembler import StageOutputs, assemble, build_metadata, git_code_version, taipei_now

metadata = build_metadata(llm_calls, run_started_at=started, run_completed_at=taipei_now(),
                          code_version=git_code_version())
plan = assemble(StageOutputs(sources=..., observations=..., market_view=..., inferences=...,
                             decisions=..., no_trade_decisions=..., orders=...),
                team_id="TEAM_042", trade_date="2026-10-27", metadata=metadata)
```

組好之後還要再交給 Validator 檢查，Assembler 本身不做規則檢查。pipeline 的 assemble 階段就是這樣呼叫它的。

**注意：**
- **引用不存在的 ID 或 ID 重複，會直接報錯**（`AssemblyError`），不會自動修補。這代表前面某個階段有 bug。
- **一份 D-Plan 只能有一家模型供應商**（schema 的限制）。同一家的不同模型會用 `+` 串起來。
- **`code_version` 會讀 git 的版本。** 有還沒 commit 的改動時會加上 `-dirty`，代表這份 D-Plan 無法對應到任何一個版本，正式提交前要先 commit。

## Fallback：緊急時的不交易 D-Plan

主流程當天怎麼都跑不出合規結果時，用來產生一份「全部持股不動、不下單」的 D-Plan，完全不呼叫 LLM。要不要用由人決定。

```powershell
python -m dplan.fallback --date 2026-10-28 --context runs/2026-10-28/portfolio_context.json
```

它會寫到 `runs/<日期>/`，並自動跑 Validator。引用的來源是 context 階段快取的 T-1 交易所行情；也可以加 `--sources <檔案>` 改用別的來源（至少要有一筆包含前日收盤價）。

**注意：** 當天持股不在 20–30 檔，或現金超過 25% 時，不交易本身就違規，所以會直接拒絕產生。**第一個交易日（10/27，10/26 是補假休市）全現金開局就是這種情況，fallback 不能用。**
