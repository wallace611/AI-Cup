"""Write results/data/benchmark_returns.csv (and rebuild the charts). Same inputs as benchmark_charts.py."""
import csv, os, runpy
HERE = os.path.dirname(os.path.abspath(__file__))
g = runpy.run_path(os.path.join(HERE, "benchmark_charts.py"))  # rebuilds the charts too (same output)
D, dates, ours, pool, taiex, etf, series, mkt = g["D"], g["dates"], g["ours"], g["pool"], g["taiex"], g["etf"], g["series"], g["mkt_px"]
TR = [106465.02,106591.78,108763.96,107221.75,104547.47,103873.24,100144.27,99315.03,96137.37,91806.06,96338.50,98767.01,102340.20,99645.62,100994.32,94901.06,92708.97,92953.39,88864.72,83329.36,85129.92,92785.74,88329.61,90541.31]
ex = D.index("11-17")
out = os.path.join(HERE, "..", "data", "benchmark_returns.csv")
with open(out, "w", newline="", encoding="utf-8-sig") as f:
    w = csv.writer(f)
    w.writerow(["# Sources: our_nav_twd = organizer DataPack account.nav_tradable (runs/<T>/datapack.json, as_of_date = this date; 10/22 = initial capital); "
                "ETF *_nav = issuer daily NAV via MoneyDJ (Basic0003), used for the returns; ETF *_close = TWSE STOCK_DAY market close (MoneyDJ shows the same), for reference; ex-dividend 2026-11-17 (00980A 0.688, 00982A 0.78; 00992A none in period); "
                "taiex_close = TWSE MI_5MINS_HIST; taiex_total_return_index = TWSE MFI94U; pool_index = equal-weight buy-and-hold of the 106 research-pool stocks from TEJ adjusted closes in runs/<T+1>/quant/buy_signals.csv, 10/22 = 1000; "
                "*_cumret_pct = cumulative total return since 10/22 close, dividends added back (not reinvested)"])
    hdr = ["date", "our_nav_twd", "00980A_nav", "00980A_close", "00980A_dividend", "00982A_nav", "00982A_close", "00982A_dividend", "00992A_nav", "00992A_close", "00992A_dividend",
           "taiex_close", "taiex_total_return_index", "pool_index",
           "ours_cumret_pct", "00980A_cumret_pct", "00982A_cumret_pct", "00992A_cumret_pct", "taiex_cumret_pct", "pool_cumret_pct"]
    w.writerow(hdr)
    for i, d in enumerate(dates):
        row = [d, round(ours[d], 2)]
        for k in ("00980A", "00982A", "00992A"):
            px, dv = etf[k]
            row += [px[i], mkt[k][i], dv if (i == ex and dv) else ""]
        row += [taiex[i], TR[i], round(pool[d] * 1000, 2)]
        row += [round(series[k][i], 3) for k in ("Ours", "00980A", "00982A", "00992A", "TAIEX", "Research pool")]
        w.writerow(row)
print(open(out, encoding="utf-8-sig").read()[-700:])
