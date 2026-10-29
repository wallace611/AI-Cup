"""Read the TEJ exports in data/tej/ into date x stock panels [code].

Four datasets, one folder each, one file per stock: <folder>/<code>_<folder>.csv, UTF-8 (with
a BOM), comma-separated, column names exactly as TEJ exports them:

    調整股價/2330_調整股價.csv
        證券代碼, 年月日, 最高價(元), 最低價(元), 收盤價(元)
        -> high_adj, low_adj, close_adj
    未調整股價/2330_未調整股價.csv
        證券代碼, 年月日, 收盤價(元), 成交值(千元)
        -> close_raw, amount_twd (x 1,000)
    三大法人買賣超/2330_三大法人買賣超.csv
        證券代碼, 年月日, 外資買賣超市值(百萬), 投信買賣超市值(百萬)
        -> foreign_net_twd, trust_net_twd (x 1,000,000)
    月營收盈餘/2330_月營收盈餘.csv
        證券代碼, 年月, 營收發布日, 單月營收(千元), 去年單月營收(千元),
        近 3月累計營收(千元), 去年近 3月累計營收
        -> rev1, rev1_py, rev3, rev3_py

Rules (docs/spec/BUY-v2.0-EXCEL106.md §2-3):
- Each folder holds exactly one file per stock, with the full history. Adjusted prices are
  restated after every dividend, so a new export replaces the old files, never sits next to
  them: two files for one stock in a folder is an error. Every stock of the adjusted prices must
  have a file in each of the other folders.
- The stock code is the first token of 證券代碼 ("1303 南亞" -> "1303"), kept as a string; it must
  match the code in the file name.
- TEJ writes "." for a missing value; it becomes NaN, never zero. A missing row stays missing.
- A trading value of 0 (no trades that day) is NaN: it cannot be a denominator.
- The same (stock, date) twice with different values is an error; identical repeats are dropped.
- Revenue is used only once published: published_date < T, for a month no later than t's month.
- Every file read is fingerprinted (SHA-256) so that a run can name the exact data it used.
"""

import hashlib
from dataclasses import dataclass, field
from datetime import date
from io import StringIO
from pathlib import Path

import numpy as np
import pandas as pd

from dplan.paths import REPO_ROOT

TEJ_DIR = REPO_ROOT / "data" / "tej"

ADJUSTED = "調整股價"
UNADJUSTED = "未調整股價"
INSTITUTIONAL = "三大法人買賣超"
REVENUE = "月營收盈餘"

# folder -> (TEJ column -> our name, scale applied to the value)
_DAILY_COLUMNS: dict[str, dict[str, tuple[str, float]]] = {
    ADJUSTED: {
        "最高價(元)": ("high_adj", 1.0),
        "最低價(元)": ("low_adj", 1.0),
        "收盤價(元)": ("close_adj", 1.0),
    },
    UNADJUSTED: {
        "收盤價(元)": ("close_raw", 1.0),
        "成交值(千元)": ("amount_twd", 1_000.0),
    },
    INSTITUTIONAL: {
        "外資買賣超市值(百萬)": ("foreign_net_twd", 1_000_000.0),
        "投信買賣超市值(百萬)": ("trust_net_twd", 1_000_000.0),
    },
}
_REVENUE_COLUMNS = {
    "單月營收(千元)": "rev1",
    "去年單月營收(千元)": "rev1_py",
    "近 3月累計營收(千元)": "rev3",
    "去年近 3月累計營收": "rev3_py",
}
DAILY_FIELDS = tuple(name for cols in _DAILY_COLUMNS.values() for name, _ in cols.values())


class TejDataError(Exception):
    """An export is missing, has unexpected columns, or contradicts itself."""


@dataclass(frozen=True)
class SourceFile:
    dataset: str
    path: str  # relative to the repository
    sha256: str


