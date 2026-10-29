"""tejprep: TEJ ZIP exports -> one CSV per stock, replaced as a whole, nothing touched on error."""

import zipfile
from pathlib import Path

import pytest

from dplan.quant.data import load_tej
from tejprep import PrepError, prepare

EXPORTS = {
    "調整股價": [
        "證券代碼\t年月日\t最高價(元)\t最低價(元)\t收盤價(元)",
        "2330 台積電\t20261001\t2510.0000\t2485.0000\t2510.0000",
        "6488 環球晶\t20261001\t1030.0000\t994.0000\t1020.0000",
    ],
    "未調整股價": [
        "證券代碼\t年月日\t收盤價(元)\t成交值(千元)",
        "2330 台積電\t20261001\t2510.0000\t51702445",
        "6488 環球晶\t20261001\t1020.0000\t1200000",
    ],
    "三大法人買賣超": [
        "證券代碼\t年月日\t外資買賣超市值(百萬)\t投信買賣超市值(百萬)",
        "2330 台積電\t20261001\t7758.41\t1495.96",
        "6488 環球晶\t20261001\t12.30\t-3.10",
    ],
    "月營收盈餘": [
        "證券代碼\t年月\t營收發布日\t單月營收(千元)\t去年單月營收(千元)\t"
        "近 3月累計營收(千元)\t去年近 3月累計營收",
        "2330 台積電\t202608  \t20260910\t514805337\t335771691\t1500000000\t1000000000",
        "6488 環球晶\t202608  \t20260910\t6000000\t5000000\t18000000\t15000000",
    ],
}


def write_zip(folder: Path, dataset: str, lines: list[str]) -> None:
    """TEJ's special export: one UTF-16, tab-separated CSV in a ZIP named after the dataset."""
    with zipfile.ZipFile(folder / f"{dataset}.zip", "w") as archive:
        archive.writestr("20261024101330.csv", ("\r\n".join(lines) + "\r\n").encode("utf-16"))


@pytest.fixture
def tej(tmp_path: Path) -> Path:
    for dataset, lines in EXPORTS.items():
        write_zip(tmp_path, dataset, lines)
    return tmp_path


def test_each_export_becomes_one_file_per_stock_that_dplan_reads(tej: Path) -> None:
    reports = prepare(tej)
    assert {r.dataset: (r.stocks, r.rows) for r in reports} == dict.fromkeys(EXPORTS, (2, 2))
    assert {r.dataset: r.last_date for r in reports}["調整股價"] == "20261001"
    path = tej / "調整股價" / "2330_調整股價.csv"
    assert path.read_bytes().startswith(b"\xef\xbb\xbf")  # UTF-8 with a BOM
    lines = path.read_text(encoding="utf-8-sig").splitlines()
    assert lines == ["證券代碼,年月日,最高價(元),最低價(元),收盤價(元)",
                     "2330 台積電,20261001,2510.0000,2485.0000,2510.0000"]  # fmt: skip
    data = load_tej(tej)
    assert data.codes == ["2330", "6488"] and data.panels["close_adj"].iloc[0, 0] == 2510


def test_a_new_export_replaces_the_whole_folder(tej: Path) -> None:
    stale = tej / "調整股價" / "9999_調整股價.csv"  # a stock no longer in the export
    stale.parent.mkdir()
    stale.write_text("old", encoding="utf-8")
    prepare(tej)
    assert not stale.exists()
    assert sorted(p.name for p in (tej / "調整股價").iterdir()) == [
        "2330_調整股價.csv", "6488_調整股價.csv",
    ]  # fmt: skip
    assert not list(tej.glob(".*"))  # no staging folders left behind


def test_a_bad_export_leaves_every_folder_as_it_was(tej: Path) -> None:
    prepare(tej)
    before = (tej / "調整股價" / "2330_調整股價.csv").read_bytes()
    bad = [*EXPORTS["月營收盈餘"], "8358 金居\t202608"]  # a row with too few fields
    write_zip(tej, "月營收盈餘", bad)
    write_zip(tej, "調整股價", [*EXPORTS["調整股價"][:1], "2330 台積電\t20261002\t9\t9\t9"])
    with pytest.raises(PrepError, match="fields"):
        prepare(tej)
    assert (tej / "調整股價" / "2330_調整股價.csv").read_bytes() == before  # not replaced
    assert not list(tej.glob(".*"))


def test_a_zip_must_hold_exactly_one_csv(tmp_path: Path) -> None:
    with zipfile.ZipFile(tmp_path / "調整股價.zip", "w") as archive:
        archive.writestr("a.csv", "x")
        archive.writestr("b.csv", "y")
    with pytest.raises(PrepError, match="exactly one CSV"):
        prepare(tmp_path)


def test_no_zip_is_an_error(tmp_path: Path) -> None:
    with pytest.raises(PrepError, match="no .zip"):
        prepare(tmp_path)
