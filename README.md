# D-Plan Agent: an auditable AI fund manager for Taiwan stocks

**AI CUP 2026 E.SUN Challenge, "Agent Fund Manager" track** · Group 2, IISR Lab, National Central University

Every Taiwan trading day, this agent produces a **D-Plan**: the organizer's JSON report that links
sources → facts → market view → inferences → decisions → orders for a virtual NT$1 billion
active ETF. **Quant models decide, an LLM reviews within limits set in code, and code checks
every rule** before a human uploads the untouched file.

<p align="center">
  <a href="results/poster/poster_en.pdf"><img src="results/poster/poster_en_preview.png" width="420" alt="Poster (click for PDF)"></a>
  <br><sub>Final poster (A1). Click for the PDF.</sub>
</p>

## Results at a glance

Preliminary round, 24 trading days (10/27 to 11/27/2026), returns from the 10/22 close to the 11/26 close.

| | |
|---|---|
| D-Plans submitted / passed validation | **24 / 24**, **0** rule violations recorded by the organizer |
| Our NAV, net of all fees and tax | NT$1,000M → **NT$805M (−19.5%)** |
| vs. the three active ETFs (proposal baseline) | **+1.9 pp** (00980A), **+2.3 pp** (00982A), **+5.8 pp** (00992A) |
| vs. our 106-stock research pool, equal weight | **+4.2 pp** (pool −23.8%) |
| vs. TAIEX (the market) | **−4.6 pp** (TAIEX −15.0%) |
| Max drawdown | −26.6% (10/28 → 11/20) |
| Estimated fees and tax | NT$21.1M (2.1% of capital) |
| LLM tokens, whole round | ≈ 353k |

<p align="center"><img src="results/figures/benchmark_returns.png" width="760" alt="Cumulative return vs benchmarks"></p>

> **Caveat.** This is one official run with no repeated seeds, so we cannot say whether the gap
> to the ETFs is larger than run-to-run noise. The whole round was a falling market.

## How it works

<p align="center"><img src="results/figures/pipeline.png" width="560" alt="Pipeline"></p>

One command (`python -m dplan.pipeline`) runs seven stages. Each stage reads and writes JSON under
`runs/<trade_date>/`, so any stage can be re-run on its own and every trade can be traced back to
its data, module and `code_version`. There is no scheduler and no auto-upload: a human runs the
pipeline and uploads the file, and may re-run only after a technical failure.

| Stage | Kind | What it does |
|---|---|---|
| 1. context | code | Organizer DataPack + T-1 closes → holdings, cash, NAV |
| 2. news | code | Daily batch of extracted news facts; drops any fact whose numbers are not in the source text |
| 3. quant | code | BUY → HOLD → TRIM → SELL → SWAP on TEJ data → the day's plan |
| 4. review | **LLM** | Picks one allowed choice per stock (follow, delay, skip, less, more, …); code re-plans and re-checks, up to 3 tries |
| 5. reasoning | code | Writes facts, market view, inferences and decisions |
| 6. assemble | code | Builds the D-Plan, renumbers ids, stamps `code_version` |
| 7. Validator | code | JSON Schema, reference chain, every portfolio rule, official order formula, no look-ahead |

### Quant strategy: AI-sector rotation momentum

Inside 106 Taiwan AI and semiconductor supply-chain stocks (12 groups), find the groups turning
strong, then the leaders within them.

- **BUY** scores every stock: `S = 0.40·H (group strength) + 0.60·L (stock strength)`, with
  `L = 0.35·M (residual momentum) + 0.25·T (ATR-scaled breakout) + 0.25·F (institutional flow) + 0.15·G (revenue growth) − 0.10·overheat`.
- **HOLD / TRIM / SELL** grade every holding (healthy, pullback, at risk), trim in 25% steps and
  exit on hard-risk breaks (2 ATR under the 20-day MA, or 3 ATR off the high).
- **SWAP** merges everything into one plan that keeps 20 to 30 holdings and the cash target.
- Order sizes always use the official formula, never the LLM:
  `target_shares = floor(w × NAV / price / 1000) × 1000`.

### The LLM only reviews

The model never writes weights, shares or ids. Hard-risk exits, cap cuts and the core holding are
locked; at most 5 stocks a day may differ from the quant plan; a sell can be delayed at most 2 days.
Every plan is checked twice: against stricter internal limits while planning, then against the
official limits by the Validator.

| Rule | Official | Internal |
|---|---|---|
| Holdings | 20–30 | 20–30 |
| Single stock | ≤ 10% (2330 ≤ 25%) | ≤ 9.5% (2330 ≤ 24.5%) |
| Cash | 0–25% | 2–25% |
| Active Share vs each active ETF | ≥ 15% | warn below 25% |
| Drift over a cap | fix within 5 days | forced trim from day 3 |

## What went wrong, and what we learned

<p align="center"><img src="results/figures/turnover.png" width="680" alt="Daily turnover"></p>

1. **Momentum found nothing to buy in a falling market.** The pool was "risk-off" on 23 of 24 days;
   after 10/28 only 1 buy came from a momentum signal, and 192 were compliance fills to stay at 20 holdings.
2. **Buy-then-sell bug.** Fills ignored the hard-risk line, so stocks bought one day were sold
   the next. From 11/6 to 11/11 turnover was 70–97% of NAV a day (≈ NT$9.3M in costs). Fixed on 11/12.
3. **Mid-round parameter changes** (cash target 15% → 20% → 3%, plus a 24% TSMC core) were made
   on market feel, with little backtesting.
4. **The LLM review barely mattered:** it changed only 5 stocks in 24 days.

Next time: switch strategy by market regime, cap daily turnover, freeze parameters during the
round, and either give the reviewer real risk information or remove it.

## Repository layout

```
src/dplan/        the agent: pipeline, quant models, review, validator, assembler
src/tejprep/      splits TEJ exports into one CSV per stock
config/ prompts/  parameters and prompt templates (count as code)
docs/             organizer rules, module specs, runbook, component docs (Traditional Chinese)
tests/            pytest suite for every rule
evaluation/       offline quant backtest tool
results/          final results: data, figures, poster, the 24 submitted D-Plans
```

See [`results/README.md`](results/README.md) for the data files and how to rebuild the charts.

## Running it

```bash
conda activate ai-cup            # Python 3.11+
pip install -r requirements.txt
pytest
python -m dplan.pipeline --date 2026-10-28 --datapack datapack.json   # one trading day
python -m dplan.pipeline --date 2026-10-28 --engine quant ...         # without the LLM review
python scripts/dry_run.py --day1 2026-09-15 --days 10                 # multi-day dry run
```

Real runs need the organizer's DataPack, TEJ exports and an LLM endpoint (Azure OpenAI, or Gemini
on Vertex AI), configured outside the repo. Details: [`docs/runbook.md`](docs/runbook.md) and
[`CLAUDE.md`](CLAUDE.md).

## Team

**Group 2** · Intelligent Information Service Research Lab (IISR), National Central University

Advisor: Prof. Richard Tzong-Han Tsai

郭峻維 · 林詰詠 · 馮宥崴 · 林哲亨

Built for the NCU NLP course final project and the AI CUP 2026 E.SUN Challenge. All portfolios are
virtual; nothing here is investment advice.