@dataclass
class TejData:
    """Daily panels (index: trading dates, columns: stock codes) plus monthly revenue."""

    panels: dict[str, pd.DataFrame]  # DAILY_FIELDS -> date x code
    revenue: pd.DataFrame  # code, period (YYYYMM), published_date, rev1, rev1_py, rev3, rev3_py
    files: list[SourceFile] = field(default_factory=list)

    @property
    def dates(self) -> pd.DatetimeIndex:
        return self.panels["close_adj"].index

    @property
    def codes(self) -> list[str]:
        return list(self.panels["close_adj"].columns)

    def panel(self, name: str, until: date | None = None) -> pd.DataFrame:
        """One field, optionally cut at `until` (inclusive): no later data can leak in."""
        frame = self.panels[name]
        return frame if until is None else frame.loc[: pd.Timestamp(until)]

    def revenue_as_of(self, trade_date: date, last_close: date) -> pd.DataFrame:
        """Per stock, the latest month known before trade_date (indexed by code).

        Only rows with published_date < trade_date and a month no later than last_close's month;
        the latest month first, then that month's latest publication.
        """
        rev = self.revenue
        known = rev[
            (rev["published_date"] < pd.Timestamp(trade_date))
            & (rev["period"] <= last_close.strftime("%Y%m"))
        ]
        known = known.sort_values(["code", "period", "published_date"])
        return known.groupby("code").tail(1).set_index("code")


# --- Reading -----------------------------------------------------------------------------------


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _stock_files(folder: Path) -> dict[str, Path]:
    """code -> its one file in `folder` (the code is the file name up to the first "_")."""
    if not folder.is_dir():
        raise TejDataError(f"no folder {folder}")
    found: dict[str, list[Path]] = {}
    for path in sorted(folder.glob("*.csv")):
        found.setdefault(path.name.split("_")[0], []).append(path)
    if not found:
        raise TejDataError(f"no export in {folder}")
    twice = {code: [p.name for p in paths] for code, paths in found.items() if len(paths) > 1}
    if twice:
        raise TejDataError(
            f"{folder.name}: more than one file for {twice}; keep only the newest full export"
        )
    return {code: paths[0] for code, paths in found.items()}


def _files_for(folder: Path, codes: list[str]) -> dict[str, Path]:
    files = _stock_files(folder)
    missing = sorted(set(codes) - set(files))
    if missing:
        raise TejDataError(f"{folder.name}: no file for {missing}")
    return {code: files[code] for code in codes}


def _read_table(path: Path) -> pd.DataFrame:
    text = path.read_text(encoding="utf-8-sig")
    frame = pd.read_csv(StringIO(text), sep=",", dtype=str, keep_default_na=False)
    frame.columns = [c.strip() for c in frame.columns]
    return frame.apply(lambda col: col.str.strip())


def _require_columns(frame: pd.DataFrame, required: list[str], path: Path) -> None:
    missing = [c for c in required if c not in frame.columns]
    if missing:
        raise TejDataError(f"{path.name}: missing columns {missing}; has {list(frame.columns)}")


def _numbers(values: pd.Series) -> pd.Series:
    return pd.to_numeric(values.replace({".": None, "": None}), errors="raise")


def _dates(values: pd.Series, path: Path) -> pd.Series:
    parsed = pd.to_datetime(values.replace({".": None, "": None}), format="%Y%m%d", errors="coerce")
    bad = values[parsed.isna() & ~values.isin([".", ""])]
    if not bad.empty:
        raise TejDataError(f"{path.name}: unreadable dates {bad.head(3).tolist()}")
    return parsed


def _daily(frame: pd.DataFrame, columns: dict[str, tuple[str, float]], path: Path) -> pd.DataFrame:
    """Long rows (code, date, fields...) after unit conversion and duplicate checks."""
    _require_columns(frame, ["證券代碼", "年月日", *columns], path)
    out = pd.DataFrame(
        {"code": frame["證券代碼"].str.split().str[0], "date": _dates(frame["年月日"], path)}
    )
    for tej, (name, scale) in columns.items():
        out[name] = _numbers(frame[tej]) * scale
    if out["date"].isna().any():
        raise TejDataError(f"{path.name}: rows without a date")
    duplicated = out[out.duplicated(["code", "date"], keep=False)]
    if not duplicated.empty:
        conflicts = duplicated.drop_duplicates()
        if conflicts.duplicated(["code", "date"], keep=False).any():
            sample = conflicts[["code", "date"]].head(3).values.tolist()
            raise TejDataError(f"{path.name}: same stock and date with different values {sample}")
        out = out.drop_duplicates()
    return out


