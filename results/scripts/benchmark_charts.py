"""Rebuild results/figures/benchmark_{returns,excess}.{png,pdf}.

Usage: RUNS_DIR=runs python results/scripts/benchmark_charts.py (needs the runs/ artifacts and the Inter font).
"""
import csv, glob, json, os
import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib import font_manager as fm

for f in fm.findSystemFonts():
    if "Inter" in f: fm.fontManager.addfont(f)
plt.rcParams.update({"font.family": "Inter", "font.size": 11, "pdf.fonttype": 42})

BLUE, TXT, SUB, GRID = "#2878D8", "#1F1F1F", "#555555", "#E6E6E6"
RUNS = os.environ.get("RUNS_DIR", "runs")  # per-day artifacts, not in git
days = sorted(d for d in os.listdir(RUNS) if d.startswith("2026-"))
# Ours: DataPack NAV, keyed by its as_of_date
ours = {"2026-10-22": 1e9}
for d in days[1:]:
    p = json.load(open(f"{RUNS}/{d}/datapack.json"))
    ours[p["as_of_date"]] = p["account"]["nav_tradable"]
dates = sorted(ours)  # 10/22 .. 11/26
# Pool: equal-weight buy-and-hold of the 106 from 10/22; file for day T holds T-1 closes
pool = {}
base = None
for i, d in enumerate(days):
    rows = {r["code"]: float(r["close_adj"]) for r in csv.DictReader(open(f"{RUNS}/{d}/quant/buy_signals.csv", encoding="utf-8-sig"))}
    base = base or rows
    pool[dates[i]] = sum(rows[c] / base[c] for c in base) / len(base)
# TWSE closes (TAIEX and ETFs), read from www.twse.com.tw
D = ["10-22","10-27","10-28","10-29","10-30","11-02","11-03","11-04","11-05","11-06","11-09","11-10","11-11","11-12","11-13","11-16","11-17","11-18","11-19","11-20","11-23","11-24","11-25","11-26"]
taiex = [46041.43,46096.23,47035.58,46368.33,45211.83,44920.14,43307.54,42948.91,41574.72,39701.64,41661.70,42711.92,44257.15,43091.87,43675.12,41040.08,40092.11,40194.91,38426.89,36033.29,36811.89,40122.35,38195.43,39151.81]
etf = {
 "00980A": ([23.75,23.50,24.38,23.84,22.91,22.79,21.55,21.38,20.03,18.85,20.05,20.88,21.63,20.72,21.00,19.47,17.91,18.02,16.80,15.50,16.25,17.87,16.76,17.94], 0.688),
 "00982A": ([21.45,21.14,22.00,21.58,20.66,20.65,19.36,19.08,17.78,16.69,17.94,18.79,19.50,18.86,19.46,17.89,16.31,16.50,15.11,13.76,14.70,16.17,14.88,15.96], 0.78),
 "00992A": ([16.93,16.45,17.24,16.63,15.81,15.84,14.75,14.74,13.57,12.62,13.58,14.42,15.13,14.36,14.68,13.33,12.58,12.85,11.65,10.56,11.29,12.41,11.66,12.73], 0.0),
}
assert [d[5:] for d in dates] == D, dates
import sys; sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from benchmark_navdata import NAV, MKT
for k in MKT: assert MKT[k] == etf[k][0], k  # MoneyDJ market price == TWSE close
mkt_px = {k: etf[k][0] for k in etf}
etf = {k: (NAV[k], etf[k][1]) for k in etf}  # proposal: compare on NAV total return
ex = D.index("11-17")  # ex-dividend date of 00980A and 00982A
def pct(xs): return [(x / xs[0] - 1) * 100 for x in xs]
series = {"Ours": pct([ours[d] for d in dates]), "TAIEX": pct(taiex),
          "Research pool": [(pool[d] - 1) * 100 for d in dates]}
for k, (px, dv) in etf.items():
    series[k] = [((p + (dv if i >= ex else 0)) / px[0] - 1) * 100 for i, p in enumerate(px)]
end = {k: v[-1] for k, v in series.items()}
print({k: round(v, 2) for k, v in end.items()})
style = {"TAIEX": ("#4A4A4A", (0, (4, 3)), 1.6), "00980A": ("#8C8C82", "-", 1.5),
         "00982A": ("#A8A89C", "-", 1.5), "00992A": ("#6E6E66", "-", 1.5),
         "Research pool": ("#C9C9BC", "-", 2.2)}
X = list(range(len(D)))
ticks = [0, 4, 6, 9, 12, 15, 18, 21, 23]
lab = lambda i: f"{int(D[i][:2])}/{int(D[i][3:])}"
out = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "figures", "")

# ---- Figure 1: cumulative return paths ----
fig, ax = plt.subplots(figsize=(10, 6.6), dpi=100)
fig.subplots_adjust(left=0.08, right=0.80, top=0.80, bottom=0.08)
for k, (c, ls, lw) in style.items():
    ax.plot(X, series[k], color=c, ls=ls, lw=lw, zorder=2)
