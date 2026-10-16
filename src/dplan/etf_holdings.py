"""Download the active ETFs' holdings for the Active Share check [code].

Issuers publish each active ETF's portfolio daily on their own sites, each in its own format.
MoneyDJ republishes all of them on one page layout, so this module reads that page:

    https://www.moneydj.com/ETF/X/Basic/Basic0007B.xdjhtm?etfid=<code>.TW

The page only shows the latest published holdings: there is no history. In the competition that
is what we want (the day's latest holdings); a dry run of a past date also gets today's latest
holdings, so its Active Share is only indicative.

Only stocks count ("前 15 大持股個股"): futures and other non-stock rows are dropped. Foreign
stocks are kept with their MoneyDJ code (e.g. NVDA.US); they never match our tickers. Files go
to data/active_etfs/<code>_<as_of>.json, the format of core.active_share.EtfHoldings.

    python -m dplan.etf_holdings          # download every ETF in data/active_etfs/etf_list.json
"""

import json
import re
import sys
from collections.abc import Iterable
from datetime import date, datetime
from pathlib import Path

import httpx

from dplan.core.active_share import EtfHoldings
from dplan.paths import REPO_ROOT

ETF_DIR = REPO_ROOT / "data" / "active_etfs"
ETF_LIST_PATH = ETF_DIR / "etf_list.json"
MONEYDJ_URL = "https://www.moneydj.com/ETF/X/Basic/Basic0007B.xdjhtm?etfid={code}.TW"

_DATE = re.compile(r"資料日期：(\d{4}/\d{2}/\d{2})")
# A holding row: <td>name(CODE.MARKET)</td><td>weight %</td>, the name possibly inside a link.
_ROW = re.compile(
    r"<td[^>]*>\s*(?:<a[^>]*>)?\s*[^<]*?\(([^()<>]+)\)\s*(?:</a>)?\s*</td>\s*"
    r"<td[^>]*>\s*([\d.,]+)\s*</td>"
)
_NON_STOCK_SUFFIXES = (".TF",)  # futures


class EtfHoldingsError(Exception):
    """A holdings page is missing, empty or not in the expected layout."""


def etf_codes(path: Path = ETF_LIST_PATH) -> list[str]:
    with path.open(encoding="utf-8") as f:
        return [etf["code"] for etf in json.load(f)["etfs"]]


def _ticker(code: str) -> str:
    """2330.TW -> 2330 (our ticker format); foreign codes stay as they are."""
    return code.split(".")[0] if code.endswith(".TW") else code


def parse_moneydj(html: str, code: str) -> EtfHoldings:
    found = _DATE.search(html)
    if not found:
        raise EtfHoldingsError(f"{code}: no 資料日期 on the holdings page")
    weights: dict[str, float] = {}
    for raw_code, percent in _ROW.findall(html):
        weight = float(percent.replace(",", "")) / 100
        if raw_code.endswith(_NON_STOCK_SUFFIXES) or weight == 0:  # 0.00%: a tiny tail position
            continue
        ticker = _ticker(raw_code.strip())
        weights[ticker] = weights.get(ticker, 0.0) + weight
    if not weights:
        raise EtfHoldingsError(f"{code}: no stock holdings found on the page")
    as_of = datetime.strptime(found.group(1), "%Y/%m/%d").date()
    return EtfHoldings(code=code, as_of=as_of, weights=weights)


def holdings_path(holdings: EtfHoldings, out_dir: Path = ETF_DIR) -> Path:
    return out_dir / f"{holdings.code}_{holdings.as_of.isoformat()}.json"


def download_holdings(
    codes: Iterable[str],
    out_dir: Path = ETF_DIR,
    client: httpx.Client | None = None,
) -> tuple[list[EtfHoldings], dict[str, str]]:
    """Fetch and save every ETF. Returns the holdings and {code: error} for the failures."""
    http = client or httpx.Client(
        timeout=30, follow_redirects=True, headers={"User-Agent": "Mozilla/5.0"}
    )
    done: list[EtfHoldings] = []
    failed: dict[str, str] = {}
    try:
        for code in codes:
            try:
                response = http.get(MONEYDJ_URL.format(code=code))
                response.raise_for_status()
                holdings = parse_moneydj(response.text, code)
            except (httpx.HTTPError, EtfHoldingsError, ValueError) as e:
                failed[code] = str(e)
                continue
            holdings_path(holdings, out_dir).write_text(
                holdings.model_dump_json(indent=2), encoding="utf-8"
            )
            done.append(holdings)
    finally:
        if client is None:
            http.close()
    return done, failed


def oldest_as_of(holdings: Iterable[EtfHoldings]) -> date | None:
    return min((h.as_of for h in holdings), default=None)


def main() -> int:
    sys.stdout.reconfigure(errors="backslashreplace")  # type: ignore[union-attr]
    done, failed = download_holdings(etf_codes())
    for h in done:
        ours = sum(1 for t in h.weights if t.isdigit())
        print(f"{h.code} as of {h.as_of}: {len(h.weights)} stocks ({ours} Taiwan)")
    for code, error in failed.items():
        print(f"FAILED {code}: {error}")
    return 2 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
