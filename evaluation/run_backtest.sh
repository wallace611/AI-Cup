#!/usr/bin/env bash
# Teammate-friendly entrypoint; legacy T07 variables remain supported underneath.
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")/.."

if [[ -n "${BACKTEST_MAX_DAYS:-}" ]]; then export T07_MAX_DAYS="$BACKTEST_MAX_DAYS"; fi
if [[ -n "${BACKTEST_START:-}" ]]; then export T07_START="$BACKTEST_START"; fi
if [[ -n "${BACKTEST_END:-}" ]]; then export T07_END="$BACKTEST_END"; fi
if [[ -n "${BACKTEST_OUTPUT:-}" ]]; then export T07_OUTPUT="$BACKTEST_OUTPUT"; fi
if [[ -n "${BACKTEST_CAPACITY:-}" ]]; then export T07_CAPACITY_MODEL="$BACKTEST_CAPACITY"; fi

exec bash evaluation/run_quant_system.sh
