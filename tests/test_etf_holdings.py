"""Active ETF holdings from MoneyDJ: parsing a real page, saving, and loading the newest file."""

from datetime import date
from pathlib import Path

import httpx
import pytest

from conftest import FIXTURES
from dplan.etf_holdings import EtfHoldingsError, download_holdings, parse_moneydj
from dplan.pipeline import load_benchmarks

PAGE = (FIXTURES / "moneydj_00406A_2026-10-15.html").read_text(encoding="utf-8")


def test_parse_keeps_stocks_and_drops_futures() -> None:
    holdings = parse_moneydj(PAGE, "00406A")
    assert holdings.as_of == date(2026, 10, 15)
    assert holdings.weights["2330"] == pytest.approx(0.0945)  # "台積電(2330.TW) 9.45"
    assert not any(t.endswith(".TF") or "FITX" in t for t in holdings.weights)  # 臺股期貨
    assert all(w > 0 for w in holdings.weights.values())  # 0.00% tail rows dropped
    assert sum(holdings.weights.values()) < 1  # without the futures the stocks fit in NAV


def test_page_without_holdings_is_an_error() -> None:
    with pytest.raises(EtfHoldingsError, match="no 資料日期"):
        parse_moneydj("<html>查無資料</html>", "00406A")


def test_download_saves_one_file_per_etf_and_reports_failures(tmp_path: Path) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if "00406A" in str(request.url):
            return httpx.Response(200, text=PAGE)
        return httpx.Response(404)

    client = httpx.Client(transport=httpx.MockTransport(handler))
    done, failed = download_holdings(["00406A", "00999A"], tmp_path, client)
    assert [h.code for h in done] == ["00406A"]
    assert set(failed) == {"00999A"}
    assert (tmp_path / "00406A_2026-10-15.json").is_file()


def test_load_benchmarks_takes_the_newest_file_per_etf(tmp_path: Path) -> None:
    holdings = parse_moneydj(PAGE, "00406A")
    for day in ("2026-10-14", "2026-10-15"):
        older = holdings.model_copy(update={"as_of": date.fromisoformat(day)})
        (tmp_path / f"00406A_{day}.json").write_text(older.model_dump_json(), encoding="utf-8")
    (tmp_path / "etf_list.json").write_text("{}", encoding="utf-8")  # not a holdings file
    [loaded] = load_benchmarks(tmp_path)
    assert loaded.as_of == date(2026, 10, 15)
