"""How to call dplan.news: the news API's batches for a trade date -> runs/<T>/ files."""

import json
from datetime import date
from pathlib import Path

from dplan.news import cutoff_dates, fetch_news
from dplan.review import news_by_stock
from dplan.settings import load_settings

# 1. The trade date and its cutoff dates: news from the previous trading day to T-1 22:00
trade_date = date(2026, 10, 27)
print(cutoff_dates(trade_date))  # Friday, Saturday and Sunday

# 2. Download them into a folder (the pipeline uses runs/<T>/; here a scratch folder).
#    use_latest=True (pipeline: --news-latest) also takes the API's latest batch when the date
#    query does not list it, if that batch ends on one of the cutoff dates above
use_latest = True
out_dir = Path("runs/demo_news") / trade_date.isoformat()
out_dir.mkdir(parents=True, exist_ok=True)
result = fetch_news(
    trade_date, out_dir, api_url=load_settings().news.api_url, use_latest=use_latest
)

# 3. What came back: facts, sources, dates without a batch, items dropped by the checks
print(result.observations, "facts from", result.sources, "sources")
print("missing:", result.missing_dates, "dropped:", result.dropped)
print("latest batch ends:", result.latest_window_end, "used for:", result.from_latest)

# 4. The files the review stage reads: observations.json, sources.json, news_links.json
#    (written only when there are facts; the API has batches from cutoff 2026-09-23 on)
if result.observations:
    links = json.loads((out_dir / "news_links.json").read_text(encoding="utf-8"))
    print(news_by_stock(links).get("2330"))  # news naming TSMC
else:
    print("no news for", trade_date)
