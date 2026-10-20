"""Quant module settings (config/quant/*.json): weights, windows and thresholds.

A settings file is code: changing it changes decisions, so it must be committed. Weight groups
must be non-negative and sum to 1; an invalid file is an error, never silently normalized.
"""

import hashlib
import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from dplan.paths import REPO_ROOT

QUANT_CONFIG_DIR = REPO_ROOT / "config" / "quant"
BUY_CONFIG_PATH = QUANT_CONFIG_DIR / "buy_module_config.json"
HOLD_CONFIG_PATH = QUANT_CONFIG_DIR / "hold_module_config.json"

_TOLERANCE = 1e-9
_SCALAR_WEIGHTS = {"overheat_penalty"}  # single non-negative coefficients, not weight groups


class QuantConfigError(Exception):
    """A settings file is missing a value or has invalid weights."""


@dataclass(frozen=True)
class ModuleConfig:
    version: str
    weights: dict[str, Any]
    parameters: dict[str, Any]
    sha256: str  # of the file as read, kept with every run's output
    windows: dict[str, int] = field(default_factory=dict)

    def w(self, group: str) -> Any:
        return self.weights[group]

    def p(self, name: str) -> Any:
        return self.parameters[name]


BuyConfig = ModuleConfig
HoldConfig = ModuleConfig


def _check_weights(weights: dict[str, Any], path: Path) -> None:
    for name, group in weights.items():
        if name in _SCALAR_WEIGHTS:
            if group < 0:
                raise QuantConfigError(f"{path.name}: {name} must be >= 0")
            continue
        if any(v < 0 for v in group.values()):
            raise QuantConfigError(f"{path.name}: weights.{name} has a negative weight")
        if abs(sum(group.values()) - 1) > _TOLERANCE:
            raise QuantConfigError(
                f"{path.name}: weights.{name} sums to {sum(group.values())}, not 1"
            )


def _load(path: Path, required: tuple[str, ...]) -> tuple[dict[str, Any], str]:
    raw = path.read_bytes()
    data = json.loads(raw.decode("utf-8"))
    for key in required:
        if key not in data:
            raise QuantConfigError(f"{path.name}: missing {key!r}")
    if "weights" in data:
        _check_weights(data["weights"], path)
    return data, hashlib.sha256(raw).hexdigest()


def load_buy_config(path: Path = BUY_CONFIG_PATH) -> ModuleConfig:
    data, sha = _load(path, ("version", "weights", "windows", "parameters"))
    windows = data["windows"]
    if windows["train_gap"] != windows["long"]:
        raise QuantConfigError(f"{path.name}: windows.train_gap must equal windows.long")
    return ModuleConfig(data["version"], data["weights"], data["parameters"], sha, windows)


def load_hold_config(path: Path = HOLD_CONFIG_PATH) -> ModuleConfig:
    data, sha = _load(path, ("version", "weights", "parameters"))
    return ModuleConfig(data["version"], data["weights"], data["parameters"], sha)


TRIM_CONFIG_PATH = QUANT_CONFIG_DIR / "trim_module_config.json"


def load_trim_config(path: Path = TRIM_CONFIG_PATH) -> ModuleConfig:
    data, sha = _load(path, ("version", "weights", "parameters"))
    fractions = data["parameters"]["cumulative_fractions"]
    if fractions != sorted(fractions) or not all(0 < f < 1 for f in fractions):
        raise QuantConfigError(f"{path.name}: cumulative_fractions must rise within (0, 1)")
    return ModuleConfig(data["version"], data["weights"], data["parameters"], sha)


SELL_CONFIG_PATH = QUANT_CONFIG_DIR / "sell_module_config.json"


def load_sell_config(path: Path = SELL_CONFIG_PATH) -> ModuleConfig:
    """SELL thresholds. The severity weights and portfolio limits come from the TRIM settings."""
    data, sha = _load(path, ("version", "trim_config", "parameters"))
    if data["trim_config"] != TRIM_CONFIG_PATH.name:
        raise QuantConfigError(f"{path.name}: trim_config must be {TRIM_CONFIG_PATH.name}")
    return ModuleConfig(data["version"], {}, data["parameters"], sha)


SWAP_CONFIG_PATH = QUANT_CONFIG_DIR / "swap_module_config.json"


def load_swap_config(path: Path = SWAP_CONFIG_PATH) -> ModuleConfig:
    """SWAP limits and thresholds. This version accepts exactly one opportunity pair a day."""
    data, sha = _load(path, ("version", "sell_config", "parameters"))
    if data["sell_config"] != SELL_CONFIG_PATH.name:
        raise QuantConfigError(f"{path.name}: sell_config must be {SELL_CONFIG_PATH.name}")
    if data["parameters"]["max_opportunity_pairs"] != 1:
        raise QuantConfigError(f"{path.name}: max_opportunity_pairs must be 1 in this version")
    return ModuleConfig(data["version"], {}, data["parameters"], sha)


REVIEW_CONFIG_PATH = QUANT_CONFIG_DIR / "review_module_config.json"


def load_review_config(path: Path = REVIEW_CONFIG_PATH) -> ModuleConfig:
    """Bounds of the review (LLM) stage: how far, how many and how long it may change the plan."""
    data, sha = _load(path, ("version", "swap_config", "parameters"))
    if data["swap_config"] != SWAP_CONFIG_PATH.name:
        raise QuantConfigError(f"{path.name}: swap_config must be {SWAP_CONFIG_PATH.name}")
    p = data["parameters"]
    if not (0 < p["less_multiplier"] < 1 < p["more_multiplier"]):
        raise QuantConfigError(f"{path.name}: need 0 < less_multiplier < 1 < more_multiplier")
    return ModuleConfig(data["version"], {}, p, sha)