ax.plot(X, series["Ours"], color=BLUE, lw=2.6, marker="o", ms=4.5, zorder=3)
ax.axhline(0, color="#888", lw=1, ls=(0, (3, 3)), zorder=1)
ax.axvline(12, color="#BBB", lw=0.9, ls=(0, (3, 3)))
ax.text(12.2, 6.2, "11/12: core 2330 24% + cash 3%", color=SUB, fontsize=10, va="bottom")
ax.axvline(1, color="#BBB", lw=0.9, ls=(0, (3, 3)))
ax.text(1.2, 6.2, "Cash 15-24%", color=SUB, fontsize=10, va="bottom")
# right-edge labels, nudged apart
order = sorted(end, key=lambda k: -end[k])
ys, last = {}, None
for k in order:
    y = end[k] if last is None else min(end[k], last - 1.45)
    ys[k] = last = y
for k in order:
    is_us = k == "Ours"
    ax.text(len(X) - 0.6, ys[k], f"{k}  {end[k]:+.1f}%", va="center", fontsize=11,
            color=TXT if is_us or k == "TAIEX" else SUB, fontweight="bold" if is_us else "normal")
ax.set_xlim(-0.3, len(X) - 0.7)
ax.set_ylim(-38, 8)
ax.set_xticks(ticks, [lab(i) for i in ticks])
ax.yaxis.set_major_formatter(lambda v, _: f"{v:+.0f}%" if v else "0%")
ax.grid(axis="y", color=GRID, lw=1)
for s in ("top", "right", "left"): ax.spines[s].set_visible(False)
ax.spines["bottom"].set_color("#999")
ax.tick_params(colors=SUB, length=0, labelsize=11)
fig.text(0.045, 0.94, "We beat all three active ETFs, but not the market", fontsize=17, fontweight="bold", color=TXT)
fig.text(0.045, 0.895, "Cumulative total return from 10/22 (dividends added back); ETFs on daily NAV, the proposal baseline",
         fontsize=11, color=SUB)
fig.text(0.045, 0.855, "At the 11/26 close: ours -19.5% (net of all fees and tax) vs. ETFs -21.5% to -25.3%; TAIEX -15.0%",
         fontsize=11, color=SUB)
fig.text(0.045, 0.015, "Sources: organizer DataPack (our NAV); issuer NAV via MoneyDJ (ETFs); TWSE (TAIEX; total return index also -15.0%); TEJ (pool, no costs)",
         fontsize=8.5, color="#888")
for ext in ("png", "pdf"):
    fig.savefig(out + f"benchmark_returns.{ext}", dpi=300, facecolor="white")
plt.close(fig)

# ---- Figure 2: excess return bars ----
bench = ["00992A", "Research pool", "00982A", "00980A", "TAIEX"]
exc = [end["Ours"] - end[b] for b in bench]
names = {"Research pool": "Research pool (106, EW)", "TAIEX": "TAIEX (market)"}
fig, ax = plt.subplots(figsize=(10, 4.6), dpi=100)
fig.subplots_adjust(left=0.24, right=0.93, top=0.72, bottom=0.10)
yy = list(range(len(bench)))[::-1]
cols = [BLUE if e > 0 else "#B5B5A8" for e in exc]
ax.barh(yy, exc, color=cols, height=0.62, zorder=2)
for y, e in zip(yy, exc):
    ax.text(e + (0.15 if e > 0 else -0.15), y, f"{e:+.1f} pp", va="center",
            ha="left" if e > 0 else "right", fontsize=12, fontweight="bold",
            color=BLUE if e > 0 else SUB)
ax.set_yticks(yy, [names.get(b, b + " (active ETF)") for b in bench])
ax.axvline(0, color="#777", lw=1.2, zorder=3)
ax.set_xlim(-6.5, 7)
ax.xaxis.set_major_formatter(lambda v, _: f"{v:+.0f}" if v else "0")
ax.grid(axis="x", color=GRID, lw=1, zorder=0)
for s in ("top", "right", "left", "bottom"): ax.spines[s].set_visible(False)
ax.tick_params(colors=TXT, length=0, labelsize=11.5)
fig.text(0.045, 0.91, "Ahead of every active ETF; 4.6 points behind the market", fontsize=17, fontweight="bold", color=TXT)
fig.text(0.045, 0.835, "Our return minus each benchmark's, 10/22 to 11/26 close (percentage points). One official run, no seeds:",
         fontsize=11, color=SUB)
fig.text(0.045, 0.785, "the proposal's test (excess > across-seed SD) cannot be checked.", fontsize=11, color=SUB)
for ext in ("png", "pdf"):
    fig.savefig(out + f"benchmark_excess.{ext}", dpi=300, facecolor="white")
