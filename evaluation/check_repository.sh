#!/usr/bin/env bash
# Read-only tracked-file audit: does not print file contents or modify the working tree.
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")/.."

if ! git rev-parse --show-toplevel >/dev/null 2>&1; then
  echo "[Audit] Not a Git repository."
  exit 2
fi

python3 - <<'PY'
import subprocess
from pathlib import PurePosixPath

raw = subprocess.check_output(["git", "ls-files", "-z"])
tracked = [p.decode("utf-8", errors="replace") for p in raw.split(b"\0") if p]
bad = []
for name in tracked:
    p = PurePosixPath(name)
    segments = p.parts
    lower = name.lower()
    if (
        ".venv" in segments
        or (segments and "runs" == segments[0])
        or lower.startswith("data/tej/")
        or p.name == ".env"
        or p.name.startswith(".env.")
        or lower.endswith((".pem", ".key", ".tar.gz", ".zip"))
        or (p.name.startswith("smoke_") and p.suffix == ".log")
        or "credentials" in p.name.lower()
        or "service-account" in p.name.lower()
    ):
        bad.append(name)

print(f"[Audit] Tracked files inspected: {len(tracked)}")
if bad:
    print("[Audit] REVIEW REQUIRED: suspicious tracked paths:")
    for name in bad:
        print("  ", name)
    raise SystemExit(2)
print("[Audit] No sensitive/report-like tracked paths matched the checklist.")
print("[Audit] NOTE: this checks filenames only; it cannot detect secrets hidden in source text.")
PY

echo "[Audit] Current branch and local changes (review before pushing):"
git status -sb
