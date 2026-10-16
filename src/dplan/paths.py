"""Well-known file locations, resolved from the repository root."""

from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]

DPLAN_SCHEMA_PATH = REPO_ROOT / "docs" / "rules" / "D-Plan.schema_v4.2.json"
UNIVERSE_PATH = REPO_ROOT / "data" / "universe.json"
ETF_STRATEGY_PATH = REPO_ROOT / "config" / "etf_strategy.yaml"
SETTINGS_PATH = REPO_ROOT / "config" / "settings.yaml"
PROMPTS_DIR = REPO_ROOT / "prompts"
HOLIDAYS_PATH = REPO_ROOT / "data" / "trading_holidays.json"
MARKET_DIR = REPO_ROOT / "data" / "market"
RUNS_DIR = REPO_ROOT / "runs"
