#!/usr/bin/env bash
# Single entrypoint for four-arm conditional Quant replay.
set -uo pipefail

cd "$(dirname "$0")/.."
if [[ -f .venv/bin/activate ]]; then
  # shellcheck disable=SC1091
  source .venv/bin/activate
fi

echo "[T07] Offline verification: no network, no LLM calls"
export DPLAN_LIVE_LLM=0
python -m pytest -q evaluation/tests/test_quant_system_study.py
test_code=$?
if [[ $test_code -ne 0 ]]; then
  echo "[T07] Tests failed. Historical replay NOT run."
  exit "$test_code"
fi

python -m ruff check evaluation/quant_system_study.py evaluation/tests/test_quant_system_study.py
lint_code=$?
if [[ $lint_code -ne 0 ]]; then
  echo "[T07] Ruff lint failed. Historical replay NOT run."
  exit "$lint_code"
fi

stamp="$(date +%Y%m%d_%H%M%S)"
out="runs/evaluation/t07_quant_system_$stamp"
if [[ -n "${T07_OUTPUT:-}" ]]; then out="$T07_OUTPUT"; fi
set --
if [[ -n "${T07_MAX_DAYS:-}" ]]; then
  echo "[T07] DEBUG-ONLY MODE: $T07_MAX_DAYS days. NOT reportable performance."
  set -- "$@" --max-days "$T07_MAX_DAYS"
fi
if [[ -n "${T07_START:-}" ]]; then set -- "$@" --start "$T07_START"; fi
if [[ -n "${T07_END:-}" ]]; then set -- "$@" --end "$T07_END"; fi
capacity="${T07_CAPACITY_MODEL:-t1_rule_proxy}"
case "$capacity" in
  t1_rule_proxy|trade_day_strict) ;;
  *) echo "[T07] T07_CAPACITY_MODEL must be t1_rule_proxy or trade_day_strict"; exit 1 ;;
esac
set -- "$@" --capacity-model "$capacity"
echo "[T07] Capacity: $capacity"
if [[ "$capacity" == "t1_rule_proxy" ]]; then
  echo "[T07] CAUTION: T-day >5% participation may be recorded as an optimistic proxy."
  echo "[T07] This is NOT verified executable VWAP; stress>5% days blocks inference."
fi

echo "[T07] Running Q0, Q1, Q2, Q3 plus static B3 reference..."
python -m evaluation.quant_system_study --output "$out" "$@"
study_code=$?

if [[ -f "$out/report.md" ]]; then
  echo
  echo "======================= QUANT RESEARCH REPORT ======================="
  cat "$out/report.md"
  echo "====================================================================="
  echo
  echo "[T07] Local charts:"
  echo "  $out/nav_curves.png"
  echo "  $out/drawdown.png"
  echo "  $out/vs_benchmark.png"
  echo "  $out/annual_returns.png"
  echo "[T07] Standalone offline visual report:"
  echo "  $out/index.html"
  echo "[T07] Detailed data:"
  echo "  $out/report.json"
  echo "  $out/nav_daily.csv"
  echo "  $out/fills.csv"
  echo "  $out/issues.csv"
  echo "  $out/capacity_violations.csv (failed/stressed orders with side/origin)"
  archive="$out.tar.gz"
  if tar -czf "$archive" -C "$(dirname "$out")" "$(basename "$out")"; then
    echo "[T07] Transferable report bundle: $archive"
  fi
fi

case "$study_code" in
  2)
    echo "[T07] Complete: conditional study created; historical PIT remains BLOCKED."
    exit 0
    ;;
  3)
    echo "[T07] INCOMPLETE: see report.md and issues.csv. No completed claims permitted."
    exit 3
    ;;
  *)
    echo "[T07] ERROR: study exit code $study_code."
    exit 1
    ;;
esac
