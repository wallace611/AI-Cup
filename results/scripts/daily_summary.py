"""Build results/data/daily_summary.csv from the per-day artifacts under runs/.

Usage: python results/scripts/daily_summary.py [RUNS_DIR] [OUT_CSV]

Reads, for each trade date T: the submitted D-Plan, portfolio_context.json (holdings, cash,
NAV and T-1 closes the plan was built on) and validation.txt. Values are estimates at T-1
closes before fees and tax; the organizer's system computed the real fills.
"""

import csv
import json
import sys
from pathlib import Path

runs = Path(sys.argv[1] if len(sys.argv) > 1 else "runs")
out = Path(sys.argv[2] if len(sys.argv) > 2 else "results/data/daily_summary.csv")

rows = []
for day in sorted(p for p in runs.iterdir() if p.is_dir() and p.name.startswith("2026-")):
    plan = json.loads(next(day.glob("D-Plan_*.json")).read_text(encoding="utf-8"))
    ctx = json.loads((day / "portfolio_context.json").read_text(encoding="utf-8"))
    nav, cash, px = ctx["prev_nav"], ctx["cash"], ctx["prev_close"]
    held = dict(ctx["holdings"])
    after = dict(held)
    buy_value = sell_value = 0.0
    for o in plan["orders"]:
        value = o["shares"] * px[o["ticker"]]
        if o["side"] == "BUY":
            buy_value += value
            after[o["ticker"]] = after.get(o["ticker"], 0) + o["shares"]
        else:
            sell_value += value
            after[o["ticker"]] = after.get(o["ticker"], 0) - o["shares"]
    after = {k: v for k, v in after.items() if v > 0}
    mv, meta = plan["market_view"], plan["agent_metadata"]
    validation = (day / "validation.txt").read_text(encoding="utf-8").strip().splitlines()
    rows.append({
        "trade_date": plan["trade_date"],
        "prev_nav_twd": nav,
        "holdings_before": len(held),
        "holdings_after": len(after),
        "buy_orders": sum(o["side"] == "BUY" for o in plan["orders"]),
        "sell_orders": sum(o["side"] == "SELL" for o in plan["orders"]),
        "buy_value_twd": round(buy_value),
        "sell_value_twd": round(sell_value),
        "turnover_pct_nav": round((buy_value + sell_value) / nav * 100, 2),
        "est_cash_pct_after": round((cash - buy_value + sell_value) / nav * 100, 2),
        "max_weight_pct_after": round(max(s * px[t] for t, s in after.items()) / nav * 100, 2),
        "regime": mv["regime"],
        "stance": mv["stance"],
        "net_exposure_intent": mv["posture"]["net_exposure_intent"],
        "validator": validation[0] if validation else "",
        "llm_input_tokens": meta.get("input_tokens", 0),
        "llm_output_tokens": meta.get("output_tokens", 0),
        "code_version": meta["code_version"],
    })

out.parent.mkdir(parents=True, exist_ok=True)
with out.open("w", newline="", encoding="utf-8") as f:
    w = csv.DictWriter(f, fieldnames=list(rows[0]))
    w.writeheader()
    w.writerows(rows)
print(f"{len(rows)} days -> {out}")
