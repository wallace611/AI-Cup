"""How to call tejprep from code: split the TEJ ZIP exports into one CSV per stock.

Works on a copy of the ZIPs in a temporary folder, so data/tej/ is never touched.
The daily command is `python -m tejprep` (see docs/runbook.md §3.2).

python scripts/demo_tejprep.py
"""

import shutil
import tempfile
from pathlib import Path

from dplan.quant.data import load_tej
from tejprep import prepare

# 1. A folder with the day's exports: one <dataset>.zip per dataset (here copies of data/tej/).
folder = Path(tempfile.mkdtemp())
for path in Path("data/tej").glob("*.zip"):
    shutil.copy(path, folder)

# 2. Split them: <dataset>/<code>_<dataset>.csv, each folder replaced as a whole.
for report in prepare(folder):
    print(report.dataset, report.stocks, "stocks, last date", report.last_date)

# 3. The quant models read the result.
print(len(load_tej(folder).codes), "stocks loaded")
