"""Command line: python -m tejprep [--tej-dir data/tej]

Splits every <dataset>.zip in the TEJ folder into one CSV per stock (see tejprep.split) and
prints, per dataset, the rows, the stocks and the last date, so the human can check the export
reaches the last trading day before running the pipeline.
"""

import argparse
import sys
from pathlib import Path

from tejprep.split import PrepError, prepare

DEFAULT_TEJ_DIR = Path(__file__).resolve().parents[2] / "data" / "tej"


def main() -> int:
    parser = argparse.ArgumentParser(prog="python -m tejprep")
    parser.add_argument("--tej-dir", type=Path, default=DEFAULT_TEJ_DIR)
    args = parser.parse_args()
    sys.stdout.reconfigure(errors="backslashreplace")  # type: ignore[union-attr]
    try:
        reports = prepare(args.tej_dir)
    except (PrepError, OSError) as e:
        print(f"error: {e}")
        print("nothing was replaced; the previous files are unchanged")
        return 2
    for r in reports:
        print(f"{r.dataset}: {r.stocks} stocks, {r.rows:,} rows, last date {r.last_date} "
              f"<- {r.source}")  # fmt: skip
    daily = {r.last_date for r in reports if r.last_date and len(r.last_date) == 8}
    if len(daily) > 1:
        print(f"warning: the daily datasets end on different dates: {sorted(daily)}")
    print(f"=> {len(reports)} dataset(s) written to {args.tej_dir}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
