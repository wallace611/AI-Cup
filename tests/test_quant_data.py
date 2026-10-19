"""TEJ exports -> panels: formats, units, missing values, conflicts and point-in-time revenue."""

from datetime import date
from pathlib import Path

import numpy as np
import pytest

from dplan.quant.data import (
    ADJUSTED,
    INSTITUTIONAL,
    REVENUE,
    TEJ_DIR,
    UNADJUSTED,
    TejDataError,
    load_tej,
    snapshot_id,
)

ADJ_HEAD = "證券代碼,年月日,最高價(元),最低價(元),收盤價(元)"
RAW_HEAD = "證券代碼\t年月日\t收盤價(元)\t成交值(千元)"
FLOW_HEAD = "證券代碼\t年月日\t外資買賣超市值(百萬)\t投信買賣超市值(百萬)"
REV_HEAD = (
    "證券代碼\t年月\t營收發布日\t單月營收(千元)\t去年單月營收(千元)\t"
    "近 3月累計營收(千元)\t去年近 3月累計營收"
)


def write_export(
    root: Path,
    *,
    adjusted: dict[str, list[str]] | None = None,
    raw: list[str] | None = None,
    flow: list[str] | None = None,
    revenue: list[str] | None = None,
) -> Path:
    """Write files in TEJ's own formats: UTF-8 per stock, UTF-16 tab-separated otherwise."""
    adjusted = adjusted or {
        "2330": ["2330 台積電,20261001,2510,2485,2510", "2330 台積電,20261002,2520,2490,2500"],
        "6488": ["6488 環球晶,20261001,1030,994,1020", "6488 環球晶,20261002,1040,1000,1035"],
    }
    raw = raw or [
        "2330 台積電\t20261001\t2510.0000\t51702445",
        "2330 台積電\t20261002\t2500.0000\t40000000",
        "6488 環球晶\t20261001\t1020.0000\t0",  # no trades: not a usable denominator
        "6488 環球晶\t20261002\t1035.0000\t1200000",
    ]
    flow = flow or [
        "2330 台積電\t20261001\t7758.41\t1495.96",
        "2330 台積電\t20261002\t-120.50\t.",  # "." is TEJ's missing value
        "6488 環球晶\t20261002\t12.30\t-3.10",  # 6488 has no row for 10/01
    ]
    revenue = revenue or [
        "2330 台積電\t202608\t20260910\t514805337\t335771691\t1500000000\t1000000000",
        "2330 台積電\t202609\t20261008\t520000000\t340000000\t1550000000\t1020000000",
        "6488 環球晶\t202609\t.\t.\t.\t.\t.",  # never published: unusable
    ]
    (root / ADJUSTED).mkdir(parents=True)
    for code, rows in adjusted.items():
        text = "\n".join([ADJ_HEAD, *rows]) + "\n"
        (root / ADJUSTED / f"{code}_TEJ20261019125857.csv").write_text(text, encoding="utf-8-sig")
    for folder, head, rows in (
        (UNADJUSTED, RAW_HEAD, raw),
        (INSTITUTIONAL, FLOW_HEAD, flow),
        (REVENUE, REV_HEAD, revenue),
    ):
        (root / folder).mkdir()
        text = "\n".join([head, *rows]) + "\n"
        (root / folder / "20261019010850.csv").write_text(text, encoding="utf-16")
    return root


def test_reads_both_formats_and_converts_units(tmp_path: Path) -> None:
    data = load_tej(write_export(tmp_path))
    assert data.codes == ["2330", "6488"]
    assert [d.date() for d in data.dates] == [date(2026, 10, 1), date(2026, 10, 2)]
    assert data.panels["close_adj"].loc["2026-10-02", "6488"] == 1035
    assert data.panels["amount_twd"].loc["2026-10-01", "2330"] == 51_702_445_000  # x 1,000
    assert data.panels["foreign_net_twd"].loc["2026-10-01", "2330"] == pytest.approx(7_758_410_000)
    assert len(data.files) == 5 and len(snapshot_id(data)) == 64


def test_missing_values_stay_missing(tmp_path: Path) -> None:
    data = load_tej(write_export(tmp_path))
    assert np.isnan(data.panels["amount_twd"].loc["2026-10-01", "6488"])  # 0 traded
    assert np.isnan(data.panels["trust_net_twd"].loc["2026-10-02", "2330"])  # "."
    assert np.isnan(data.panels["foreign_net_twd"].loc["2026-10-01", "6488"])  # no row


def test_revenue_is_used_only_after_publication(tmp_path: Path) -> None:
    data = load_tej(write_export(tmp_path))
    before = data.revenue_as_of(date(2026, 10, 8), date(2026, 10, 7))  # September out on 10/08
    assert before.loc["2330", "period"] == "202608"
    after = data.revenue_as_of(date(2026, 10, 9), date(2026, 10, 8))
    assert after.loc["2330", "period"] == "202609"
    assert "6488" not in after.index  # no publication date: never used


def test_newest_export_wins(tmp_path: Path) -> None:
    root = write_export(tmp_path)
    newer = root / ADJUSTED / "2330_TEJ20261023180000.csv"
    newer.write_text(f"{ADJ_HEAD}\n2330 台積電,20261001,9,9,9\n", encoding="utf-8-sig")
    data = load_tej(root)
    assert data.panels["close_adj"].loc["2026-10-01", "2330"] == 9  # restated history replaces


def test_same_day_with_two_values_is_an_error(tmp_path: Path) -> None:
    root = write_export(
        tmp_path,
        raw=["2330 台積電\t20261001\t2510\t100", "2330 台積電\t20261001\t2600\t100"],
    )
    with pytest.raises(TejDataError, match="different values"):
        load_tej(root)


def test_identical_repeats_are_dropped(tmp_path: Path) -> None:
    rows = ["2330 台積電\t20261001\t2510\t100", "2330 台積電\t20261001\t2510\t100"]
    data = load_tej(write_export(tmp_path, raw=rows))
    assert data.panels["close_raw"].loc["2026-10-01", "2330"] == 2510


def test_changed_column_names_are_an_error(tmp_path: Path) -> None:
    root = write_export(tmp_path)
    path = next((root / INSTITUTIONAL).glob("*.csv"))
    path.write_text("證券代碼\t年月日\t外資買賣超(張)\n", encoding="utf-16")
    with pytest.raises(TejDataError, match="missing columns"):
        load_tej(root)


@pytest.mark.skipif(not (TEJ_DIR / ADJUSTED).exists(), reason="no TEJ export in data/tej")
def test_real_export_loads() -> None:
    data = load_tej()
    assert len(data.codes) == 106
    assert data.dates[0].year == 2021
    close = data.panels["close_adj"]
    for code in data.codes:  # no gaps once a stock is listed (7828 only from 2025)
        assert close[code].loc[close[code].first_valid_index() :].notna().all(), code