def _check_code(rows: pd.DataFrame, code: str, path: Path) -> None:
    others = sorted(set(rows["code"]) - {code})
    if others:
        raise TejDataError(f"{path.name}: rows for {others}, but the file name says {code}")


def _read_daily(files: dict[str, Path], dataset: str) -> pd.DataFrame:
    parts = []
    for code, path in files.items():
        rows = _daily(_read_table(path), _DAILY_COLUMNS[dataset], path)
        _check_code(rows, code, path)
        parts.append(rows)
    return pd.concat(parts, ignore_index=True)


def _read_revenue(files: dict[str, Path]) -> pd.DataFrame:
    parts = []
    for code, path in files.items():
        raw = _read_table(path)
        _require_columns(raw, ["證券代碼", "年月", "營收發布日", *_REVENUE_COLUMNS], path)
        rows = pd.DataFrame(
            {
                "code": raw["證券代碼"].str.split().str[0],
                "period": raw["年月"],
                "published_date": _dates(raw["營收發布日"], path),
            }
        )
        for tej, name in _REVENUE_COLUMNS.items():
            rows[name] = _numbers(raw[tej]).astype(float)
        _check_code(rows, code, path)
        parts.append(rows)
    revenue = pd.concat(parts, ignore_index=True)
    # Without a publication date we cannot know when it became public: never use it.
    return revenue[revenue["published_date"].notna()].reset_index(drop=True)


def _wide(long: pd.DataFrame, name: str, dates: pd.DatetimeIndex, codes: list[str]) -> pd.DataFrame:
    frame = long.pivot(index="date", columns="code", values=name)
    return frame.reindex(index=dates, columns=codes).astype(float)


def load_tej(tej_dir: Path = TEJ_DIR, codes: list[str] | None = None) -> TejData:
    """Read every dataset. `codes` restricts the stocks (default: those with adjusted prices).

    The trading dates are those of the adjusted prices; the other daily datasets are aligned to
    them, so a day missing from one dataset is NaN there, never filled from a neighbour.
    """
    files: list[SourceFile] = []

    def note(dataset: str, chosen: dict[str, Path]) -> None:
        for path in chosen.values():
            rel = path.relative_to(REPO_ROOT) if path.is_relative_to(REPO_ROOT) else path
            files.append(SourceFile(dataset, str(rel).replace("\\", "/"), _sha256(path)))

    available = _stock_files(tej_dir / ADJUSTED)
    wanted = sorted(available) if codes is None else sorted(codes)
    missing = sorted(set(wanted) - set(available))
    if missing:
        raise TejDataError(f"no adjusted prices for {missing}")
    chosen = {code: available[code] for code in wanted}
    note(ADJUSTED, chosen)
    adjusted = _read_daily(chosen, ADJUSTED)
    dates = pd.DatetimeIndex(sorted(adjusted["date"].unique()), name="date")

    panels = {
        name: _wide(adjusted, name, dates, wanted) for name, _ in _DAILY_COLUMNS[ADJUSTED].values()
    }
    for dataset in (UNADJUSTED, INSTITUTIONAL):
        chosen = _files_for(tej_dir / dataset, wanted)
        note(dataset, chosen)
        long = _read_daily(chosen, dataset)
        for name, _ in _DAILY_COLUMNS[dataset].values():
            panels[name] = _wide(long, name, dates, wanted)
    # No trades that day: the value is not a usable denominator (spec: denominators must be > 0).
    panels["amount_twd"] = panels["amount_twd"].where(panels["amount_twd"] > 0)

    chosen = _files_for(tej_dir / REVENUE, wanted)
    note(REVENUE, chosen)
    revenue = _read_revenue(chosen)

    return TejData(panels=panels, revenue=revenue, files=files)


def snapshot_id(data: TejData) -> str:
    """One hash over every file read: names the exact data a run used."""
    joined = "\n".join(f"{f.dataset}|{f.path}|{f.sha256}" for f in data.files)
    return hashlib.sha256(joined.encode("utf-8")).hexdigest()


def finite(frame: pd.DataFrame) -> pd.DataFrame:
    """Infinite values (e.g. a ratio with a zero denominator) become NaN."""
    return frame.replace([np.inf, -np.inf], np.nan)
