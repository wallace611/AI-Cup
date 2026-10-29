"""Split TEJ exports into one file per stock (standard library only).

TEJ's special export puts every stock of a dataset into one CSV (UTF-16, tab-separated), sent as
a ZIP. Every day the newest exports are dropped into data/tej/ as <dataset>.zip; prepare() turns
each into data/tej/<dataset>/<code>_<dataset>.csv (UTF-8 with a BOM, comma-separated), the
format dplan.quant.data reads. The cells are copied as text, so no value changes precision.

    data/tej/調整股價.zip  ->  data/tej/調整股價/1303_調整股價.csv, 1504_調整股價.csv, ...

A dataset folder is always replaced as a whole, never merged: an export is a full history and
adjusted prices are restated after every dividend, so old and new files must not mix. Every ZIP
is first split into a staging folder and read back; only when all of them pass are the old
folders swapped out. On any error the existing folders are left untouched.
"""

import csv
import io
import re
import shutil
import zipfile
from dataclasses import dataclass
from pathlib import Path

CODE_COLUMNS = ("證券代碼", "股票代號", "股票代碼", "證券代號")
DATE_COLUMNS = ("年月日", "年月")  # the first one present is reported as the last date
_CODE = re.compile(r"[0-9A-Za-z]+")


class PrepError(Exception):
    """An export cannot be split: unreadable, inconsistent, or not what a TEJ export looks like."""


@dataclass(frozen=True)
class DatasetReport:
    dataset: str
    source: str  # the ZIP (and the CSV inside it)
    rows: int
    stocks: int
    last_date: str | None  # the largest value of 年月日 (or 年月)


# --- Reading -------------------------------------------------------------------------------------


def decode_text(data: bytes, name: str) -> str:
    """UTF-16 (TEJ's own), UTF-8 or CP950 (common in Taiwan)."""
    if data.startswith((b"\xff\xfe", b"\xfe\xff")):
        return data.decode("utf-16")
    for encoding in ("utf-8-sig", "cp950"):
        try:
            return data.decode(encoding)
        except UnicodeDecodeError:
            continue
    raise PrepError(f"{name}: unknown text encoding (expected UTF-16, UTF-8 or CP950)")


def read_zip(path: Path) -> tuple[str, str]:
    """The text of the one CSV inside the ZIP, and its name."""
    with zipfile.ZipFile(path) as archive:
        members = [
            m for m in archive.infolist() if not m.is_dir() and m.filename.lower().endswith(".csv")
        ]
        if len(members) != 1:
            raise PrepError(f"{path.name}: needs exactly one CSV inside, has {len(members)}")
        return decode_text(archive.read(members[0]), path.name), members[0].filename


def split_text(text: str, name: str) -> tuple[list[str], dict[str, list[list[str]]]]:
    """The header and the rows grouped by stock code ("2330 台積電" -> "2330")."""
    sample = text[:65536]
    if not sample.strip():
        raise PrepError(f"{name}: no data")
    first = sample.splitlines()[0]
    if "\t" in first:  # TEJ's special export: a .csv that is tab-separated
        delimiter = "\t"
    else:
        try:
            delimiter = csv.Sniffer().sniff(sample, delimiters=",;").delimiter
        except csv.Error as e:
            raise PrepError(f"{name}: cannot tell the column separator") from e
    reader = csv.reader(io.StringIO(text, newline=""), delimiter=delimiter, strict=True)
    header = next(reader)
    code_columns = [i for i, v in enumerate(header) if v.strip() in CODE_COLUMNS]
    if len(code_columns) != 1:
        raise PrepError(f"{name}: no single stock code column in {header}")
    column = code_columns[0]
    groups: dict[str, list[list[str]]] = {}
    for row in reader:
        if not row or all(not v.strip() for v in row):
            continue
        if len(row) != len(header):
            raise PrepError(
                f"{name}: line {reader.line_num} has {len(row)} fields, the header {len(header)}"
            )
        parts = row[column].split(maxsplit=1)
        if not parts or not _CODE.fullmatch(parts[0]):
            raise PrepError(f"{name}: line {reader.line_num} has no valid stock code")
        groups.setdefault(parts[0], []).append(row)
    if not groups:
        raise PrepError(f"{name}: a header but no rows")
    return header, groups


def _last_date(header: list[str], groups: dict[str, list[list[str]]]) -> str | None:
    for column in DATE_COLUMNS:
        if column in header:
            i = header.index(column)
            values = [row[i].strip() for rows in groups.values() for row in rows if row[i].strip()]
            return max(values) if values else None
    return None


# --- Writing -----------------------------------------------------------------------------------


def _write_dataset(
    folder: Path, dataset: str, header: list[str], groups: dict[str, list[list[str]]]
) -> None:
    """One file per stock, each read back and compared with what was meant to be written."""
    folder.mkdir(parents=True)
    for code, rows in sorted(groups.items()):
        target = folder / f"{code}_{dataset}.csv"
        # UTF-8 with a BOM so Excel shows the Chinese; cells written as the original text.
        with target.open("x", encoding="utf-8-sig", newline="") as stream:
            writer = csv.writer(stream, lineterminator="\r\n")
            writer.writerow(header)
            writer.writerows(rows)
        with target.open(encoding="utf-8-sig", newline="") as stream:
            if list(csv.reader(stream, strict=True)) != [header, *rows]:
                raise PrepError(f"{target}: the written file does not read back the same")


def prepare(tej_dir: Path) -> list[DatasetReport]:
    """Split every <dataset>.zip in `tej_dir` into `tej_dir`/<dataset>/, replacing the folder.

    The ZIPs are kept (a re-run gives the same files). Raises PrepError with nothing replaced
    when any ZIP cannot be split.
    """
    zips = sorted(tej_dir.glob("*.zip"))
    if not zips:
        raise PrepError(f"no .zip in {tej_dir}")
    staged: list[tuple[str, Path]] = []
    reports = []
    try:
        for path in zips:
            dataset = path.stem
            text, member = read_zip(path)
            header, groups = split_text(text, f"{path.name}/{member}")
            stage = tej_dir / f".{dataset}.new"
            if stage.exists():
                shutil.rmtree(stage)  # left over from a run that stopped halfway
            _write_dataset(stage, dataset, header, groups)
            staged.append((dataset, stage))
            reports.append(
                DatasetReport(
                    dataset=dataset,
                    source=f"{path.name} ({member})",
                    rows=sum(len(rows) for rows in groups.values()),
                    stocks=len(groups),
                    last_date=_last_date(header, groups),
                )
            )
    except Exception:
        for _, stage in staged:
            shutil.rmtree(stage, ignore_errors=True)
        raise

    # Everything is split and checked: swap the folders in.
    for dataset, stage in staged:
        target, old = tej_dir / dataset, tej_dir / f".{dataset}.old"
        if old.exists():
            shutil.rmtree(old)
        if target.exists():
            target.rename(old)
        stage.rename(target)
        shutil.rmtree(old, ignore_errors=True)
    return reports
