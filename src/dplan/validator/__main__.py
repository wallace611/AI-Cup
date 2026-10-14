"""Command line: python -m dplan.validator <D-Plan file or glob> [...] [--context ctx.json]

Without --context only the document is checked. With --context (the T-1 portfolio state:
prev_nav, cash, holdings, prev_close) the portfolio rules run too.

Exit code: 0 = clean, 1 = warnings only, 2 = at least one REJECT or an unusable context.
"""

import argparse
import glob
import sys
from pathlib import Path

from dplan.core.simulate import MissingPriceError
from dplan.models import load_portfolio_context
from dplan.validator import validate_file


def expand(patterns: list[str]) -> list[Path]:
    """Expand wildcards ourselves: cmd.exe and PowerShell pass `*.json` through literally.

    A pattern that matches nothing is kept as is, so it is reported as an unreadable file.
    """
    paths: list[Path] = []
    for pattern in patterns:
        matches = sorted(glob.glob(pattern)) if glob.has_magic(pattern) else []
        paths += [Path(m) for m in matches] or [Path(pattern)]
    return paths


def main() -> int:
    parser = argparse.ArgumentParser(prog="python -m dplan.validator")
    parser.add_argument("files", nargs="+", help="D-Plan JSON file(s); wildcards are allowed")
    parser.add_argument("--context", type=Path, help="portfolio context JSON (T-1 state)")
    parser.add_argument("--skip", nargs="*", default=[], help="rule ids to skip")
    args = parser.parse_args()

    # Windows consoles may not encode Chinese text in messages; never crash on printing.
    sys.stdout.reconfigure(errors="backslashreplace")  # type: ignore[union-attr]

    context = load_portfolio_context(args.context) if args.context else None
    worst = 0
    for path in expand(args.files):
        print(f"== {path}")
        try:
            report = validate_file(path, context=context, skip=args.skip)
        except MissingPriceError as e:
            print(f"CONTEXT ERROR: {e}")
            worst = 2
            continue
        print(report.summary())
        worst = max(worst, 0 if report.clean else (1 if report.ok else 2))
    return worst


if __name__ == "__main__":
    sys.exit(main())
