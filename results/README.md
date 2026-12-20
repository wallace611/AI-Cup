# Results: preliminary round (10/27 to 11/27/2026)

Final outputs of the official run, as used on the poster.

| Path | What it is |
|---|---|
| `poster/poster_en.pdf` | The A1 poster (English); `poster_en_preview.png` is a preview |
| `data/benchmark_returns.csv` | Daily NAV and cumulative total return, 10/22 to 11/26 close: ours, the three active ETFs (00980A, 00982A, 00992A), TAIEX and the 106-stock research pool. Sources are in the file's first line |
| `data/daily_summary.csv` | One row per trade date: holdings, buy/sell orders and values, turnover, estimated cash after orders, largest weight, market regime, Validator result, LLM tokens, `code_version` |
| `dplans/` | The 24 D-Plans exactly as submitted |
| `figures/` | Charts: `benchmark_returns` and `benchmark_excess` (png + pdf), `pipeline`, `turnover`, `nav` |
| `scripts/` | Code that produced the data and charts |

## Notes on the numbers

- **Our NAV** is the organizer DataPack's `account.nav_tradable`, net of all fees and tax.
- **Active ETFs** use the issuer's daily NAV (MoneyDJ), with the 11/17 dividends added back
  (00980A NT$0.688, 00982A NT$0.78).
- **TAIEX** is the TWSE close; the total return index gives the same −15.0%.
- **Research pool** is an equal-weight buy-and-hold of the 106 stocks from TEJ adjusted closes,
  with no costs.
- `daily_summary.csv` values are estimates at T-1 closes before fees; the organizer computed the
  real fills.
- One official run, no repeated seeds: differences of a few points may be within run-to-run noise.

## Rebuilding

The scripts read the per-day artifacts in `runs/`, which are not in git (they contain the
organizer's account files).

```bash
pip install matplotlib                                  # charts also use the Inter font
python results/scripts/daily_summary.py runs results/data/daily_summary.csv
RUNS_DIR=runs python results/scripts/benchmark_export.py   # CSV + benchmark charts
```

The ETF, TAIEX and total-return prices are typed into `benchmark_charts.py` and
`benchmark_navdata.py`, so the scripts need no network access.
